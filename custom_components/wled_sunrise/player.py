"""Plays one animation on a WLED device over DDP, then hands the light back. Stdlib only; each playback is a thread."""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .model import Segment
from .wled import WledClient, WledError, WledNotLive, color_input_for, gamma_table, probe

_LOGGER = logging.getLogger(__name__)

KEEPALIVE_S = 1.0     # WLED leaves live mode after its realtime timeout (2.5 s by default)
POLL_S = 2.0          # how often to check whether someone else changed the light
POLL_TIMEOUT_S = 1.0
MAX_POLL_MISSES = 30  # about a minute of an unreachable device ends the playback
LIVE_CHECKS = 3       # polls without WLED entering live mode before giving up (~6 s)
BLACK = [0, 0, 0, 0]

COMPLETED, STOPPED, INTERRUPTED, ERROR = "completed", "stopped", "interrupted", "error"


class Animation(Protocol):
    final_color: tuple[int, int, int, int] | None  # solid RGBW the last frame shows, kept as a WLED color; None restores

    def frame(self, p: float) -> bytes:
        """RGBW bytes for pixels 0..n-1 at progress p (0..1)."""


@dataclass(frozen=True)
class RunSpec:
    duration_s: float
    start_progress: float = 0.0
    speed: float = 1.0
    fps: float = 30.0
    hold_s: float | None = None  # None: keep the final color; else hold, then restore


def _signature(state: dict) -> tuple:
    return (state.get("on"), state.get("bri"), state.get("ps"), state.get("lor"),
            state.get("nl", {}).get("on"),
            tuple((s.get("id"), s.get("on"), s.get("fx"), s.get("bri"), json.dumps(s.get("col")))
                  for s in state.get("seg", [])))


class Playback(threading.Thread):
    """Ends `completed`, `stopped` (state before the playback restored), `interrupted` (someone else changed the
    light; their change is kept) or `error`."""

    def __init__(self, host: str, animate: Callable[[list[Segment]], Animation], spec: RunSpec,
                 client: WledClient | None = None,
                 on_progress: Callable[[float], None] | None = None,
                 on_done: Callable[[str, Exception | None], None] | None = None):
        super().__init__(name=f"wled_sunrise {host}", daemon=True)
        self.host = host
        self.animate = animate
        self.spec = spec
        self.client = client or WledClient(host)
        self.on_progress = on_progress
        self.on_done = on_done
        self.outcome: str | None = None
        self.error: Exception | None = None
        self.saved_state: dict | None = None
        self.warnings: list[str] = []
        self.live_confirmed = False
        self._stop_evt = threading.Event()

    def stop(self) -> None:
        self._stop_evt.set()

    def run(self) -> None:
        client = self.client
        try:
            _, cfg, self.warnings = probe(client)
            for w in self.warnings:
                _LOGGER.warning("%s: %s", self.host, w)
            state = client.state()
            segs = [s for s in state.get("seg", []) if s.get("stop", 0) > s.get("start", 0)]
            animation = self.animate([Segment(s["start"], s["stop"] - s["start"]) for s in segs])
            ids = [s["id"] for s in segs]
            self.saved_state = {"on": state["on"], "bri": state["bri"], "seg": state["seg"]}
            client.post({"on": True, "bri": 255, "tt": 0,
                         "seg": [{"id": i, "on": True, "bri": 255, "fx": 0, "frz": False,
                                  "col": [BLACK, BLACK, BLACK]} for i in ids]})
            self.outcome = self._stream(client, animation, _signature(client.state()))
            final = animation.final_color
            if self.outcome == COMPLETED and self.spec.hold_s is None and final is not None:
                table = gamma_table(cfg)
                col = [color_input_for(c, table) for c in final]
                client.post({"on": True, "bri": 255, "tt": 0, "live": False,
                             "seg": [{"id": i, "fx": 0, "col": [col, BLACK, BLACK]} for i in ids]})
            elif self.outcome in (COMPLETED, STOPPED):
                self._restore(client)
            else:
                client.post({"live": False})
        except Exception as err:  # noqa: BLE001 - any failure ends the playback and is reported to the caller
            self.outcome, self.error = ERROR, err
            if self.saved_state is not None:
                try:
                    self._restore(client)
                except WledError:
                    pass
        finally:
            client.close()
            if self.on_done:
                self.on_done(self.outcome, self.error)

    def _restore(self, client: WledClient) -> None:
        s = self.saved_state
        client.post({"on": s["on"], "bri": s["bri"], "tt": 0, "live": False, "seg": s["seg"]})

    def _stream(self, client: WledClient, animation: Animation, baseline: tuple) -> str:
        spec = self.spec
        period = 1.0 / spec.fps
        t0 = time.monotonic()
        nxt = t0
        frame = last_frame = None
        last_sent = last_poll = t0
        t_end = None
        last_pct = -1
        misses = live_checks = 0
        while not self._stop_evt.is_set():
            now = time.monotonic()
            p = min(1.0, spec.start_progress + (now - t0) * spec.speed / spec.duration_s)
            frame = animation.frame(p)
            if frame != last_frame or now - last_sent >= KEEPALIVE_S:
                client.send_frame(frame)
                last_frame, last_sent = frame, now
            if now - last_poll >= POLL_S:
                last_poll = now
                try:
                    changed = _signature(client.state(timeout=POLL_TIMEOUT_S)) != baseline
                    if not self.live_confirmed:
                        self.live_confirmed = bool(client.info(timeout=POLL_TIMEOUT_S).get("live"))
                        live_checks += 1
                    misses = 0
                except WledError:
                    misses += 1
                    if misses >= MAX_POLL_MISSES:
                        raise
                    changed = False
                if changed:
                    return INTERRUPTED
                if not self.live_confirmed and live_checks >= LIVE_CHECKS:
                    raise WledNotLive(f"{self.host} isn't receiving the realtime stream (DDP, UDP port {client.ddp_port}); "
                                      "a firewall between Home Assistant and the device is the usual cause")
                client.send_frame(frame)
                last_sent = time.monotonic()
            pct = int(p * 100)
            if pct != last_pct:
                last_pct = pct
                if self.on_progress:
                    self.on_progress(p)
            if p >= 1.0:
                t_end = t_end or now
                if spec.hold_s is None or now - t_end >= spec.hold_s:
                    return COMPLETED
            nxt += period
            self._stop_evt.wait(max(0.0, nxt - time.monotonic()))
        return STOPPED
