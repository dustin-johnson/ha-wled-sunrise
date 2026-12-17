"""A fake WLED device, and a check that Home Assistant reports no deprecated API use."""

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
import copy
import logging
from typing import Any

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from custom_components.wled_sunrise.wled import WledClient

INFO = {
    "name": "Test",
    "mac": "aabbccddeeff",
    "live": True,
    "leds": {"count": 8, "lc": 3, "rgbw": True},
}
OFF = [0, 0, 0, 0]
STATE: dict[str, Any] = {
    "on": False,
    "bri": 77,
    "ps": -1,
    "lor": 0,
    "nl": {"on": False},
    "seg": [
        {
            "id": 0,
            "start": 0,
            "stop": 4,
            "on": True,
            "bri": 255,
            "fx": 9,
            "col": [[9, 8, 7, 6], OFF, OFF],
        },
        {
            "id": 1,
            "start": 4,
            "stop": 8,
            "on": True,
            "bri": 200,
            "fx": 9,
            "col": [[1, 2, 3, 4], OFF, OFF],
        },
    ],
}


SHOW_S = 0.015  # WLED shows a streamed frame up to this late
DRAW_S = 0.024  # and redraws the segments this often


class _Receiver(asyncio.DatagramProtocol):
    def __init__(self, receive: Callable[[bytes], None]) -> None:
        self.receive = receive

    def datagram_received(self, data: bytes, addr: tuple[str | Any, int]) -> None:
        self.receive(data)


class FakeWled:
    """Just enough of WLED for Playback."""

    def __init__(self) -> None:
        """Start with a light that's off, two segments of four RGBW pixels."""
        self.state = copy.deepcopy(STATE)
        self.info = dict(INFO)
        self.cfg: dict[str, Any] | None = {}  # None: hidden behind a settings PIN
        self.posts: list[dict[str, Any]] = []
        self.packets: list[bytes] = []
        self.live = False
        self.streamed: list[list[int]] = []
        self.drawn: list[list[int]] = []
        self.shown: list[list[list[int]]] = []  # every picture the LEDs got, RGBW
        self.timers: list[asyncio.TimerHandle] = []
        app = web.Application()
        app.router.add_get("/json/info", self._info)
        app.router.add_get("/json/state", self._state)
        app.router.add_get("/cfg.json", self._cfg)
        app.router.add_post("/json/state", self._post)
        self.server = TestServer(app, host="127.0.0.1")
        self.session: aiohttp.ClientSession
        self.udp: asyncio.DatagramTransport

    def _later(self, delay: float, action: Callable[[], None]) -> None:
        self.timers.append(asyncio.get_running_loop().call_later(delay, action))

    def _receive(self, data: bytes) -> None:
        self.packets.append(data)
        self.live = True
        if not self.state["lor"]:
            self.streamed = [list(data[i : i + 4]) for i in range(10, len(data), 4)]
        self._later(SHOW_S, self._show)

    def _show(self) -> None:
        """WS2812FX::show(): the stream while live, else the segments as last drawn."""
        streaming = self.live and not self.state["lor"]
        self.shown.append(self.streamed if streaming else self.drawn)

    def _draw(self) -> None:
        """WS2812FX::service(), which WLED skips during a stream."""
        if self.live and not self.state["lor"]:
            return
        self.drawn = [
            s["col"][0] for s in self.state["seg"] for _ in range(s["start"], s["stop"])
        ]
        self._show()

    def _exit_live(self) -> None:
        """exitRealtime(), which shows the segments without redrawing them first."""
        if self.live:
            self.live = False
            self.state["lor"] = 0
            self._show()

    async def _info(self, _: web.Request) -> web.Response:
        return web.json_response(self.info)

    async def _state(self, _: web.Request) -> web.Response:
        return web.json_response(self.state)

    async def _cfg(self, _: web.Request) -> web.Response:
        if self.cfg is None:
            raise web.HTTPUnauthorized
        return web.json_response(self.cfg)

    async def _post(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.posts.append(body)
        for k in ("on", "bri", "lor"):
            if k in body:
                self.state[k] = body[k]
        if body.get("live") is False:
            self._exit_live()
        for seg in body.get("seg", []):
            target = next(s for s in self.state["seg"] if s["id"] == seg["id"])
            target.update(
                {k: v for k, v in seg.items() if k in {"on", "bri", "fx", "col"}}
            )
        self._later(DRAW_S, self._draw)
        return web.json_response({"success": True})

    async def start(self) -> None:
        """Listen on ephemeral ports."""
        await self.server.start_server()
        self.udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _Receiver(self._receive), local_addr=("127.0.0.1", 0)
        )
        self.session = aiohttp.ClientSession()

    def client(self, timeout: float = 5.0) -> WledClient:
        """A client for this device."""
        return WledClient(
            self.session,
            "127.0.0.1",
            http_port=self.server.port or 0,
            ddp_port=self.udp.get_extra_info("sockname")[1],
            timeout=timeout,
        )

    async def close(self) -> None:
        """Stop listening."""
        for timer in self.timers:
            timer.cancel()
        await self.session.close()
        self.udp.close()
        await self.server.close()


@pytest.fixture
async def wled(socket_enabled: None) -> AsyncIterator[FakeWled]:
    """A fake WLED device on localhost."""
    fake = FakeWled()
    await fake.start()
    yield fake
    await fake.close()


@pytest.fixture(autouse=True)
def no_deprecated_api_use(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Fail when Home Assistant reports this integration for a deprecated API."""
    yield
    reports = [
        message
        for record in caplog.get_records("setup") + caplog.get_records("call")
        if record.levelno >= logging.WARNING
        and "wled_sunrise" in (message := record.getMessage())
        and ("Detected" in message or "deprecated" in message)
    ]
    assert not reports
