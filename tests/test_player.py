import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import time

import pytest

from wled_sunrise import player
from wled_sunrise.model import Params, Renderer
from wled_sunrise.player import COMPLETED, INTERRUPTED, STOPPED, Playback, RunSpec
from wled_sunrise.wled import WledClient, WledError, WledNotLive, gamma_table

INFO = {"name": "Test", "mac": "aabbccddeeff", "live": True, "leds": {"count": 8, "lc": 3, "rgbw": True}}
OFF = [0, 0, 0, 0]
STATE = {
    "on": False, "bri": 77, "ps": -1, "lor": 0, "nl": {"on": False},
    "seg": [
        {"id": 0, "start": 0, "stop": 4, "on": True, "bri": 255, "fx": 9, "col": [[9, 8, 7, 6], OFF, OFF]},
        {"id": 1, "start": 4, "stop": 8, "on": True, "bri": 200, "fx": 9, "col": [[1, 2, 3, 4], OFF, OFF]},
    ],
}


class FakeWled:
    """Just enough of WLED's JSON API and DDP receiver for Playback."""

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


def sunrise(prm=None):
    return lambda segments: Renderer(prm or Params(), segments)


class Ramp:
    """Not a sunrise: every channel rises together, and there's no final color to keep."""

    final_color = None

    def __init__(self, segments):
        self.size = max(s.start + s.length for s in segments)

    def frame(self, p):
        return bytes([round(p * 255)] * 4 * self.size)


def run(wled, spec, animate=None, **kw):
    r = Playback("127.0.0.1", animate or sunrise(), spec, client=wled.client(), **kw)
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
    r = run(wled, RunSpec(duration_s=0.2, fps=50), sunrise(Params(peak=0.5)))
    r.join(5)
    x = wled.posts[-1]["seg"][0]["col"][0][0]
    assert abs(gamma_table({})[x] - 128) <= 1  # gamma 2.2 skips some codes this high


def test_any_animation_without_a_final_color_restores(wled):
    r = run(wled, RunSpec(duration_s=0.2, fps=50), Ramp)
    r.join(5)
    assert r.outcome == COMPLETED
    assert wled.posts[-1]["seg"] == STATE["seg"] and wled.posts[-1]["on"] is False
    assert wled.frames()[-1][10:] == bytes([255] * 32)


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
    monkeypatch.setattr(player, "POLL_S", 0.05)
    r = run(wled, RunSpec(duration_s=60))
    time.sleep(0.3)
    wled.state["on"] = False
    r.join(5)
    assert r.outcome == INTERRUPTED
    assert r.live_confirmed
    assert wled.posts[-1] == {"live": False}


def test_stream_never_arrives(wled, monkeypatch):
    monkeypatch.setattr(player, "POLL_S", 0.05)
    wled.info["live"] = False
    r = run(wled, RunSpec(duration_s=60))
    r.join(5)
    assert r.outcome == "error" and isinstance(r.error, WledNotLive) and not r.live_confirmed
    assert wled.posts[-1]["seg"] == STATE["seg"] and wled.posts[-1]["on"] is False


def test_unreachable(socket_enabled):
    client = WledClient("127.0.0.1", http_port=9, timeout=0.5)
    r = Playback("127.0.0.1", sunrise(), RunSpec(duration_s=1), client=client)
    r.start()
    r.join(5)
    assert r.outcome == "error" and isinstance(r.error, WledError)
