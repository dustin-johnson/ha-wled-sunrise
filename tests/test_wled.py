"""Tests for the WLED client and device checks."""

import asyncio

import aiohttp
import pytest

from custom_components.wled_sunrise.wled import (
    Problem,
    WledClient,
    WledError,
    check_device,
    color_input_for,
    gamma_table,
    probe,
)

from .conftest import INFO, FakeWled


async def test_large_frames_split(wled: FakeWled) -> None:
    """A frame over one packet's worth goes out as several, pushed on the last."""
    client = wled.client()
    with pytest.raises(WledError, match="isn't open"):
        client.send_frame(b"")
    await client.open_stream()
    client.send_frame(bytes(4 * 500))
    client.send_frame(bytes(4))
    client.close()
    async with asyncio.timeout(2):
        while len(wled.packets) < 3:
            await asyncio.sleep(0.01)
    assert [p[0] for p in wled.packets] == [0x40, 0x41, 0x41]
    assert [p[1] for p in wled.packets] == [1, 1, 2]
    assert [int.from_bytes(p[4:8]) for p in wled.packets] == [0, 1440, 0]
    assert [len(p) - 10 for p in wled.packets] == [1440, 560, 4]


async def test_probe(wled: FakeWled) -> None:
    """The probe reads info and cfg, and assumes defaults when a PIN hides cfg."""
    wled.cfg = {"if": {"live": {"mso": True}}}
    assert await probe(wled.client()) == (INFO, wled.cfg, {Problem.MAIN_SEGMENT_ONLY})
    wled.cfg = None
    assert await probe(wled.client()) == (INFO, {}, set())


async def test_unreachable(socket_enabled: None) -> None:
    """Connection failures are WledError."""
    async with aiohttp.ClientSession() as session:
        with pytest.raises(WledError):
            await WledClient(session, "127.0.0.1", http_port=9, timeout=0.5).info()


def test_gamma() -> None:
    """Color gamma is found from cfg and inverted for the handoff color."""
    assert gamma_table({"light": {"gc": {"col": 1.0, "val": 2.2}}}) is None
    t = gamma_table({"light": {"gc": {"col": 2.2, "val": 2.2}}})
    assert t is not None
    assert t[0] == 0 and t[255] == 255 and t[128] == 56
    assert color_input_for(255, t) == 255 and t[color_input_for(56, t)] == 56
    assert color_input_for(100, None) == 100


def test_check_device() -> None:
    """Each setting that stops or distorts the sunrise is reported."""
    assert check_device(INFO, {}) == set()
    assert check_device({"leds": {"lc": 1, "rgbw": False}}, {}) == {Problem.NO_WHITE}
    cfg = {
        "if": {"live": {"en": False, "no-gc": False, "mso": True}},
        "hw": {"led": {"rgbwm": 255, "ins": [{"rgbwm": 1}]}},
    }
    assert check_device(INFO, cfg) == set(Problem) - {Problem.NO_WHITE}
