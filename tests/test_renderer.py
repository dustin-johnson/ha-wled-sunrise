import copy
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from wled_sunrise import renderer
from wled_sunrise.model import Params
from wled_sunrise.renderer import (
    COMPLETED,
    INTERRUPTED,
    STOPPED,
    RunSpec,
    SunriseRun,
    WledClient,
    WledNotLive,
    WledUnsupported,
    check_device,
    color_input_for,
    gamma_table,
)

INFO = {"name": "Test", "mac": "aabbccddeeff", "live": True, "leds": {"count": 8, "lc": 3, "rgbw": True}}
STATE = {
    "on": False, "bri": 77, "ps": -1, "lor": 0, "nl": {"on": False},
    "seg": [
        {"id": 0, "start": 0, "stop": 4, "on": True, "bri": 255, "fx": 9, "col": [[9, 8, 7, 6], [0, 0, 0, 0], [0, 0, 0, 0]]},
        {"id": 1, "start": 4, "stop": 8, "on": True, "bri": 200, "fx": 9, "col": [[1, 2, 3, 4], [0, 0, 0, 0], [0, 0, 0, 0]]},
    ],
}


class FakeWled:
    """Just enough of WLED's JSON API and DDP receiver for SunriseRun."""

    def __init__(self, cfg=None):
        self.state = copy.deepcopy(STATE)
        self.cfg = cfg if cfg is not None else {}
        self.info = dict(INFO)
        self.posts = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._reply({"/json/info": fake.info, "/json/state": fake.state, "/cfg.json": fake.cfg}[self.path])

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.apply(body)
                self._reply({"success": True})

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.udp.settimeout(0.5)
        self._thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self._thread.start()

    def apply(self, body):
        self.posts.append(body)
        for k in ("on", "bri"):
            if k in body:
                self.state[k] = body[k]
        for seg in body.get("seg", []):
            target = next(s for s in self.state["seg"] if s["id"] == seg["id"])
            target.update({k: v for k, v in seg.items() if k in ("on", "bri", "fx", "col")})

    def client(self):
        return WledClient("127.0.0.1", http_port=self.http.server_port, ddp_port=self.udp.getsockname()[1])

    def frames(self):
        out = []
        self.udp.settimeout(0.05)
        while True:
            try:
                pkt = self.udp.recv(2000)
            except TimeoutError:
                return out
            out.append(pkt)

    def close(self):
        self.http.shutdown()
        self.http.server_close()
        self._thread.join()
        self.udp.close()


@pytest.fixture
def wled(socket_enabled):
    fake = FakeWled()
    yield fake
    fake.close()


def run(wled, spec, **kw):
    r = SunriseRun("127.0.0.1", Params(), spec, client=wled.client(), **kw)
    r.start()
    return r


def test_completes_and_hands_off(wled):
    progress = []
    r = run(wled, RunSpec(duration_s=0.3, fps=50), on_progress=progress.append)
    r.join(5)
    assert r.outcome == COMPLETED and r.error is None
    assert progress[0] < 0.01 and progress[-1] == 1.0
    first, last = wled.posts[0], wled.posts[-1]
    assert first["bri"] == 255 and all(s["col"][0] == [0, 0, 0, 0] for s in first["seg"])
    assert last["live"] is False and all(s["col"][0] == [255] * 4 for s in last["seg"])
    pkts = wled.frames()
    hdr, data = pkts[-1][:10], pkts[-1][10:]
    assert hdr[0] == 0x41 and hdr[2] == 0x1B and hdr[3] == 1
    assert int.from_bytes(hdr[4:8], "big") == 0 and int.from_bytes(hdr[8:10], "big") == 32
    assert data == bytes([255] * 32)


def test_partial_peak_hands_off_through_gamma(wled):
    r = SunriseRun("127.0.0.1", Params(peak=0.5), RunSpec(duration_s=0.2, fps=50), client=wled.client())
    r.start()
    r.join(5)
    x = wled.posts[-1]["seg"][0]["col"][0][0]
    assert abs(gamma_table({})[x] - 128) <= 1  # gamma 2.2 skips some codes this high


def test_stop_restores(wled):
    r = run(wled, RunSpec(duration_s=60))
    time.sleep(0.3)
    r.stop()
    r.join(5)
    assert r.outcome == STOPPED
    last = wled.posts[-1]
    assert last["on"] is False and last["bri"] == 77 and last["live"] is False
    assert last["seg"] == STATE["seg"]


def test_hold_then_restore(wled):
    r = run(wled, RunSpec(duration_s=0.2, hold_s=0.3, fps=50))
    r.join(5)
    assert r.outcome == COMPLETED
    assert wled.posts[-1]["seg"] == STATE["seg"]


def test_someone_else_changes_the_light(wled, monkeypatch):
    monkeypatch.setattr(renderer, "POLL_S", 0.05)
    r = run(wled, RunSpec(duration_s=60))
    time.sleep(0.3)
    wled.state["on"] = False
    r.join(5)
    assert r.outcome == INTERRUPTED
    assert r.live_confirmed
    assert wled.posts[-1] == {"live": False}


def test_stream_never_arrives(wled, monkeypatch):
    monkeypatch.setattr(renderer, "POLL_S", 0.05)
    wled.info["live"] = False
    r = run(wled, RunSpec(duration_s=60))
    r.join(5)
    assert r.outcome == "error" and isinstance(r.error, WledNotLive) and not r.live_confirmed
    assert wled.posts[-1]["seg"] == STATE["seg"] and wled.posts[-1]["on"] is False


def test_unreachable(socket_enabled):
    r = SunriseRun("127.0.0.1", Params(), RunSpec(duration_s=1), client=WledClient("127.0.0.1", http_port=9, timeout=0.5))
    r.start()
    r.join(5)
    assert r.outcome == "error" and isinstance(r.error, renderer.WledError)


def test_large_frames_split():
    sent = []
    c = WledClient("127.0.0.1")
    c._sock = type("S", (), {"sendto": lambda self, b, a: sent.append(b), "close": lambda self: None})()
    c._addr = ("127.0.0.1", 4048)
    c.send_frame(bytes(4 * 500))
    assert [p[0] for p in sent] == [0x40, 0x41]
    assert [int.from_bytes(p[4:8], "big") for p in sent] == [0, 1440]
    assert [len(p) - 10 for p in sent] == [1440, 560]


def test_gamma():
    assert gamma_table({"light": {"gc": {"col": 1.0, "val": 2.2}}}) is None
    t = gamma_table({"light": {"gc": {"col": 2.2, "val": 2.2}}})
    assert t[0] == 0 and t[255] == 255 and t[128] == 56
    assert color_input_for(255, t) == 255 and t[color_input_for(56, t)] == 56
    assert color_input_for(100, None) == 100


def test_check_device():
    assert check_device(INFO, {}) == []
    with pytest.raises(WledUnsupported):
        check_device({"leds": {"lc": 1, "rgbw": False}}, {})
    with pytest.raises(WledUnsupported):
        check_device(INFO, {"if": {"live": {"en": False}}})
    warned = check_device(INFO, {"if": {"live": {"no-gc": False, "mso": True}}, "hw": {"led": {"rgbwm": 1}}})
    assert len(warned) == 3
