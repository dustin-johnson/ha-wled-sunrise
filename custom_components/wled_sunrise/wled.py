"""A stock WLED device: its JSON API, its DDP realtime input, and the settings that affect streamed color."""
from __future__ import annotations

import json
import socket
import urllib.request

DDP_PORT = 4048
DDP_MAX_DATA = 1440   # 360 RGBW pixels per packet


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


def probe(client: WledClient) -> tuple[dict, dict, list[str]]:
    """info, cfg (empty if a settings PIN hides it, so WLED defaults are assumed) and check_device's warnings."""
    info = client.info()
    try:
        cfg = client.cfg()
    except WledError:
        cfg = {}
    return info, cfg, check_device(info, cfg)
