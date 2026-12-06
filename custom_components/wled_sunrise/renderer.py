"""Streams one sunrise to a stock WLED over DDP. Stdlib only; each run is its own thread."""
from __future__ import annotations

import json
import logging
import socket
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from .model import Params, Renderer, Segment

_LOGGER = logging.getLogger(__name__)

DDP_PORT = 4048
DDP_MAX_DATA = 1440   # 360 RGBW pixels per packet
KEEPALIVE_S = 1.0     # WLED leaves live mode after its realtime timeout (2.5 s by default)
POLL_S = 2.0          # how often to check whether someone else changed the light
POLL_TIMEOUT_S = 1.0
MAX_POLL_MISSES = 30  # about a minute of an unreachable device ends the run
LIVE_CHECKS = 3       # polls without WLED entering live mode before giving up (~6 s)
BLACK = [0, 0, 0, 0]

COMPLETED, STOPPED, INTERRUPTED, ERROR = "completed", "stopped", "interrupted", "error"


class WledError(Exception):
    """The WLED device could not be reached."""


class WledUnsupported(WledError):
    """The WLED device is reachable but can't show the sunrise."""


class WledNotLive(WledError):
    """HTTP works, but the realtime stream never reaches the device."""


class WledClient:
    def __init__(self, host: str, http_port: int = 80, ddp_port: int = DDP_PORT, timeout: float = 5.0):
        self.host = host
        self.base = f"http://{host}" if http_port == 80 else f"http://{host}:{http_port}"
        self.ddp_port = ddp_port
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._addr: tuple[str, int] | None = None
        self._seq = 0

    def _request(self, path: str, body: dict | None = None, timeout: float | None = None) -> dict:
        data = None if body is None else json.dumps(body, separators=(",", ":")).encode()
        req = urllib.request.Request(self.base + path, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                return json.loads(resp.read())
        except (OSError, ValueError) as err:
            raise WledError(f"{self.host}{path}: {err}") from err

    def info(self, timeout: float | None = None) -> dict:
        return self._request("/json/info", timeout=timeout)

    def state(self, timeout: float | None = None) -> dict:
        return self._request("/json/state", timeout=timeout)

    def cfg(self) -> dict:
        return self._request("/cfg.json")

    def post(self, body: dict) -> dict:
        return self._request("/json/state", body)

    def send_frame(self, data: bytes) -> None:
        if self._sock is None:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._addr = (socket.gethostbyname(self.host), self.ddp_port)
        self._seq = self._seq % 15 + 1
        for off in range(0, len(data), DDP_MAX_DATA):
            chunk = data[off:off + DDP_MAX_DATA]
            flags = 0x41 if off + DDP_MAX_DATA >= len(data) else 0x40  # v1, push on the last packet
            hdr = bytes((flags, self._seq, 0x1B, 0x01)) + off.to_bytes(4, "big") + len(chunk).to_bytes(2, "big")
            self._sock.sendto(hdr + chunk, self._addr)

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None


def gamma_table(cfg: dict) -> list[int] | None:
    """WLED's color gamma table, or None if color gamma is off (cfg.cpp, colors.cpp)."""
    gc = cfg.get("light", {}).get("gc", {})
    val = float(gc.get("val", 2.2))
    col = float(gc.get("col", val))
    if col == 1.0 or val < 0.1 or val > 3.0:
        return None
    return [int((i / 255) ** val * 255 + 0.5) for i in range(256)]


def color_input_for(level: int, table: list[int] | None) -> int:
    """Color value that WLED's gamma turns into `level`, or the closest it can reach."""
    if table is None:
        return level
    return min(range(256), key=lambda x: (abs(table[x] - level), -x))


def check_device(info: dict, cfg: dict) -> list[str]:
    """Raise for settings that make streaming impossible; return warnings for ones that distort it."""
    leds = info.get("leds", {})
    if not (leds.get("lc", 0) & 0x02 or leds.get("rgbw")):
        raise WledUnsupported("the device has no white channel; this integration drives RGBW strips")
    live = cfg.get("if", {}).get("live", {})
    if not live.get("en", True):
        raise WledUnsupported("'Receive UDP realtime' is off in WLED's Sync settings")
    warnings = []
    if not live.get("no-gc", True) and gamma_table(cfg) is not None:
        warnings.append("WLED applies gamma to realtime data; turn on 'Skip gamma correction' in Sync settings")
    if live.get("mso"):
        warnings.append("'Use main segment only' is on in Sync settings; only the main segment will show the sunrise")
    led = cfg.get("hw", {}).get("led", {})
    modes = [led.get("rgbwm", 255)] + [b.get("rgbwm", 0) for b in led.get("ins", [])]
    if any(m in (1, 2, 4) for m in modes):
        warnings.append("an auto-white mode overwrites the white channel; set it to None in LED preferences")
    return warnings


def _signature(state: dict) -> tuple:
    return (state.get("on"), state.get("bri"), state.get("ps"), state.get("lor"),
            state.get("nl", {}).get("on"),
            tuple((s.get("id"), s.get("on"), s.get("fx"), s.get("bri"), json.dumps(s.get("col")))
                  for s in state.get("seg", [])))


@dataclass(frozen=True)
class RunSpec:
    duration_s: float
    start_progress: float = 0.0
    speed: float = 1.0
    fps: float = 30.0
    hold_s: float | None = None  # None: leave the light at the final color; else hold, then restore


class SunriseRun(threading.Thread):
    """One sunrise. Ends `completed`, `stopped` (state before the run restored), `interrupted` (someone else
    changed the light; their change is kept) or `error`."""

    def __init__(self, host: str, params: Params, spec: RunSpec, client: WledClient | None = None,
                 on_progress: Callable[[float], None] | None = None,
                 on_done: Callable[[str, Exception | None], None] | None = None):
        super().__init__(name=f"wled_sunrise {host}", daemon=True)
        self.host = host
        self.params = params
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
            info, state = client.info(), client.state()
            try:
                cfg = client.cfg()
            except WledError:
                cfg = {}  # settings PIN; assume WLED defaults
            self.warnings = check_device(info, cfg)
            for w in self.warnings:
                _LOGGER.warning("%s: %s", self.host, w)
            segs = [s for s in state.get("seg", []) if s.get("stop", 0) > s.get("start", 0)]
            renderer = Renderer(self.params, [Segment(s["start"], s["stop"] - s["start"]) for s in segs])
            ids = [s["id"] for s in segs]
            self.saved_state = {"on": state["on"], "bri": state["bri"], "seg": state["seg"]}
            client.post({"on": True, "bri": 255, "tt": 0,
                         "seg": [{"id": i, "on": True, "bri": 255, "fx": 0, "frz": False,
                                  "col": [BLACK, BLACK, BLACK]} for i in ids]})
            self.outcome = self._stream(client, renderer, _signature(client.state()))
            if self.outcome == COMPLETED and self.spec.hold_s is None:
                x = color_input_for(renderer.peak_code, gamma_table(cfg))
                client.post({"on": True, "bri": 255, "tt": 0, "live": False,
                             "seg": [{"id": i, "fx": 0, "col": [[x, x, x, x], BLACK, BLACK]} for i in ids]})
            elif self.outcome in (COMPLETED, STOPPED):
                self._restore(client)
            else:
                client.post({"live": False})
        except Exception as err:  # noqa: BLE001 - any failure ends the run and is reported to the caller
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

    def _stream(self, client: WledClient, renderer: Renderer, baseline: tuple) -> str:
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
            frame = renderer.frame(p)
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
