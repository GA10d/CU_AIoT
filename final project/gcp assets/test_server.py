"""Self-test of the server with the bundled samples. No network needed (Flask test client).

    python test_server.py
"""

import io
import json
import sys
from pathlib import Path

import numpy as np

from app import app

SAMPLES = Path(__file__).resolve().parent / "samples"
client = app.test_client()
failures = 0


def check(name: str, ok: bool, detail: str = ""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))


def npy_bytes(arr) -> bytes:
    buf = io.BytesIO()
    np.save(buf, arr)
    return buf.getvalue()


def post_npy(path: str, arr, **query):
    return client.post(path, data=npy_bytes(arr), query_string=query,
                       content_type="application/octet-stream")


# health / vocab
r = client.get("/health")
check("GET /health", r.status_code == 200 and r.json["vocab_size"] == 250, str(r.json))
r = client.get("/vocab")
check("GET /vocab", len(r.json["words"]) == 250)

# one sign per file
for word in ("hello", "thankyou", "dog"):
    arr = np.load(SAMPLES / f"{word}.npy")
    r = post_npy("/predict", arr)
    j = r.json
    check(f"/predict {word}.npy", r.status_code == 200 and j["word"] == word,
          f"{j['label']} {j['prob']:.0%}, {j['frames_used']} frames, {j['total_ms']} ms")

    # float16 upload (what client_example.py sends) gives the same answer
    j16 = post_npy("/predict", arr.astype(np.float16)).json
    check(f"  float16 upload", j16["word"] == word and abs(j16["prob"] - j["prob"]) < 0.02,
          f"{j16['prob']:.4f} vs {j['prob']:.4f}")

    # JSON with null for undetected points
    lists = np.where(np.isnan(arr), None, arr.astype(object)).tolist()
    jj = client.post("/predict", json={"landmarks": lists, "fps": 30}).json
    check(f"  JSON upload", jj["word"] == word and abs(jj["prob"] - j["prob"]) < 1e-3)

# multipart upload
arr = np.load(SAMPLES / "hello.npy")
r = client.post("/predict", data={"file": (io.BytesIO(npy_bytes(arr)), "x.npy"), "k": "3"},
                content_type="multipart/form-data")
check("multipart upload + k=3", r.json.get("word") == "hello" and len(r.json["top"]) == 3)

# several signs: SAMPLES/demo_sentence.npz = THANK YOU, SORRY, YES, NO, GOOD
# (SORRY and GOOD are not in the 250-word vocabulary)
with open(SAMPLES / "demo_sentence.npz", "rb") as f:
    r = client.post("/segment", data=f.read(), content_type="application/octet-stream")
j = r.json
words = [s["word"] for s in j["segments"]]
check("/segment demo_sentence.npz", r.status_code == 200 and len(words) == 5
      and [words[i] for i in (0, 2, 3)] == ["thankyou", "yes", "no"],
      f"{words}, text={j['text']!r}, {j['total_ms']} ms")
print("      " + "\n      ".join(
    f"{s['start_s']:5.2f}-{s['end_s']:5.2f}s  {s['label']:<12} {s['prob']:.0%}"
    + ("  low confidence" if s["low_confidence"] else "") for s in j["segments"]))

# live stream: the same clip in chunks of 5 frames, as the Pi would send it
d = np.load(SAMPLES / "demo_sentence.npz")
lm, ts = d["landmarks"], d["timestamps"] + 1000.0   # device clock need not start at 0
seq0 = client.get("/monitor/results").json["last_seq"]
live, partials, states, first = [], 0, set(), None
for i in range(0, len(lm), 5):
    buf = io.BytesIO()
    np.savez(buf, landmarks=lm[i:i + 5], timestamps=ts[i:i + 5])
    j = client.post("/stream", query_string={"device": "test", "reset": int(i == 0)},
                    data=buf.getvalue(), content_type="application/octet-stream").json
    live += j["results"]
    partials += j["partial"] is not None
    states.add(j["seg"]["state"])
    first = first or j
live += client.post("/stream/end", query_string={"device": "test"}).json["results"]
words = [s["word"] for s in live]
check("/stream demo_sentence in 5-frame chunks", len(words) == 5
      and [words[i] for i in (0, 2, 3)] == ["thankyou", "yes", "no"]
      and live[0]["start_s"] < 2.0, f"{words}, {partials} partial guesses")
seg = first["seg"]
check("  segmenter state in replies", first["new_stream"] == "reset" and states == {"rest", "signing", "ending"}
      and 0 < seg["enter_y"] < 1 and seg["enter_y"] < seg["exit_y"] and seg["enter"] > seg["exit"],
      f"new_stream={first['new_stream']}, states={sorted(states)}, enter {seg['enter']} at y={seg['enter_y']}")

# monitor feed sees every streamed frame and result
r = client.get("/monitor/frames", query_string={"after": seq0})
f = np.load(io.BytesIO(r.data))
check("/monitor/frames", len(f["seq"]) == len(lm) and f["landmarks"].shape == (len(lm), 543, 3)
      and np.allclose(f["ts"], ts), f"{len(f['seq'])} frames")
check("  per-frame segmenter state", set(np.unique(f["seg_state"]).tolist()) == {0, 1, 2}
      and np.isfinite(f["seg_enter"]).all(), f"{(f['seg_state'] == 1).sum()} frames signing")
res = client.get("/monitor/results", query_string={"after": 0}).json["results"]
mine = [x for x in res if x["device"] == "test"]
check("/monitor/results", [x["word"] for x in mine if x["kind"] != "event"] == words
      and [x["reason"] for x in mine if x.get("event") == "stream_start"][-1:] == ["reset"],
      f"{len(res)} results total")

# frame upload (/stream_frames): server-side MediaPipe on JPEG frames. No person in these
# synthetic frames, so only the plumbing is checked; real video: see Raspberry Pi/README.md
import extractor  # noqa: E402
if extractor.available():
    import cv2  # noqa: E402
    jpgs = [cv2.imencode(".jpg", np.full((240, 320, 3), 40 * i % 255, np.uint8))[1].tobytes()
            for i in range(6)]
    buf = io.BytesIO()
    np.savez(buf, jpeg=np.frombuffer(b"".join(jpgs), np.uint8),
             sizes=np.array([len(j) for j in jpgs]), timestamps=np.arange(6) / 15 + 500.0)
    r = client.post("/stream_frames", query_string={"device": "jpeg-test", "reset": 1, "wait": 1},
                    data=buf.getvalue(), content_type="application/octet-stream")
    j = r.json
    check("/stream_frames (6 blank JPEGs)", r.status_code == 200 and j["frames_in"] == 6
          and j["queued"] == 0 and j["extract_ms"] > 0
          and j["hands"] == {"left": False, "right": False},
          f"{j.get('extract_ms')} ms/frame" if r.status_code == 200 else str(j))
    client.post("/stream/end", query_string={"device": "jpeg-test"})
    bad = io.BytesIO()
    np.savez(bad, jpeg=np.zeros(10, np.uint8), sizes=np.array([5, 5]), timestamps=np.array([0.0, 0.1]))
    r = client.post("/stream_frames", data=bad.getvalue(), content_type="application/octet-stream")
    check("/stream_frames broken JPEG -> 400", r.status_code == 400, r.json.get("error"))
else:
    print("SKIP  /stream_frames (mediapipe or models/holistic_landmarker.task missing)")

# errors
r = post_npy("/predict", np.zeros((10, 100, 3), np.float32))
check("wrong shape -> 400", r.status_code == 400, r.json["error"])
r = client.post("/predict", data=b"not an array", content_type="application/octet-stream")
check("garbage body -> 400", r.status_code == 400)
r = post_npy("/predict", np.full((20, 543, 3), np.nan, np.float32))
check("no hands -> 422", r.status_code == 422 and r.json["word"] is None)
r = client.post("/predict", json={"landmarks": np.load(SAMPLES / "hello.npy")[:5].tolist(),
                                  "timestamps": [0, 1, 2]})
check("timestamps length mismatch -> 400", r.status_code == 400, r.json["error"])
r = post_npy("/predict", np.load(SAMPLES / "hello.npy"), fps=10)
check("low fps -> warning", "warning" in r.json)

print("\nall passed" if not failures else f"\n{failures} FAILED")
sys.exit(1 if failures else 0)
