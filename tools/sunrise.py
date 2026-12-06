"""Simulate the sunrise offline, play it on a WLED device, or light one channel at a time to calibrate.

  python tools/sunrise.py sim    [--duration 900] [--segments 131,131] [--quiet]
  python tools/sunrise.py stream --host HOST [--duration 900] [--speed 10] [--p0 0] [--hold 15]
  python tools/sunrise.py lux    --host HOST [--lead-in 10] [--hold 8] [--gap 4]

Needs only Python 3.10+; Home Assistant is not involved.
"""
import argparse
import itertools
import pathlib
import sys
import time
import types

PKG = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "wled_sunrise"
_pkg = types.ModuleType("wled_sunrise")  # import the modules without the Home Assistant __init__
_pkg.__path__ = [str(PKG)]
sys.modules.setdefault("wled_sunrise", _pkg)

from wled_sunrise.model import Params, Renderer, Segment, estimate_lux  # noqa: E402
from wled_sunrise.player import Playback, RunSpec  # noqa: E402
from wled_sunrise.wled import WledClient  # noqa: E402


def params_from(a):
    return Params(peak=a.peak, spread=a.spread, shape=a.shape, curve=a.curve, ease=a.ease,
                  palette=a.palette, dither=a.dither, weights=tuple(a.lux))


def device_segments(client):
    return [Segment(s["start"], s["stop"] - s["start"])
            for s in client.state()["seg"] if s.get("stop", 0) > s.get("start", 0)]


def describe(renderer, frame):
    seg = renderer.segments[0]
    c = 4 * (seg.start + seg.length // 2)
    e = 4 * seg.start
    lux = estimate_lux(frame, renderer.prm.weights)
    return f"~{lux:8.2f} lx  center {tuple(frame[c:c + 4])!s:20} edge {tuple(frame[e:e + 4])}"


def cmd_sim(a):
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
    prev, prev_lux = None, 0.0
    worst = (0.0, 0.0)
    regress = events = hue_pops = sparkles = 0
    bumps = bump_samples = 0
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
                    pix = prev[4 * g:4 * g + 4]
                    dom = max(range(4), key=lambda x: pix[x])
                    if ch != dom and pix[dom] < 20:
                        hue_pops += 1
                    near = [seg.start + j for j in (i - 1, i + 1) if 0 <= j < seg.length]
                    if not any(pix) and all(not any(prev[4 * q:4 * q + 4]) for q in near):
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
    print(f"[{prm.palette}/{prm.dither}] events {events}; red speckle bumps per strip (first half) "
          f"{bumps / max(1, bump_samples):.1f}; isolated first-lights {sparkles}; hue pops {hue_pops}; "
          f"decreases {regress}; worst frame rise above 0.12 lx {worst[0] * 100:.2f}% at p={worst[1]:.2f}; "
          f"first light {first_light or 0:.1f} s")


def cmd_stream(a):
    prm = params_from(a)
    client = WledClient(a.host)
    r = Renderer(prm, device_segments(client))
    marks = set()

    def progress(p):
        step = int(p * 20) * 5
        if step not in marks:
            marks.add(step)
            print(f"{time.strftime('%H:%M:%S')} {step:3d}%  {describe(r, r.frame(p))}", flush=True)

    def done(outcome, err):
        print(f"{time.strftime('%H:%M:%S')} {outcome}{f': {err}' if err else ''}", flush=True)

    run = Playback(a.host, lambda segs: Renderer(prm, segs),
                   RunSpec(duration_s=a.duration, start_progress=a.p0, speed=a.speed, fps=a.fps, hold_s=a.hold),
                   on_progress=progress, on_done=done)
    run.start()
    try:
        while run.is_alive():
            run.join(0.2)
    except KeyboardInterrupt:
        run.stop()
        run.join()
    for w in run.warnings:
        print(f"warning: {w}")
    return 0 if run.outcome in ("completed", "stopped") else 1


def cmd_lux(a):
    """Black, then each channel alone at full, then all four; read the light meter during each hold."""
    client = WledClient(a.host)
    state = client.state()
    ids = [s["id"] for s in state["seg"] if s.get("stop", 0) > s.get("start", 0)]

    def show(rgbw):
        client.post({"on": True, "bri": 255, "tt": 0, "live": False,
                     "seg": [{"id": i, "on": True, "bri": 255, "fx": 0, "col": [list(rgbw)]} for i in ids]})

    steps = [("red", (255, 0, 0, 0)), ("green", (0, 255, 0, 0)), ("blue", (0, 0, 255, 0)),
             ("white", (0, 0, 0, 255)), ("all four", (255, 255, 255, 255))]
    t0 = time.monotonic()
    stamp = lambda: f"{time.monotonic() - t0:6.1f} s"  # noqa: E731
    try:
        show((0, 0, 0, 0))
        print(f"{stamp()}  black", flush=True)
        time.sleep(a.lead_in)
        for name, rgbw in steps:
            show(rgbw)
            print(f"{stamp()}  {name}", flush=True)
            time.sleep(a.hold)
            show((0, 0, 0, 0))
            print(f"{stamp()}  black", flush=True)
            time.sleep(a.gap)
    finally:
        client.post({"on": state["on"], "bri": state["bri"], "tt": 0, "seg": state["seg"]})
        print(f"{stamp()}  restored", flush=True)
    print("Enter the lux above black for red, green, blue and white in the integration's options "
          "(Brightness calibration), or pass them to sim/stream with --lux R G B W.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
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
        sp.add_argument("--dither", default="sweep4", choices=("r2", "sweep2", "sweep4"))
        sp.add_argument("--lux", type=float, nargs=4, default=Params().weights, metavar=("R", "G", "B", "W"))
    sim = sub.choices["sim"]
    sim.add_argument("--segments", type=lambda s: [int(x) for x in s.split(",")], default=[131, 131],
                     help="comma-separated segment lengths, laid end to end")
    sim.add_argument("--quiet", action="store_true")
    st = sub.choices["stream"]
    st.add_argument("--host", required=True)
    st.add_argument("--speed", type=float, default=1.0)
    st.add_argument("--p0", type=float, default=0.0, help="starting progress, 0..1")
    st.add_argument("--hold", type=float, default=15, help="seconds at the end before restoring")
    lx = sub.add_parser("lux")
    lx.add_argument("--host", required=True)
    lx.add_argument("--lead-in", type=float, default=10)
    lx.add_argument("--hold", type=float, default=8)
    lx.add_argument("--gap", type=float, default=4)
    a = ap.parse_args()
    return {"sim": cmd_sim, "stream": cmd_stream, "lux": cmd_lux}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
