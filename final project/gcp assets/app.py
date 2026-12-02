"""ASL word recognition HTTP server (Flask). Input: MediaPipe Holistic keypoints, not video.

Endpoints (full spec in API.md):
    GET  /health                 -> {"status": "ok", ...}
    GET  /vocab                  -> the 250 words
    POST /predict                one sign (T, 543, 3)               -> word + top-5
    POST /segment                a clip with several signs, split where the hands are
                                 lowered                            -> one word per sign
    POST /stream?device=pi1      live: small chunks of frames as they are captured; the
                                 server splits and recognises on the fly
    POST /stream/end?device=pi1  end of a live stream (recognise the sign in progress)
    GET  /monitor/frames?after=N every frame received since N (.npz)  } used by the Mac
    GET  /monitor/results?after=N every result since N (JSON)         } monitor GUI

Run:
    python app.py                                        # dev server on 0.0.0.0:8000
    gunicorn -w 1 --threads 8 -b 0.0.0.0:8000 app:app    # production (setup_vm.sh)
Keep ONE worker process: the live streams and the monitor feed are held in memory.
"""

from __future__ import annotations

import io
import os
import threading
import time

import numpy as np
from flask import Flask, Response, jsonify, request

from landmarks import as_landmarks, trim_to_hands
from monitor import Monitor
from segmentation import TARGET_FPS, OnlineSegmenter, resample, segment_signs
from word_model import SignWordModel, WordResult, pretty

LOW_CONF = 0.5          # below this the sign is probably not in the vocabulary
LOW_FPS_WARNING = 20.0  # the model was trained on ~30 fps video
MAX_TOP_K = 20
STREAM_IDLE_RESET = 5.0  # s without data from a device -> its next chunk starts a new stream
PARTIAL_EVERY = 0.3      # s between live "sign in progress" guesses on /stream
PARTIAL_MIN_FRAMES = 8

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024
app.json.sort_keys = False

model = SignWordModel()
model_lock = threading.Lock()   # a TFLite interpreter must not run on two threads at once
monitor = Monitor()


class BadRequest(Exception):
    pass


@app.errorhandler(BadRequest)
def _bad_request(e):
    return jsonify(error=str(e)), 400


@app.errorhandler(413)
def _too_large(_):
    return jsonify(error=f"request larger than {app.config['MAX_CONTENT_LENGTH'] >> 20} MB"), 413


# --------------------------------------------------------------------------------------
# Request parsing
# --------------------------------------------------------------------------------------

def _param(name: str, body: dict):
    """Look a parameter up in the JSON body, then the form, then the query string."""
    if name in body:
        return body[name]
    return request.form.get(name, request.args.get(name))


def _load_array_file(raw: bytes) -> tuple[np.ndarray, np.ndarray | None]:
    try:
        obj = np.load(io.BytesIO(raw), allow_pickle=False)
    except Exception as e:  # noqa: BLE001 - any parse failure is the client's fault
        raise BadRequest(f"body is not a valid .npy/.npz file: {e}") from None
    if isinstance(obj, np.lib.npyio.NpzFile):
        if "landmarks" not in obj.files:
            raise BadRequest(f".npz must contain 'landmarks' (found {obj.files})")
        ts = obj["timestamps"] if "timestamps" in obj.files else None
        return obj["landmarks"], ts
    return obj, None


def read_request() -> tuple[np.ndarray, np.ndarray | None, float, dict]:
    """-> (landmarks (T, 543, 3), timestamps in seconds (T,) or None, fps, JSON body or {}).
    Frames whose timestamp does not advance are dropped."""
    body: dict = {}
    if request.is_json:
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or "landmarks" not in body:
            raise BadRequest('JSON body must be an object with a "landmarks" field')
        try:  # JSON null -> NaN
            lm = np.array(body["landmarks"], dtype=np.float32)
        except (TypeError, ValueError) as e:
            raise BadRequest(f"landmarks: {e} (every frame needs all 543 points; "
                             "use null for missing ones)") from None
        ts = body.get("timestamps")
    elif "file" in request.files:
        lm, ts = _load_array_file(request.files["file"].read())
    else:
        raw = request.get_data()
        if not raw:
            raise BadRequest("empty request: send a .npy/.npz body, a 'file' upload, or JSON")
        lm, ts = _load_array_file(raw)

    try:
        lm = as_landmarks(lm)
    except ValueError as e:
        raise BadRequest(str(e)) from None
    if len(lm) == 0:
        raise BadRequest("landmarks has 0 frames")

    fps = _param("fps", body)
    try:
        fps = float(fps) if fps is not None else TARGET_FPS
    except ValueError:
        raise BadRequest(f"fps must be a number, got {fps!r}") from None
    if not fps > 0:
        raise BadRequest("fps must be > 0")

    if ts is not None:
        ts = np.asarray(ts, dtype=np.float64).reshape(-1)
        if len(ts) != len(lm):
            raise BadRequest(f"timestamps has {len(ts)} entries but landmarks has {len(lm)} frames")
        if not np.all(np.isfinite(ts)):
            raise BadRequest("timestamps must be finite numbers (seconds)")
        prev_max = np.maximum.accumulate(np.r_[-np.inf, ts[:-1]])
        keep = ts > prev_max
        lm, ts = lm[keep], ts[keep]
    return lm, ts, fps, body


def _timestamps(lm: np.ndarray, ts: np.ndarray | None, fps: float) -> np.ndarray:
    return ts if ts is not None else np.arange(len(lm), dtype=np.float64) / fps


def _top_k(body: dict) -> int:
    k = _param("k", body)
    try:
        return min(max(int(k), 1), MAX_TOP_K) if k is not None else 5
    except ValueError:
        raise BadRequest(f"k must be an integer, got {k!r}") from None


def _device(body: dict) -> str:
    return str(_param("device", body) or request.remote_addr or "unknown")[:64]


def _fps(ts: np.ndarray) -> float | None:
    return round((len(ts) - 1) / (ts[-1] - ts[0]), 1) if len(ts) > 1 and ts[-1] > ts[0] else None


# --------------------------------------------------------------------------------------
# Recognition
# --------------------------------------------------------------------------------------

def recognize(lm: np.ndarray, ts: np.ndarray, k: int) -> WordResult:
    """Same steps as the Mac demo: resample to ~30 fps, trim to where a hand is visible."""
    arr, _ = trim_to_hands(resample(lm, ts))
    if len(arr) == 0:
        return WordResult([], 0, 0.0)
    with model_lock:
        return model.predict(arr, k=k)


def result_json(r: WordResult) -> dict:
    if not r.top:
        return {"word": None, "label": None, "prob": 0.0, "low_confidence": True,
                "top": [], "frames_used": 0, "infer_ms": 0.0,
                "error": "no hand detected"}
    return {
        "word": r.word,
        "label": pretty(r.word),
        "prob": round(r.prob, 4),
        "low_confidence": r.prob < LOW_CONF,
        "top": [{"word": w, "label": pretty(w), "prob": round(p, 4)} for w, p in r.top],
        "frames_used": r.frames_used,
        "infer_ms": round(r.infer_ms, 1),
    }


def _with_warnings(out: dict, ts: np.ndarray) -> dict:
    fps = _fps(ts)
    out["input_fps"] = fps
    if fps is not None and fps < LOW_FPS_WARNING:
        out["warning"] = (f"input is about {fps} fps; the model was trained on ~30 fps, "
                          "so fast signs may be recognised poorly")
    return out


# --------------------------------------------------------------------------------------
# Routes: one-shot
# --------------------------------------------------------------------------------------

@app.get("/health")
def health():
    return jsonify(status="ok", model="kaggle-asl-signs-1st-place", vocab_size=len(model.words),
                   streams=len(streams))


@app.get("/vocab")
def vocab():
    return jsonify(words=[{"word": w, "label": pretty(w)} for w in model.words])


@app.post("/predict")
def predict():
    t0 = time.perf_counter()
    lm, ts, fps, body = read_request()
    ts = _timestamps(lm, ts, fps)
    device = _device(body)
    clip = monitor.new_clip()
    monitor.add_frames(clip, lm, ts)

    r = recognize(lm, ts, _top_k(body))
    res = result_json(r)
    monitor.add_result(kind="predict", device=device, clip=clip,
                       start_s=0.0, end_s=round(float(ts[-1] - ts[0]), 3), **res)
    out = _with_warnings({**res, "frames_in": len(lm)}, ts)
    out["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    app.logger.info("predict %s %d frames -> %s %.2f", device, len(lm), r.word, r.prob)
    return jsonify(out), (200 if r.top else 422)


@app.post("/segment")
def segment():
    t0 = time.perf_counter()
    lm, ts, fps, body = read_request()
    ts = _timestamps(lm, ts, fps)
    k, device = _top_k(body), _device(body)
    clip = monitor.new_clip()
    monitor.add_frames(clip, lm, ts)

    segments = []
    for a, b in segment_signs(lm, ts):
        res = result_json(recognize(lm[a:b + 1], ts[a:b + 1], k))
        span = {"start_s": round(float(ts[a] - ts[0]), 3), "end_s": round(float(ts[b] - ts[0]), 3)}
        segments.append({"start_frame": a, "end_frame": b, **span, **res})
        monitor.add_result(kind="segment", device=device, clip=clip, **span, **res)
    out = {
        # confident words only; low-confidence ones are usually signs outside the vocabulary
        "text": " ".join(s["label"] for s in segments if s["word"] and not s["low_confidence"]),
        "segments": segments,
        "frames_in": len(lm),
    }
    out = _with_warnings(out, ts)
    out["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    app.logger.info("segment %s %d frames -> %d signs: %s", device, len(lm), len(segments), out["text"])
    return jsonify(out)


# --------------------------------------------------------------------------------------
# Routes: live stream
# --------------------------------------------------------------------------------------

class StreamState:
    """One live stream per device: an online segmenter fed chunk by chunk."""

    def __init__(self):
        self.seg = OnlineSegmenter()
        self.lock = threading.Lock()
        self.clip = monitor.new_clip()
        self.t0: float | None = None       # first timestamp (results are reported from 0)
        self.last_ts = -np.inf
        self.next_t = 0.0                  # clock for chunks sent without timestamps
        self.last_seen = time.time()
        self.last_partial = -np.inf
        self.partial: dict | None = None


streams: dict[str, StreamState] = {}
streams_lock = threading.Lock()


def _stream_state(device: str, fresh: bool = False) -> StreamState:
    with streams_lock:
        st = streams.get(device)
        if fresh or st is None or time.time() - st.last_seen > STREAM_IDLE_RESET:
            st = streams[device] = StreamState()
        st.last_seen = time.time()
        return st


def _finish(st: StreamState, device: str, done, k: int) -> dict:
    arr, ts = done
    res = result_json(recognize(arr, ts, k))
    span = {"start_s": round(float(ts[0] - st.t0), 3), "end_s": round(float(ts[-1] - st.t0), 3)}
    st.partial = None
    item = monitor.add_result(kind="stream", device=device, clip=st.clip, **span, **res)
    app.logger.info("stream %s %.2f-%.2fs -> %s %.2f", device, span["start_s"], span["end_s"],
                    res["word"], res["prob"])
    return {"id": item["id"], **span, **res}


@app.post("/stream")
def stream():
    lm, ts, fps, body = read_request()
    k, device = _top_k(body), _device(body)
    st = _stream_state(device, fresh=str(_param("reset", body) or "0").lower() in ("1", "true"))
    if ts is not None and len(ts) and ts[0] <= st.last_ts:  # device clock went back -> new stream
        st = _stream_state(device, fresh=True)
    finished = []
    with st.lock:
        if ts is None:
            ts = st.next_t + np.arange(len(lm), dtype=np.float64) / fps
        if st.t0 is None and len(ts):
            st.t0 = float(ts[0])
        monitor.add_frames(st.clip, lm, ts)
        for i in range(len(lm)):
            done = st.seg.push(lm[i], float(ts[i]))
            if done is not None:
                finished.append(_finish(st, device, done, k))
        if len(ts):
            st.last_ts = float(ts[-1])
            st.next_t = st.last_ts + 1.0 / fps

        cur = st.seg.current()
        if cur is None:
            st.partial = None
        elif len(cur[0]) >= PARTIAL_MIN_FRAMES and st.last_ts - st.last_partial >= PARTIAL_EVERY:
            st.last_partial = st.last_ts
            r = recognize(cur[0], cur[1], 3)
            st.partial = {**result_json(r), "start_s": round(float(cur[1][0] - st.t0), 3),
                          "time": time.time()} if r.top else None
        partial = st.partial
    return jsonify(results=finished, active=st.seg.active, partial=partial,
                   frames_in=len(lm), stream_time=round(st.last_ts - (st.t0 or 0), 3))


@app.post("/stream/end")
def stream_end():
    body = request.get_json(silent=True) or {}
    device = _device(body)
    with streams_lock:
        st = streams.pop(device, None)
    if st is None:
        return jsonify(results=[])
    with st.lock:
        done = st.seg.flush()
        finished = [_finish(st, device, done, _top_k(body))] if done is not None else []
    return jsonify(results=finished)


# --------------------------------------------------------------------------------------
# Routes: monitor feed (Mac GUI)
# --------------------------------------------------------------------------------------

@app.get("/monitor/frames")
def monitor_frames():
    after = request.args.get("after", type=int, default=-1)
    if after < 0:  # first poll: start from now
        after = monitor.last_seq
    return Response(monitor.frames_npz(after), mimetype="application/octet-stream")


@app.get("/monitor/results")
def monitor_results():
    after = request.args.get("after", type=int, default=-1)
    now = time.time()
    with streams_lock:
        live = {d: {**s.partial, "age_s": round(now - s.partial["time"], 2)}
                for d, s in streams.items() if s.partial and s.seg.active}
    return jsonify(results=monitor.results_after(after), partial=live,
                   last_seq=monitor.last_seq, server_time=now)


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.INFO)
    app.logger.setLevel(logging.INFO)
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), threaded=True)
