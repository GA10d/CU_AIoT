"""Pretend to be the Raspberry Pi: replay saved keypoints to the server in real time.
Useful to test the server and the Mac monitor GUI before the Pi side is ready.

    python simulate_pi.py --server http://<VM IP>:5000                 # live /stream
    python simulate_pi.py --server http://<VM IP>:5000 --mode predict  # one upload per sign
    python simulate_pi.py samples/demo_sentence.npz --loop             # repeat forever
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import numpy as np

from client_example import DEFAULT_SERVER, StreamClient, _load, predict

SAMPLES = Path(__file__).resolve().parent / "samples"


def replay_stream(path: Path, server: str, device: str, chunk: int, speed: float):
    lm, ts = _load(str(path))
    if ts is None:
        ts = np.arange(len(lm)) / 30.0
    sc = StreamClient(server, device=device, chunk=chunk)
    start, base = time.time(), time.time() - ts[0]
    for points, t in zip(lm, ts):
        delay = start + (t - ts[0]) / speed - time.time()   # keep the original pace
        if delay > 0:
            time.sleep(delay)
        for r in sc.add(points.astype(np.float32), base + t):
            print(f"  [{time.time() - start:5.1f}s] {r['label']}  {r['prob']:.0%}"
                  + ("  (low confidence)" if r["low_confidence"] else ""))
        p = sc.last_response.get("partial") if sc.last_response else None
        if p and len(sc._pts) == 0:
            print(f"  [{time.time() - start:5.1f}s] ... {p['label']}?", end="\r")
    for r in sc.close():
        print(f"  [end] {r['label']}  {r['prob']:.0%}")


def replay_predict(paths: list[Path], server: str, device: str):
    for path in paths:
        lm, ts = _load(str(path))
        dur = (ts[-1] - ts[0]) if ts is not None else len(lm) / 30.0
        time.sleep(dur)   # as if the sign were being performed now
        r = predict(lm.astype(np.float32), timestamps=ts, server=server, device=device)
        r_ = r if "label" in r else {"label": r.get("error"), "prob": 0}
        print(f"  {path.name}: {r_['label']}  {r_['prob']:.0%}")
        time.sleep(1.0)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="*", type=Path, help="default: the bundled samples")
    ap.add_argument("--server", default=DEFAULT_SERVER)
    ap.add_argument("--device", default="pi-sim")
    ap.add_argument("--mode", choices=("stream", "predict"), default="stream")
    ap.add_argument("--chunk", type=int, default=5, help="frames per /stream upload")
    ap.add_argument("--speed", type=float, default=1.0, help="replay speed")
    ap.add_argument("--loop", action="store_true")
    args = ap.parse_args()

    while True:
        if args.mode == "stream":
            for f in args.files or [SAMPLES / "demo_sentence.npz"]:
                print(f"streaming {f.name} to {args.server} as {args.device!r}")
                replay_stream(f, args.server, args.device, args.chunk, args.speed)
        else:
            files = args.files or [SAMPLES / f"{w}.npy" for w in ("hello", "thankyou", "dog")]
            print(f"uploading {len(files)} signs to {args.server}/predict")
            replay_predict(files, args.server, args.device)
        if not args.loop:
            break
