"""A stock WLED device: its JSON API, its DDP realtime input, and the settings that affect streamed color."""

import asyncio
from enum import StrEnum
from typing import Any

import aiohttp
from yarl import URL

DDP_PORT = 4048
DDP_MAX_DATA = 1440  # 360 RGBW pixels per packet

type Json = dict[str, Any]


class WledError(Exception):
    """The WLED device could not be reached."""


class WledNotLive(WledError):
    """HTTP works, but the realtime stream never reaches the device."""


class Problem(StrEnum):
    """A device setting that stops or distorts the sunrise."""

    NO_WHITE = "no_white"
    REALTIME_OFF = "realtime_off"
    GAMMA_APPLIED = "gamma_applied"
    MAIN_SEGMENT_ONLY = "main_segment_only"
    AUTO_WHITE = "auto_white"


BLOCKING = frozenset({Problem.NO_WHITE, Problem.REALTIME_OFF})


class WledClient:
    """WLED's JSON API over HTTP, and its DDP realtime input over UDP."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        *,
        http_port: int = 80,
        ddp_port: int = DDP_PORT,
        timeout: float = 5.0,
    ) -> None:
        """Talk to the device at `host` through `session`."""
        self.host = host
        self.ddp_port = ddp_port
        self._session = session
        self._base = URL.build(scheme="http", host=host, port=http_port)
        self._timeout = timeout
        self._transport: asyncio.DatagramTransport | None = None
        self._seq = 0

    async def _request(
        self, path: str, body: Json | None = None, timeout: float | None = None
    ) -> Json:
        try:
            async with self._session.request(
                "GET" if body is None else "POST",
                self._base.with_path(path),
                json=body,
                timeout=aiohttp.ClientTimeout(total=timeout or self._timeout),
            ) as resp:
                resp.raise_for_status()
                result: Json = await resp.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise WledError(f"{self.host}{path}: {err!r}") from err
        return result

    async def info(self, timeout: float | None = None) -> Json:
        """Return /json/info."""
        return await self._request("/json/info", timeout=timeout)

    async def state(self, timeout: float | None = None) -> Json:
        """Return /json/state."""
        return await self._request("/json/state", timeout=timeout)

    async def cfg(self) -> Json:
        """Return /cfg.json."""
        return await self._request("/cfg.json")

    async def post(self, body: Json) -> None:
        """Apply a partial state."""
        await self._request("/json/state", body)

    async def open_stream(self) -> None:
        """Open the UDP endpoint that send_frame uses."""
        if self._transport is None:
            (
                self._transport,
                _,
            ) = await asyncio.get_running_loop().create_datagram_endpoint(
                asyncio.DatagramProtocol, remote_addr=(self.host, self.ddp_port)
            )

    def send_frame(self, data: bytes) -> None:
        """Send RGBW bytes for pixels 0..n-1 as one DDP frame, split into packets."""
        if self._transport is None:
            raise WledError(f"{self.host}: the stream isn't open")
        self._seq = self._seq % 15 + 1
        for off in range(0, len(data), DDP_MAX_DATA):
            chunk = data[off : off + DDP_MAX_DATA]
            flags = (
                0x41 if off + DDP_MAX_DATA >= len(data) else 0x40
            )  # v1, push on the last packet
            header = (
                bytes((flags, self._seq, 0x1B, 0x01))
                + off.to_bytes(4)
                + len(chunk).to_bytes(2)
            )
            self._transport.sendto(header + chunk)

    def close(self) -> None:
        """Close the UDP endpoint."""
        if self._transport is not None:
            self._transport.close()
            self._transport = None


def gamma_table(cfg: Json) -> list[int] | None:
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


def check_device(info: Json, cfg: Json) -> set[Problem]:
    """Settings that stop (BLOCKING) or distort the sunrise."""
    problems = set()
    leds = info.get("leds", {})
    if not (leds.get("lc", 0) & 0x02 or leds.get("rgbw")):
        problems.add(Problem.NO_WHITE)
    live = cfg.get("if", {}).get("live", {})
    if not live.get("en", True):
        problems.add(Problem.REALTIME_OFF)
    if not live.get("no-gc", True) and gamma_table(cfg) is not None:
        problems.add(Problem.GAMMA_APPLIED)
    if live.get("mso"):
        problems.add(Problem.MAIN_SEGMENT_ONLY)
    led = cfg.get("hw", {}).get("led", {})
    modes = [led.get("rgbwm", 255)] + [b.get("rgbwm", 0) for b in led.get("ins", [])]
    if any(m in {1, 2, 4} for m in modes):
        problems.add(Problem.AUTO_WHITE)
    return problems


async def probe(client: WledClient) -> tuple[Json, Json, set[Problem]]:
    """Info, cfg (empty if a settings PIN hides it, so WLED defaults are assumed) and check_device's problems."""
    info = await client.info()
    try:
        cfg = await client.cfg()
    except WledError:
        cfg = {}
    return info, cfg, check_device(info, cfg)
