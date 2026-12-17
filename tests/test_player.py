"""Tests for playing an animation on a (fake) WLED device."""

import asyncio
from collections.abc import Callable
from functools import partial
from typing import Any

import pytest

from custom_components.wled_sunrise import player
from custom_components.wled_sunrise.model import Params, Renderer, Segment
from custom_components.wled_sunrise.player import Animation, Outcome, Playback, RunSpec
from custom_components.wled_sunrise.wled import WledError, WledNotLive, gamma_table

from .conftest import STATE, FakeWled


class Ramp:
    """Not a sunrise: every channel rises together, and there's no final color to keep."""

    final_color = None

    def __init__(self, segments: list[Segment]) -> None:
        """Cover every segment."""
        self.size = max(s.start + s.length for s in segments)

    def frame(self, p: float) -> bytes:
        """Every channel at p."""
        return bytes([round(p * 255)] * 4 * self.size)


def playback(
    wled: FakeWled,
    spec: RunSpec,
    animation: Callable[[list[Segment]], Animation] | None = None,
    **kw: Any,
) -> Playback:
    """A playback of a sunrise (or `animation`) on the fake device."""
    animate = animation or partial(Renderer, Params())
    return Playback(wled.client(), animate, spec, **kw)


async def test_completes_and_hands_off(wled: FakeWled) -> None:
    """A finished sunrise ends as a solid WLED color, and the last frame is all 255."""
    progress: list[float] = []
    run = playback(wled, RunSpec(duration_s=0.3, fps=50), on_progress=progress.append)
    assert await run.run() is Outcome.COMPLETED
    assert progress[0] < 0.01 and progress[-1] == 1.0
    first, last = wled.posts[0], wled.posts[-2]
    assert first["bri"] == 255 and all(
        s["col"][0] == [0, 0, 0, 0] for s in first["seg"]
    )
    assert all(s["col"][0] == [255] * 4 for s in last["seg"])
    await asyncio.sleep(0.05)
    header, data = wled.packets[-1][:10], wled.packets[-1][10:]
    assert header[0] == 0x41 and header[2] == 0x1B and header[3] == 1
    assert int.from_bytes(header[4:8]) == 0 and int.from_bytes(header[8:10]) == 32
    assert data == bytes([255] * 32)


async def test_hands_off_without_a_flicker(wled: FakeWled) -> None:
    """The light never gets dimmer, not even for the frame where WLED takes over."""
    run = playback(wled, RunSpec(duration_s=0.3, fps=50))
    assert await run.run() is Outcome.COMPLETED
    await asyncio.sleep(0.1)
    assert not wled.live and wled.shown[-1] == [[255] * 4] * 8
    levels = [sum(map(sum, picture)) for picture in wled.shown]
    assert levels == sorted(levels)


async def test_keeps_the_final_color_when_leaving_live_mode_fails(
    wled: FakeWled, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WLED times out of live mode by itself, so the light isn't restored."""
    run = playback(wled, RunSpec(duration_s=0.2, fps=50))
    post = run.client.post

    async def flaky(body: dict[str, Any]) -> None:
        if "live" in body:
            raise WledError
        await post(body)

    monkeypatch.setattr(run.client, "post", flaky)
    assert await run.run() is Outcome.COMPLETED
    assert all(s["col"][0] == [255] * 4 for s in wled.posts[-1]["seg"])


async def test_partial_peak_hands_off_through_gamma(wled: FakeWled) -> None:
    """The handoff color is the gamma input that WLED shows as the peak."""
    run = Playback(
        wled.client(),
        partial(Renderer, Params(peak=0.5)),
        RunSpec(duration_s=0.2, fps=50),
        gamma=gamma_table({}),
    )
    assert await run.run() is Outcome.COMPLETED
    table = gamma_table({})
    assert table is not None
    assert (
        abs(table[wled.posts[-2]["seg"][0]["col"][0][0]] - 128) <= 1
    )  # gamma 2.2 skips some codes this high


async def test_no_final_color_restores(wled: FakeWled) -> None:
    """An animation without a final color hands the light back as it was."""
    assert (
        await playback(wled, RunSpec(duration_s=0.2, fps=50), Ramp).run()
        is Outcome.COMPLETED
    )
    assert wled.posts[-2]["seg"] == STATE["seg"] and wled.posts[-2]["on"] is False


async def test_stop_restores(wled: FakeWled) -> None:
    """Stopping puts the light back as it was."""
    run = playback(wled, RunSpec(duration_s=60))
    task = asyncio.create_task(run.run())
    await asyncio.sleep(0.3)
    run.stop()
    assert await task is Outcome.STOPPED
    last = wled.posts[-2]
    assert last["on"] is False and last["bri"] == 77 and not wled.live
    assert last["seg"] == STATE["seg"]


async def test_cancel_restores(wled: FakeWled) -> None:
    """Cancelling, as Home Assistant does when it stops, also puts the light back."""
    task = asyncio.create_task(playback(wled, RunSpec(duration_s=60)).run())
    await asyncio.sleep(0.3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert wled.posts[-2]["seg"] == STATE["seg"] and not wled.live


async def test_hold_then_restore(wled: FakeWled) -> None:
    """With a hold, the end shows for a while, then the light is restored."""
    assert (
        await playback(wled, RunSpec(duration_s=0.2, hold_s=0.3, fps=50)).run()
        is Outcome.COMPLETED
    )
    assert wled.posts[-2]["seg"] == STATE["seg"]


async def test_someone_else_changes_the_light(
    wled: FakeWled, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A change from elsewhere ends the playback and is kept."""
    monkeypatch.setattr(player, "POLL_S", 0.05)
    run = playback(wled, RunSpec(duration_s=60))
    task = asyncio.create_task(run.run())
    await asyncio.sleep(0.3)
    wled.state["on"] = False
    assert await task is Outcome.INTERRUPTED
    assert run.live_confirmed
    assert wled.posts[-1] == {"live": False}


async def test_stream_never_arrives(
    wled: FakeWled, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If WLED never goes live, the playback fails and restores the light."""
    monkeypatch.setattr(player, "POLL_S", 0.05)
    wled.info["live"] = False
    run = playback(wled, RunSpec(duration_s=60))
    with pytest.raises(WledNotLive):
        await run.run()
    assert not run.live_confirmed
    assert wled.posts[-2]["seg"] == STATE["seg"] and wled.posts[-2]["on"] is False
    assert wled.state["lor"] == 0


async def test_device_goes_away(
    wled: FakeWled, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Polls that keep failing end the playback."""
    monkeypatch.setattr(player, "POLL_S", 0.01)
    monkeypatch.setattr(player, "MAX_POLL_MISSES", 3)
    run = playback(wled, RunSpec(duration_s=60))
    task = asyncio.create_task(run.run())
    await asyncio.sleep(0.2)
    await wled.server.close()
    with pytest.raises(WledError):
        await task
