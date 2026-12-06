"""Sunrise model: per-pixel, per-channel targets and their 8-bit quantization.

Pure Python with no dependencies, so the CLI in tools/ and the tests run it without Home Assistant.
"""

from dataclasses import dataclass
import itertools
import math

type Rgbw = tuple[float, float, float, float]
type Keyframes = tuple[tuple[float, Rgbw], ...]

R2_A1 = 0.7548776662466927  # R2 low-discrepancy sequence
R2_A2 = 0.5698402909980532

# Pillow lux with one channel at 255 on the author's valance; options override it per install.
DEFAULT_LUX = (78.0, 61.0, 26.0, 97.0)

# Sun elevation -> drive ratio per channel (R, G, B, W), not luminance share. Linear between stops.
KEYFRAME_SETS: dict[str, Keyframes] = {
    "v1": (
        (0.00, (1.00, 0.00, 0.00, 0.00)),
        (0.20, (1.00, 0.10, 0.00, 0.00)),
        (0.40, (1.00, 0.30, 0.00, 0.05)),
        (0.55, (1.00, 0.50, 0.00, 0.35)),
        (0.70, (0.55, 0.40, 0.00, 1.00)),
        (0.85, (0.55, 0.55, 0.30, 1.00)),
        (1.00, (1.00, 1.00, 1.00, 1.00)),
    ),
    "v2": (  # pure red until red is ~30 codes, so each step of a second channel is a small hue change
        (0.00, (1.00, 0.00, 0.00, 0.00)),  # ember
        (0.45, (1.00, 0.00, 0.00, 0.00)),  # ember, red ~30
        (0.55, (1.00, 0.25, 0.00, 0.00)),  # red-orange
        (0.65, (1.00, 0.45, 0.00, 0.15)),  # golden
        (0.75, (0.70, 0.45, 0.00, 1.00)),  # warm white
        (0.87, (0.60, 0.60, 0.30, 1.00)),  # neutral
        (1.00, (1.00, 1.00, 1.00, 1.00)),  # everything at full
    ),
}


@dataclass(frozen=True)
class Params:
    """Shape of the sunrise."""

    peak: float = 1.0  # 1.0 = every channel at 255 at the end
    spread: float = 1.5  # how far the edges lag the center
    shape: float = 1.5  # lag profile: 1 = tent, 2 = rounder
    curve: float = (
        6.0  # exponential steepness of brightness; higher = darker for longer
    )
    ease: float = 0.08  # fraction of the ramp over which the rise eases to a stop
    center: float = 0.5  # sun position along each segment, 0..1
    weights: Rgbw = DEFAULT_LUX
    palette: str = "v2"
    dither: str = "sweep4"  # r2 | sweep2 | sweep4
    lut_size: int = 1024


@dataclass(frozen=True)
class Segment:
    """A run of pixels treated as one strip."""

    start: int
    length: int


def ease_out(p: float, a: float) -> float:
    """Progress p (0..1) with its last fraction a easing to a stop."""
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    if a <= 0.0 or p < 1.0 - a:
        return p
    s = (
        p - (1.0 - a)
    ) / a  # cubic Hermite: value and slope continuous at 1-a, slope 0 at 1
    return (
        (1.0 - a) * (2 * s**3 - 3 * s**2 + 1)
        + a * (s**3 - 2 * s**2 + s)
        + (-2 * s**3 + 3 * s**2)
    )


def brightness(e: float, k: float) -> float:
    """Exponential rise from 0 to 1 over sun elevation e; k is its steepness."""
    return math.expm1(k * e) / math.expm1(k) if k > 1e-6 else e


def mix_ratio(e: float, kf: Keyframes) -> tuple[float, ...]:
    """Channel drive ratios at sun elevation e, linear between keyframes."""
    for (e0, r0), (e1, r1) in itertools.pairwise(kf):
        if e <= e1:
            t = 0.0 if e1 == e0 else (e - e0) / (e1 - e0)
            return tuple(a + (b - a) * t for a, b in zip(r0, r1, strict=True))
    return kf[-1][1]


def build_lut(prm: Params) -> list[list[float]]:
    """Per-channel drive (0..1) vs sun elevation, luminance-normalized and forced non-decreasing."""
    kf = KEYFRAME_SETS[prm.palette]
    w = [x / max(prm.weights) for x in prm.weights]
    y_end = sum(r * wc for r, wc in zip(kf[-1][1], w, strict=True))
    lut = [[0.0] * prm.lut_size for _ in range(4)]
    best = [0.0] * 4
    for j in range(prm.lut_size):
        e = j / (prm.lut_size - 1)
        ratio = mix_ratio(e, kf)
        y_mix = sum(r * wc for r, wc in zip(ratio, w, strict=True))
        y = y_end * brightness(e, prm.curve)
        for c in range(4):
            d = min(1.0, ratio[c] * y / y_mix) if y_mix > 0 else 0.0
            best[c] = max(best[c], d)
            lut[c][j] = best[c]
    return lut


def _thresholds(prm: Params, segments: list[Segment]) -> list[list[list[float]]]:
    """Per segment, per channel, per pixel rounding offset in [0, 1)."""
    out = []
    for s, seg in enumerate(segments):
        n = seg.length
        c = prm.center * (n - 1)
        if prm.dither == "r2":
            out.append(
                [
                    [
                        math.fmod(0.5 + (seg.start + i + 1) * R2_A1 + ch * R2_A2, 1.0)
                        for i in range(n)
                    ]
                    for ch in range(4)
                ]
            )
            continue
        # Ordered sweeps: each strip/side owns a slice of every code step, and inside its slice the threshold
        # falls with distance from the sun, so steps run center-outward one pixel at a time and neighbouring
        # strips (and, for sweep4, the two sides) take turns instead of stepping together.
        slots = 4 if prm.dither == "sweep4" else 2
        order: list[tuple[int, int | None]] = (
            [(0, 0), (1, 1), (0, 1), (1, 0)] if slots == 4 else [(0, None), (1, None)]
        )
        span = 1.0 / slots
        rows = []
        for ch in range(4):
            row = []
            for i in range(n):
                side = 0 if i <= c else 1
                d = abs(i - c) / ((c if side == 0 else (n - 1) - c) or 1.0)
                k = order.index((s % 2, side if slots == 4 else None))
                slot = (k + ch) % slots
                row.append(1.0 - (slot + 1) * span + span * (1.0 - d) * 0.999)
            rows.append(row)
        out.append(rows)
    return out


class Renderer:
    """Turns progress (0..1) into RGBW bytes for pixels 0..size-1. Pixels outside segments stay black."""

    def __init__(self, prm: Params, segments: list[Segment]) -> None:
        """Precompute the curves, lags and dither thresholds."""
        self.prm = prm
        self.segments = [s for s in segments if s.length > 0]
        if not self.segments:
            raise ValueError("no segments to render")
        self.size = max(s.start + s.length for s in self.segments)
        self.lut = build_lut(prm)
        self.peak_code = max(0, min(255, round(255 * prm.peak)))
        code = self.peak_code
        self.final_color = (
            code,
            code,
            code,
            code,
        )  # what frame(1.0) shows on every pixel
        self.lag = []
        for seg in self.segments:
            n = seg.length
            c = prm.center * (n - 1)
            half = max(c, (n - 1) - c) or 1.0
            self.lag.append(
                [1.0 + prm.spread * (abs(i - c) / half) ** prm.shape for i in range(n)]
            )
        self.theta = _thresholds(prm, self.segments)

    def frame(self, p: float) -> bytes:
        """RGBW bytes at progress p (0..1)."""
        out = bytearray(4 * self.size)
        pe = ease_out(p, self.prm.ease)
        n1 = self.prm.lut_size - 1
        scale = float(self.peak_code)
        lut = self.lut
        for seg, lag, theta in zip(self.segments, self.lag, self.theta, strict=True):
            k = 4 * seg.start
            for i in range(seg.length):
                e = pe ** lag[i] if pe > 0.0 else 0.0
                x = e * n1
                j = min(int(x), n1 - 1)
                f = x - j
                for ch in range(4):
                    row = lut[ch]
                    v = int(scale * (row[j] + (row[j + 1] - row[j]) * f) + theta[ch][i])
                    out[k] = min(v, 255)
                    k += 1
        return bytes(out)


def estimate_lux(frame: bytes, weights: Rgbw = DEFAULT_LUX) -> float:
    """Pillow lux if every pixel contributes an equal share of the measured full-strip lux."""
    n = len(frame) // 4
    return (
        sum(sum(frame[ch::4]) / 255.0 * weights[ch] / n for ch in range(4))
        if n
        else 0.0
    )
