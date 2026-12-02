"""Example client for the Raspberry Pi side. Only needs numpy (no requests, no Flask).

    python client_example.py samples/thankyou.npy --server http://<VM IP>:8000
    python client_example.py samples/demo_sentence.npz --server http://<VM IP>:8000 --segment

In your own code:

    from client_example import predict
    result = predict(landmarks, fps=30, server="http://<VM IP>:8000")   # landmarks: (T, 543, 3)
    print(result["label"], result["prob"])
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import numpy as np

DEFAULT_SERVER = "http://localhost:8000"


def _post_npy(url: str, payload: bytes, timeout: float) -> dict:
    req = urllib.request.Request(url, data=payload, method="POST",
                                 headers={"Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:  # 4xx responses still carry a JSON body
        return json.loads(e.read())


def _encode(landmarks: np.ndarray, timestamps: np.ndarray | None) -> bytes:
    buf = io.BytesIO()
    # float16 halves the upload size; the server converts back to float32 (NaN survives)
    lm = np.asarray(landmarks, dtype=np.float16)
    if timestamps is None:
        np.save(buf, lm)
    else:
        np.savez(buf, landmarks=lm, timestamps=np.asarray(timestamps, dtype=np.float64))
    return buf.getvalue()


def predict(landmarks: np.ndarray, fps: float = 30.0, timestamps: np.ndarray | None = None,
            server: str = DEFAULT_SERVER, k: int = 5, timeout: float = 10.0,
            device: str = "pi") -> dict:
    """One sign. landmarks: (T, 543, 3), NaN for undetected parts.
    timestamps (seconds, one per frame) take precedence over fps when given."""
    url = f"{server.rstrip('/')}/predict?fps={fps}&k={k}&device={device}"
    return _post_npy(url, _encode(landmarks, timestamps), timeout)


def segment(landmarks: np.ndarray, fps: float = 30.0, timestamps: np.ndarray | None = None,
            server: str = DEFAULT_SERVER, k: int = 5, timeout: float = 30.0,
            device: str = "pi") -> dict:
    """A longer clip with several signs separated by lowering the hands."""
    url = f"{server.rstrip('/')}/segment?fps={fps}&k={k}&device={device}"
    return _post_npy(url, _encode(landmarks, timestamps), timeout)


class StreamClient:
    """Live mode: send frames as they are captured; the server cuts the signs.

        sc = StreamClient("http://<VM IP>:8000", device="pi1")
        for each captured frame:
            sc.add(points, t)              # points (543, 3), t = time.time() or camera time
            ...                            # add() uploads every `chunk` frames
        sc.close()                         # recognise the sign still in progress

    Every upload returns the signs that just ended (usually none); they are also kept in
    sc.results. Uploads run in the caller's thread; keep chunk >= 3 so the camera loop
    is not slowed down by network latency (or call add() from a separate thread).
    """

    def __init__(self, server: str = DEFAULT_SERVER, device: str = "pi", chunk: int = 5,
                 timeout: float = 5.0):
        self.base = server.rstrip("/")
        self.device, self.chunk, self.timeout = device, chunk, timeout
        self._pts: list[np.ndarray] = []
        self._ts: list[float] = []
        self._first = True
        self.results: list[dict] = []
        self.last_response: dict = {}

    def add(self, points: np.ndarray, t: float) -> list[dict]:
        self._pts.append(np.asarray(points))
        self._ts.append(float(t))
        return self.flush() if len(self._pts) >= self.chunk else []

    def flush(self) -> list[dict]:
        if not self._pts:
            return []
        url = f"{self.base}/stream?device={self.device}" + ("&reset=1" if self._first else "")
        res = _post_npy(url, _encode(np.stack(self._pts), np.array(self._ts)), self.timeout)
        self._pts, self._ts, self._first = [], [], False
        self.last_response = res
        done = res.get("results", [])
        self.results += done
        return done

    def close(self) -> list[dict]:
        done = self.flush()
        req = urllib.request.Request(f"{self.base}/stream/end?device={self.device}",
                                     data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            end = json.loads(resp.read()).get("results", [])
        self.results += end
        self._first = True
        return done + end


def _load(path: str) -> tuple[np.ndarray, np.ndarray | None]:
    obj = np.load(path, allow_pickle=False)
    if isinstance(obj, np.lib.npyio.NpzFile):
        return obj["landmarks"], (obj["timestamps"] if "timestamps" in obj.files else None)
    return obj, None


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Send keypoints (.npy / .npz) to the ASL server")
    ap.add_argument("path", help="(T, 543, 3) .npy, or .npz with landmarks [+ timestamps]")
    ap.add_argument("--server", default=DEFAULT_SERVER)
    ap.add_argument("--fps", type=float, default=30.0, help="used when the file has no timestamps")
    ap.add_argument("--segment", action="store_true", help="clip contains several signs")
    args = ap.parse_args()

    lm, ts = _load(args.path)
    fn = segment if args.segment else predict
    res = fn(lm, fps=args.fps, timestamps=ts, server=args.server)
    if "error" in res and "segments" not in res and not res.get("top"):
        print("error:", res["error"])
    elif args.segment:
        print(f"{len(res['segments'])} signs, {res['total_ms']} ms -> {res['text']!r}")
        for s in res["segments"]:
            flag = "  (low confidence)" if s["low_confidence"] else ""
            print(f"  {s['start_s']:6.2f}-{s['end_s']:6.2f}s  {s['label']}  {s['prob']:.0%}{flag}")
    else:
        print(f"{res['label']}  {res['prob']:.0%}  ({res['frames_used']} frames, {res['total_ms']} ms)")
        for t in res["top"]:
            print(f"  {t['prob']:6.1%}  {t['label']}")
    if res.get("warning"):
        print("warning:", res["warning"])
