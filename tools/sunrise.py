"""Simulate the sunrise offline, play it on a WLED device, or light one channel at a time to calibrate.

  python tools/sunrise.py sim    [--duration 900] [--segments 131,131] [--quiet]
  python tools/sunrise.py stream --host HOST [--duration 900] [--speed 10] [--p0 0] [--hold 15]
  python tools/sunrise.py lux    --host HOST [--lead-in 10] [--hold 8] [--gap 4]

Needs Python 3.14 and aiohttp; Home Assistant is not involved.
"""

import argparse
import asyncio
from collections.abc import Awaitable, Callable
import itertools
import pathlib
import sys
import time
import types

import aiohttp

PKG = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "wled_sunrise"
_pkg = types.ModuleType(
    "wled_sunrise"
)  # the modules, without the Home Assistant __init__
_pkg.__path__ = [str(PKG)]
sys.modules.setdefault("wled_sunrise", _pkg)

from wled_sunrise.model import Params, Renderer, Segment, estimate_lux  # noqa: E402
from wled_sunrise.player import Outcome, Playback, RunSpec  # noqa: E402
from wled_sunrise.wled import BLOCKING, WledClient, WledError, gamma_table, probe  # noqa: E402


def params_from(a: argparse.Namespace) -> Params:
    """Sunrise parameters from the command line."""
    return Params(
        peak=a.peak,
        spread=a.spread,
        shape=a.shape,
        curve=a.curve,
        ease=a.ease,
        palette=a.palette,
        dither=a.dither,
        weights=tuple(a.lux),
    )


def describe(renderer: Renderer, frame: bytes) -> str:
    """Estimated lux, and the center and edge pixels of the first segment."""
    seg = renderer.segments[0]
    c = 4 * (seg.start + seg.length // 2)
    e = 4 * seg.start
    lux = estimate_lux(frame, renderer.prm.weights)
    return f"~{lux:8.2f} lx  center {tuple(frame[c : c + 4])!s:20} edge {tuple(frame[e : e + 4])}"


def cmd_sim(a: argparse.Namespace) -> int:
    """Render every frame and print smoothness metrics."""
    prm = params_from(a)
    segs, start = [], 0
    for n in a.segments:
        segs.append(Segment(start, n))
        start += n
    r = Renderer(prm, segs)
    where = {}
    for s, seg in enumerate(r.segments):
        for i in range(seg.length):
            where[seg.start + i] = (s, i)
    frames = int(a.duration * a.fps)
    prev: bytes | None = None
    prev_lux = 0.0
    worst = (0.0, 0.0)
    regress = events = hue_pops = sparkles = 0
    bumps = 0.0
    bump_samples = 0
    first_light = None
    marks = {round(x / 20 * frames) for x in range(21)}
    if not a.quiet:
        print(f"{'t':>6} {'p':>5}")
    for f in range(frames + 1):
        p = f / frames
        fr = r.frame(p)
        lx = estimate_lux(fr, prm.weights)
        if prev is not None:
            for k in range(len(fr)):
                if fr[k] < prev[k]:
                    regress += 1
                elif fr[k] > prev[k]:
                    g, ch = divmod(k, 4)
                    s, i = where[g]
                    seg = r.segments[s]
                    events += 1
                    pix = prev[4 * g : 4 * g + 4]
                    dom = max(range(4), key=lambda x: pix[x])
                    if ch != dom and pix[dom] < 20:
                        hue_pops += 1
                    near = [
                        seg.start + j for j in (i - 1, i + 1) if 0 <= j < seg.length
                    ]
                    if not any(pix) and all(
                        not any(prev[4 * q : 4 * q + 4]) for q in near
                    ):
                        sparkles += 1
            if p < 0.5 and f % 10 == 0:
                for seg in r.segments:
                    row = [fr[4 * (seg.start + i)] for i in range(seg.length)]
                    tv = sum(abs(x - y) for x, y in itertools.pairwise(row))
                    bumps += (tv - (2 * max(row) - row[0] - row[-1])) / 2
                    bump_samples += 1
            if first_light is None and lx > 0:
                first_light = p * a.duration
            if prev_lux > 0.12:
                step = (lx - prev_lux) / prev_lux
                if step > worst[0]:
                    worst = (step, p)
        if f in marks and not a.quiet:
            print(f"{p * a.duration:6.0f} {p:5.2f} {describe(r, fr)}")
        prev, prev_lux = fr, lx
    print(
        f"[{prm.palette}/{prm.dither}] events {events}; red speckle bumps per strip (first half) "
        f"{bumps / max(1, bump_samples):.1f}; isolated first-lights {sparkles}; hue pops {hue_pops}; "
        f"decreases {regress}; worst frame rise above 0.12 lx {worst[0] * 100:.2f}% at p={worst[1]:.2f}; "
        f"first light {first_light or 0:.1f} s"
    )
    return 0


async def cmd_stream(a: argparse.Namespace, client: WledClient) -> int:
    """Play a sunrise on the device until it ends, or Ctrl+C stops it and restores the light."""
    prm = params_from(a)
    _, cfg, problems = await probe(client)
    for problem in sorted(problems):
        print(f"{'error' if problem in BLOCKING else 'warning'}: {problem}")
    if problems & BLOCKING:
        return 1
    renderer: Renderer | None = None
    marks: set[int] = set()

    def animate(segments: list[Segment]) -> Renderer:
        nonlocal renderer
        renderer = Renderer(prm, segments)
        return renderer

    def progress(p: float) -> None:
        if renderer is not None and (step := int(p * 20) * 5) not in marks:
            marks.add(step)
            print(
                f"{time.strftime('%H:%M:%S')} {step:3d}%  {describe(renderer, renderer.frame(p))}",
                flush=True,
            )

    run = Playback(
        client,
        animate,
        RunSpec(
            duration_s=a.duration,
            start_progress=a.p0,
            speed=a.speed,
            fps=a.fps,
            hold_s=a.hold,
        ),
        gamma=gamma_table(cfg),
        on_progress=progress,
    )
    try:
        outcome = await run.run()
    except WledError as err:
        print(f"{time.strftime('%H:%M:%S')} error: {err}")
        return 1
    except asyncio.CancelledError:
        print(f"{time.strftime('%H:%M:%S')} stopped")
        raise
    print(f"{time.strftime('%H:%M:%S')} {outcome}")
    return 0 if outcome is Outcome.COMPLETED else 1


async def cmd_lux(a: argparse.Namespace, client: WledClient) -> int:
    """Black, then each channel alone at full, then all four; read the light meter during each hold."""
    state = await client.state()
    ids = [s["id"] for s in state["seg"] if s.get("stop", 0) > s.get("start", 0)]

    async def show(rgbw: tuple[int, int, int, int]) -> None:
        await client.post(
            {
                "on": True,
                "bri": 255,
                "tt": 0,
                "live": False,
                "seg": [
                    {"id": i, "on": True, "bri": 255, "fx": 0, "col": [list(rgbw)]}
                    for i in ids
                ],
            }
        )

    steps = [
        ("red", (255, 0, 0, 0)),
        ("green", (0, 255, 0, 0)),
        ("blue", (0, 0, 255, 0)),
        ("white", (0, 0, 0, 255)),
        ("all four", (255, 255, 255, 255)),
    ]
    t0 = time.monotonic()

    def stamp(what: str) -> None:
        print(f"{time.monotonic() - t0:6.1f} s  {what}", flush=True)

    try:
        await show((0, 0, 0, 0))
        stamp("black")
        await asyncio.sleep(a.lead_in)
        for name, rgbw in steps:
            await show(rgbw)
            stamp(name)
            await asyncio.sleep(a.hold)
            await show((0, 0, 0, 0))
            stamp("black")
            await asyncio.sleep(a.gap)
    finally:
        await client.post(
            {"on": state["on"], "bri": state["bri"], "tt": 0, "seg": state["seg"]}
        )
        stamp("restored")
    print(
        "Enter the lux above black for red, green, blue and white in the integration's options "
        "(Brightness calibration), or pass them to sim/stream with --lux R G B W."
    )
    return 0


async def on_device(
    command: Callable[[argparse.Namespace, WledClient], Awaitable[int]],
    a: argparse.Namespace,
) -> int:
    """Run a command against the device at --host."""
    async with aiohttp.ClientSession() as session:
        return await command(a, WledClient(session, a.host))


def main() -> int:
    """Parse the command line and run a command."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("sim", "stream"):
        sp = sub.add_parser(name)
        sp.add_argument("--duration", type=float, default=900, help="seconds")
        sp.add_argument("--peak", type=float, default=1.0)
        sp.add_argument("--spread", type=float, default=1.5)
        sp.add_argument("--shape", type=float, default=1.5)
        sp.add_argument("--curve", type=float, default=6.0)
        sp.add_argument("--ease", type=float, default=0.08)
        sp.add_argument("--fps", type=float, default=30)
        sp.add_argument("--palette", default="v2")
        sp.add_argument(
            "--dither", default="sweep4", choices=("r2", "sweep2", "sweep4")
        )
        sp.add_argument(
            "--lux",
            type=float,
            nargs=4,
            default=Params().weights,
            metavar=("R", "G", "B", "W"),
        )
    sim = sub.choices["sim"]
    sim.add_argument(
        "--segments",
        type=lambda s: [int(x) for x in s.split(",")],
        default=[131, 131],
        help="comma-separated segment lengths, laid end to end",
    )
    sim.add_argument("--quiet", action="store_true")
    st = sub.choices["stream"]
    st.add_argument("--host", required=True)
    st.add_argument("--speed", type=float, default=1.0)
    st.add_argument("--p0", type=float, default=0.0, help="starting progress, 0..1")
    st.add_argument(
        "--hold", type=float, default=15, help="seconds at the end before restoring"
    )
    lx = sub.add_parser("lux")
    lx.add_argument("--host", required=True)
    lx.add_argument("--lead-in", type=float, default=10)
    lx.add_argument("--hold", type=float, default=8)
    lx.add_argument("--gap", type=float, default=4)
    a = ap.parse_args()
    if a.cmd == "sim":
        return cmd_sim(a)
    try:
        return asyncio.run(on_device({"stream": cmd_stream, "lux": cmd_lux}[a.cmd], a))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
