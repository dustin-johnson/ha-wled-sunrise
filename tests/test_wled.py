import pytest

from wled_sunrise.wled import WledClient, WledUnsupported, check_device, color_input_for, gamma_table

INFO = {"name": "Test", "mac": "aabbccddeeff", "leds": {"count": 8, "lc": 3, "rgbw": True}}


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
