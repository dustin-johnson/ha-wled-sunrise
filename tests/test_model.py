import itertools

import pytest

from wled_sunrise.model import KEYFRAME_SETS, Params, Renderer, Segment, brightness, ease_out, estimate_lux

TWIN = [Segment(0, 131), Segment(131, 131)]


def frames(r, steps=1500):
    return [r.frame(i / steps) for i in range(steps + 1)]


def test_ends():
    r = Renderer(Params(), TWIN)
    assert r.size == 262
    assert r.frame(0.0) == bytearray(4 * 262)
    assert set(r.frame(1.0)) == {255}


@pytest.mark.parametrize("dither", ["r2", "sweep2", "sweep4"])
@pytest.mark.parametrize("palette", sorted(KEYFRAME_SETS))
def test_never_dims(dither, palette):
    prev = None
    for fr in frames(Renderer(Params(dither=dither, palette=palette), TWIN), 800):
        if prev is not None:
            assert all(a >= b for a, b in zip(fr, prev, strict=True))
        prev = fr


def test_starts_red_in_the_center():
    r = Renderer(Params(), TWIN)
    first = next(fr for fr in frames(r) if any(fr))
    lit = [i for i in range(r.size) if any(first[4 * i:4 * i + 4])]
    assert all(first[4 * i + 1:4 * i + 4] == b"\0\0\0" for i in lit)
    assert all(abs(i % 131 - 65) <= 3 for i in lit)


def test_peak_scales_the_end():
    assert set(Renderer(Params(peak=0.5), TWIN).frame(1.0)) == {128}


def test_gaps_stay_black():
    r = Renderer(Params(), [Segment(0, 10), Segment(20, 10)])
    fr = r.frame(1.0)
    assert len(fr) == 120
    assert fr[40:80] == bytearray(40)
    assert set(fr[:40]) == set(fr[80:]) == {255}


def test_no_segments():
    with pytest.raises(ValueError, match="no segments"):
        Renderer(Params(), [Segment(0, 0)])


def test_curves():
    assert ease_out(0, 0.08) == 0 and ease_out(1, 0.08) == 1 and ease_out(0.5, 0.08) == 0.5
    xs = [ease_out(i / 1000, 0.08) for i in range(1001)]
    assert all(b >= a for a, b in itertools.pairwise(xs))
    assert brightness(0, 6) == 0 and brightness(1, 6) == pytest.approx(1)


def test_lux_rises_smoothly():
    r = Renderer(Params(), TWIN)
    lux = [estimate_lux(fr) for fr in frames(r, 15 * 60 * 30 // 10)]
    assert lux[-1] == pytest.approx(sum(Params().weights))
    worst = max((b - a) / a for a, b in itertools.pairwise(lux) if a > 0.5)
    assert worst < 0.05
