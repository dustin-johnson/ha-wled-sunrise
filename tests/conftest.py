"""A fake WLED device, and a check that Home Assistant reports no deprecated API use."""

import asyncio
from collections.abc import AsyncIterator, Iterator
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


class _Receiver(asyncio.DatagramProtocol):
    def __init__(self, packets: list[bytes]) -> None:
        self.packets = packets

    def datagram_received(self, data: bytes, addr: tuple[str | Any, int]) -> None:
        self.packets.append(data)


class FakeWled:
    """Just enough of WLED for Playback."""

    def __init__(self) -> None:
        """Start with a light that's off, two segments of four RGBW pixels."""
        self.state = copy.deepcopy(STATE)
        self.info = dict(INFO)
        self.cfg: dict[str, Any] | None = {}  # None: hidden behind a settings PIN
        self.posts: list[dict[str, Any]] = []
        self.packets: list[bytes] = []
        app = web.Application()
        app.router.add_get("/json/info", self._info)
        app.router.add_get("/json/state", self._state)
        app.router.add_get("/cfg.json", self._cfg)
        app.router.add_post("/json/state", self._post)
        self.server = TestServer(app, host="127.0.0.1")
        self.session: aiohttp.ClientSession
        self.udp: asyncio.DatagramTransport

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
        for k in ("on", "bri"):
            if k in body:
                self.state[k] = body[k]
        for seg in body.get("seg", []):
            target = next(s for s in self.state["seg"] if s["id"] == seg["id"])
            target.update(
                {k: v for k, v in seg.items() if k in {"on", "bri", "fx", "col"}}
            )
        return web.json_response({"success": True})

    async def start(self) -> None:
        """Listen on ephemeral ports."""
        await self.server.start_server()
        self.udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _Receiver(self.packets), local_addr=("127.0.0.1", 0)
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
