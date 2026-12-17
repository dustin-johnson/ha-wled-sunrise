"""Plays one animation on a WLED device over DDP, then hands the light back."""

import asyncio
from collections.abc import Callable
import contextlib
from dataclasses import dataclass
from enum import StrEnum
import json
from typing import Any, Protocol

from .model import Segment
from .wled import Json, WledClient, WledError, WledNotLive, color_input_for

KEEPALIVE_S = 1.0  # WLED leaves live mode after its realtime timeout (2.5 s by default)
POLL_S = 2.0  # how often to check whether someone else changed the light
POLL_TIMEOUT_S = 1.0
MAX_POLL_MISSES = 30  # about a minute of an unreachable device ends the playback
LIVE_CHECKS = 3  # polls without WLED entering live mode before giving up (~6 s)
RESTORE_TIMEOUT_S = 3.0  # when cancelled, e.g. while Home Assistant stops
SETTLE_S = 0.2  # time for WLED to show the last frame, or to draw a new state
BLACK = [0, 0, 0, 0]


class Outcome(StrEnum):
    """How a playback ended."""

    COMPLETED = "completed"
    STOPPED = "stopped"
    INTERRUPTED = "interrupted"
    ERROR = "error"


class Animation(Protocol):
    """Frames for progress 0..1."""

    @property
    def final_color(self) -> tuple[int, int, int, int] | None:
        """Solid RGBW of frame(1.0), kept at the end; None restores the light instead."""

    def frame(self, p: float) -> bytes:
        """RGBW bytes for pixels 0..n-1 at progress p (0..1)."""


@dataclass(frozen=True, kw_only=True)
class RunSpec:
    """Timing of one playback."""

    duration_s: float
    start_progress: float = 0.0
    speed: float = 1.0
    fps: float = 30.0
    hold_s: float | None = None  # None: keep the final color; else hold, then restore


def _signature(state: Json) -> tuple[Any, ...]:
    return (
        state.get("on"),
        state.get("bri"),
        state.get("ps"),
        state.get("lor"),
        state.get("nl", {}).get("on"),
        tuple(
            (
                s.get("id"),
                s.get("on"),
                s.get("fx"),
                s.get("bri"),
                json.dumps(s.get("col")),
            )
            for s in state.get("seg", [])
        ),
    )


class Playback:
    """One animation on one device.

    run() returns COMPLETED, STOPPED (the state before the playback restored) or INTERRUPTED (someone else
    changed the light; their change is kept), and raises WledError. Cancelled, it restores the light first.
    """

    def __init__(
        self,
        client: WledClient,
        animate: Callable[[list[Segment]], Animation],
        spec: RunSpec,
        *,
        gamma: list[int] | None = None,
        on_progress: Callable[[float], None] | None = None,
    ) -> None:
        """Prepare a playback; `gamma` is the device's color gamma table, for the final solid color."""
        self.client = client
        self.animate = animate
        self.spec = spec
        self.gamma = gamma
        self.on_progress = on_progress
        self.live_confirmed = False
        self._saved: Json | None = None
        self._stopping = False

    def stop(self) -> None:
        """End the playback and restore the light."""
        self._stopping = True

    async def run(self) -> Outcome:
        """Play, then hand the light back."""
        client = self.client
        try:
            state = await client.state()
            segs = [
                s for s in state.get("seg", []) if s.get("stop", 0) > s.get("start", 0)
            ]
            animation = self.animate(
                [Segment(s["start"], s["stop"] - s["start"]) for s in segs]
            )
            ids = [s["id"] for s in segs]
            self._saved = {"on": state["on"], "bri": state["bri"], "seg": state["seg"]}
            await client.open_stream()
            await client.post(
                {
                    "on": True,
                    "bri": 255,
                    "tt": 0,
                    "lor": 0,
                    "seg": [
                        {
                            "id": i,
                            "on": True,
                            "bri": 255,
                            "fx": 0,
                            "frz": False,
                            "col": [BLACK, BLACK, BLACK],
                        }
                        for i in ids
                    ],
                }
            )
            outcome = await self._stream(animation, _signature(await client.state()))
            final = animation.final_color
            if (
                outcome is Outcome.COMPLETED
                and self.spec.hold_s is None
                and final is not None
            ):
                col = [color_input_for(c, self.gamma) for c in final]
                await self._hand_over(
                    {
                        "on": True,
                        "bri": 255,
                        "seg": [
                            {"id": i, "fx": 0, "col": [col, BLACK, BLACK]} for i in ids
                        ],
                    }
                )
            elif outcome is Outcome.INTERRUPTED:
                await client.post({"live": False})
            else:
                await self._restore()
        except BaseException:
            if self._saved is not None:
                with contextlib.suppress(WledError, TimeoutError):
                    async with asyncio.timeout(RESTORE_TIMEOUT_S):
                        await self._restore()
            raise
        finally:
            client.close()
        return outcome

    async def _restore(self) -> None:
        assert self._saved is not None
        await self._hand_over(self._saved)

    async def _hand_over(self, state: Json) -> None:
        """Have WLED draw `state` over the stream, then leave live mode, which shows what it last drew."""
        await asyncio.sleep(SETTLE_S)
        await self.client.post({**state, "tt": 0, "lor": 1})
        await asyncio.sleep(SETTLE_S)
        with contextlib.suppress(WledError):  # the realtime timeout ends it too
            await self.client.post({"lor": 0, "live": False})

    async def _stream(self, animation: Animation, baseline: tuple[Any, ...]) -> Outcome:
        client, spec = self.client, self.spec
        loop = asyncio.get_running_loop()
        period = 1.0 / spec.fps
        t0 = nxt = last_sent = last_poll = loop.time()
        last_frame: bytes | None = None
        t_end: float | None = None
        last_pct = -1
        misses = live_checks = 0
        while not self._stopping:
            now = loop.time()
            p = min(
                1.0, spec.start_progress + (now - t0) * spec.speed / spec.duration_s
            )
            frame = animation.frame(p)
            if frame != last_frame or now - last_sent >= KEEPALIVE_S:
                client.send_frame(frame)
                last_frame, last_sent = frame, now
            if now - last_poll >= POLL_S:
                last_poll = now
                try:
                    changed = (
                        _signature(await client.state(timeout=POLL_TIMEOUT_S))
                        != baseline
                    )
                    if not self.live_confirmed:
                        self.live_confirmed = bool(
                            (await client.info(timeout=POLL_TIMEOUT_S)).get("live")
                        )
                        live_checks += 1
                    misses = 0
                except WledError:
                    misses += 1
                    if misses >= MAX_POLL_MISSES:
                        raise
                    changed = False
                if changed:
                    return Outcome.INTERRUPTED
                if not self.live_confirmed and live_checks >= LIVE_CHECKS:
                    raise WledNotLive(
                        f"{client.host} isn't receiving the realtime stream (DDP, UDP port {client.ddp_port})"
                    )
                client.send_frame(frame)
                last_sent = loop.time()
            if (pct := int(p * 100)) != last_pct:
                last_pct = pct
                if self.on_progress:
                    self.on_progress(p)
            if p >= 1.0:
                t_end = t_end or now
                if spec.hold_s is None or now - t_end >= spec.hold_s:
                    return Outcome.COMPLETED
            nxt = max(nxt + period, loop.time())
            await asyncio.sleep(nxt - loop.time())
        return Outcome.STOPPED
