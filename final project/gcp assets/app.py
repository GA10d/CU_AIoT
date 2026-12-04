"""ASL word recognition HTTP server (Flask). Input: MediaPipe Holistic keypoints, or camera
frames (JPEG) that the server turns into keypoints itself.

Endpoints (full spec in API.md):
    GET  /health                 -> {"status": "ok", ...}
    GET  /vocab                  -> the 250 words
    POST /predict                one sign (T, 543, 3)               -> word + top-5
    POST /segment                a clip with several signs, split where the hands are
                                 lowered                            -> one word per sign
    POST /stream?device=pi1      live: small chunks of frames as they are captured; the
                                 server splits and recognises on the fly
    POST /stream_frames?device=pi1  same as /stream, but the client sends small JPEG camera
                                 frames and the server runs MediaPipe Holistic (extractor.py)
    POST /stream/end?device=pi1  end of a live stream (recognise the sign in progress)
    GET  /monitor/frames?after=N every frame received since N (.npz)  } used by the Mac
    GET  /monitor/results?after=N every result since N (JSON)         } monitor GUI
    GET  /home/poll?after=N      the ESP32 fetches its commands (lamp, OLED screens)   } smart
    POST /home/words             a sentence typed as words, e.g. {"text": "lamp please"} } home,
    POST /home/command           a direct command: {"lamp": "on"} / {"text": ...}      } see
    POST /home/reset             drop the sentence in progress (signed wrong: start over) }
    GET  /home/state             ESP32 status, sentence in progress, recent sentences } home.py

Run:
    python app.py                                        # dev server on 0.0.0.0:5000
    gunicorn -w 1 --threads 8 -b 0.0.0.0:5000 app:app    # production (setup_vm.sh)
Keep ONE worker process: the live streams and the monitor feed are held in memory.
"""

from __future__ import annotations

import io
import os
import threading
import time
from collections import deque

import numpy as np
from flask import Flask, Response, jsonify, request

import extractor
from landmarks import LEFT_HAND, RIGHT_HAND, as_landmarks, trim_to_hands
from home import Home
from monitor import Monitor
from monitor import SEG_STATES
from segmentation import TARGET_FPS, OnlineSegmenter, height_to_y, resample, segment_signs
from word_model import SignWordModel, WordResult, pretty

LOW_CONF = 0.5          # below this the sign is probably not in the vocabulary
LOW_FPS_WARNING = 20.0  # the model was trained on ~30 fps video
MAX_TOP_K = 20
STREAM_IDLE_RESET = 5.0  # s without data from a device -> its next chunk starts a new stream
STREAM_FORGET = 60.0     # s without data -> drop the stream (frees its MediaPipe instance)
MAX_QUEUED_FRAMES = 60   # /stream_frames: frames waiting for MediaPipe (~4 s at 15 fps)
WORKER_IDLE_EXIT = 10.0  # s; an idle frame worker thread exits
PARTIAL_EVERY = 0.3      # s between live "sign in progress" guesses on /stream
PARTIAL_MIN_FRAMES = 8

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024
app.json.sort_keys = False

model = SignWordModel()
model_lock = threading.Lock()   # a TFLite interpreter must not run on two threads at once
monitor = Monitor()
HOME_TOKEN = os.environ.get("HOME_TOKEN", "")   # if set, /home/* needs ?token=...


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
                   streams=len(streams), frame_upload=extractor.available())


@app.get("/vocab")
def vocab():
    return jsonify(words=[{"word": w, "label": pretty(w)} for w in model.words])


@app.post("/predict")
def predict():
    t0 = time.perf_counter()
    lm, ts, fps, body = read_request()
    ts = _timestamps(lm, ts, fps)
    device = _device(body)
    show = str(_param("monitor", body) or "1").lower() not in ("0", "false")
    if show:   # monitor=0: keep a check request out of the monitor GUI
        clip = monitor.new_clip()
        monitor.add_frames(clip, lm, ts)

    r = recognize(lm, ts, _top_k(body))
    res = result_json(r)
    if show:
        monitor.add_result(kind="predict", device=device, clip=clip,
                           start_s=0.0, end_s=round(float(ts[-1] - ts[0]), 3), **res)
        home.on_sign(device, res)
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
        home.on_sign(device, res)
    home.flush(device)          # an uploaded clip is a whole sentence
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
    """One live stream per device: an online segmenter fed chunk by chunk.

    /stream_frames streams also get a frame queue and a background worker thread that runs
    MediaPipe on the queued JPEGs, so an upload returns at once instead of waiting for its
    frames to be processed (otherwise frames pile up on the device and latency snowballs).
    """

    def __init__(self):
        self.seg = OnlineSegmenter()
        self.lock = threading.Lock()       # segmenter / extractor state
        self.clip = monitor.new_clip()
        self.t0: float | None = None       # first timestamp (results are reported from 0)
        self.last_ts = -np.inf             # last frame fed to the segmenter
        self.last_in = -np.inf             # last frame received (may still be queued)
        self.next_t = 0.0                  # clock for chunks sent without timestamps
        self.last_seen = time.time()
        self.last_partial = -np.inf
        self.partial: dict | None = None
        self.last_pts: np.ndarray | None = None   # last frame fed to the segmenter
        self.new_reason: str | None = None        # why this stream started, until reported
        # /stream_frames only
        self.extractor: extractor.FrameExtractor | None = None
        self.qcv = threading.Condition()   # guards everything below
        self.frame_q: deque = deque()
        self.pending: list[dict] = []      # finished signs not yet returned to the client
        self.worker: threading.Thread | None = None
        self.busy = False
        self.closed = False
        self.k = 5
        self.extract_ms = 0.0
        self.hands = {"left": False, "right": False}
        self.face = False
        self.dropped = 0

    def enqueue(self, device: str, jpegs: list[bytes], ts: np.ndarray, k: int):
        with self.qcv:
            self.k = k
            for item in zip(jpegs, ts):
                self.frame_q.append(item)
            while len(self.frame_q) > MAX_QUEUED_FRAMES:   # server overloaded: drop oldest
                self.frame_q.popleft()
                self.dropped += 1
            if self.worker is None:
                self.worker = threading.Thread(target=self._work, args=(device,), daemon=True)
                self.worker.start()
            self.qcv.notify_all()

    def take_pending(self) -> list[dict]:
        with self.qcv:
            out, self.pending = self.pending, []
            return out

    def drain(self, timeout: float = 10.0):
        """Wait until every queued frame has been processed."""
        deadline = time.time() + timeout
        with self.qcv:
            while (self.frame_q or self.busy) and time.time() < deadline:
                self.qcv.wait(timeout=0.1)

    def _work(self, device: str):
        while True:
            with self.qcv:
                while not self.frame_q and not self.closed:
                    if not self.qcv.wait(timeout=WORKER_IDLE_EXIT) and not self.frame_q:
                        self.worker = None          # idle: exit; enqueue() starts a new one
                        return
                if self.closed:
                    self.worker = None
                    return
                batch = list(self.frame_q)
                self.frame_q.clear()
                self.busy = True
            try:
                with self.lock:
                    if self.extractor is None:
                        self.extractor = extractor.FrameExtractor()
                    for jpeg, t in batch:
                        t0 = time.perf_counter()
                        try:
                            pts = self.extractor.process(jpeg, float(t))
                        except ValueError:
                            continue                # undecodable frame: skip it
                        ms = (time.perf_counter() - t0) * 1000
                        self.extract_ms = ms if not self.extract_ms else 0.9 * self.extract_ms + 0.1 * ms
                        self.hands = {"left": bool(np.isfinite(pts[LEFT_HAND, 0]).any()),
                                      "right": bool(np.isfinite(pts[RIGHT_HAND, 0]).any())}
                        self.face = bool(np.isfinite(pts[0, 0]))
                        finished, _ = _push(self, device, pts[None], np.array([float(t)]), self.k)
                        if finished:
                            with self.qcv:
                                self.pending += finished
            except Exception:  # noqa: BLE001 - keep the stream alive, log the cause
                app.logger.exception("frame worker for %s failed", device)
            finally:
                with self.qcv:
                    self.busy = False
                    self.qcv.notify_all()

    def close(self):
        with self.qcv:
            self.closed = True
            self.qcv.notify_all()
            worker = self.worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=10)
        with self.lock:
            if self.extractor is not None:
                self.extractor.close()
                self.extractor = None


streams: dict[str, StreamState] = {}
streams_lock = threading.Lock()


def _signing(device: str) -> bool:
    st = streams.get(device)
    return st is not None and st.seg.active


home = Home(is_active=_signing)   # signs -> sentences -> lamp / OLED commands for the ESP32


def _stream_state(device: str, fresh: str | None = None) -> StreamState:
    """The device's live stream; a new one if `fresh` (the reason) or the old one went idle."""
    stale = []
    with streams_lock:
        now = time.time()
        st = streams.get(device)
        reason = fresh or ("first" if st is None else
                           "idle" if now - st.last_seen > STREAM_IDLE_RESET else None)
        if reason:
            if st is not None:
                stale.append(st)
            st = streams[device] = StreamState()
            st.new_reason = reason
            monitor.add_result(kind="event", event="stream_start", reason=reason,
                               device=device, clip=st.clip)
        st.last_seen = now
        for d in [d for d, s in streams.items() if now - s.last_seen > STREAM_FORGET]:
            stale.append(streams.pop(d))
    for old in stale:
        threading.Thread(target=old.close, daemon=True).start()   # don't block this request
    return st


def _finish(st: StreamState, device: str, done, k: int) -> dict:
    arr, ts = done
    res = result_json(recognize(arr, ts, k))
    span = {"start_s": round(float(ts[0] - st.t0), 3), "end_s": round(float(ts[-1] - st.t0), 3)}
    st.partial = None
    item = monitor.add_result(kind="stream", device=device, clip=st.clip, **span, **res)
    home.on_sign(device, res)
    app.logger.info("stream %s %.2f-%.2fs -> %s %.2f", device, span["start_s"], span["end_s"],
                    res["word"], res["prob"])
    return {"id": item["id"], **span, **res}


def _push(st: StreamState, device: str, lm: np.ndarray, ts: np.ndarray, k: int) -> tuple[list, dict | None]:
    """Feed frames into a stream's online segmenter (caller holds st.lock).
    Returns (signs that just finished, current partial guess)."""
    finished = []
    if st.t0 is None and len(ts):
        st.t0 = float(ts[0])
    seg_info = []
    for i in range(len(lm)):
        ends = st.seg.ends
        done = st.seg.push(lm[i], float(ts[i]))
        seg_info.append((SEG_STATES[st.seg.state], st.seg.height, st.seg.enter, st.seg.exit))
        if done is not None:
            finished.append(_finish(st, device, done, k))
        elif st.seg.ends > ends:   # hands went down but it was not a sign: tell the monitor
            monitor.add_result(kind="event", event="sign_dropped", why=st.seg.last_end["why"],
                               device=device, clip=st.clip,
                               end_s=round(st.seg.last_end["t"] - st.t0, 3))
    monitor.add_frames(st.clip, lm, ts, seg_info)
    if len(ts):
        st.last_ts = float(ts[-1])
        st.last_pts = lm[-1]

    cur = st.seg.current()
    if cur is None:
        st.partial = None
    elif len(cur[0]) >= PARTIAL_MIN_FRAMES and st.last_ts - st.last_partial >= PARTIAL_EVERY:
        st.last_partial = st.last_ts
        r = recognize(cur[0], cur[1], 3)
        st.partial = {**result_json(r), "start_s": round(float(cur[1][0] - st.t0), 3),
                      "time": time.time()} if r.top else None
    return finished, st.partial


def _open_stream(device: str, body: dict, first_ts: float | None) -> StreamState:
    reset = str(_param("reset", body) or "0").lower() in ("1", "true")
    st = _stream_state(device, fresh="reset" if reset else None)
    if first_ts is not None and first_ts <= st.last_in:   # device clock went back -> new stream
        st = _stream_state(device, fresh="clock")
    return st


def _seg_json(st: StreamState) -> dict:
    """Segmenter state for the device's display: state (rest / signing / ending), wrist
    height and thresholds (0 = hips, 1 = shoulders), the image y (0-1, unmirrored) of the
    start and put-down lines in the last processed frame, and why the last sign ended."""
    info = st.seg.info()
    if st.last_pts is not None:
        for key in ("enter", "exit"):
            y = height_to_y(st.last_pts, info[key])
            info[key + "_y"] = None if y is None else round(y, 4)
    if info["last_end"] and st.t0 is not None:
        info["last_end"] = {**info["last_end"], "t": round(info["last_end"]["t"] - st.t0, 3)}
    return info


def _stream_reply(st: StreamState, device: str, **fields):
    new, st.new_reason = st.new_reason, None
    return jsonify(results=fields.pop("results"), active=st.seg.active, partial=st.partial,
                   seg=_seg_json(st), new_stream=new, clip=st.clip,
                   sentence=home.stream_info(device), **fields)


@app.post("/stream")
def stream():
    lm, ts, fps, body = read_request()
    k, device = _top_k(body), _device(body)
    st = _open_stream(device, body, float(ts[0]) if ts is not None and len(ts) else None)
    with st.lock:
        if ts is None:
            ts = st.next_t + np.arange(len(lm), dtype=np.float64) / fps
        finished, _ = _push(st, device, lm, ts, k)
        if len(ts):
            st.next_t = st.last_ts + 1.0 / fps
            st.last_in = st.last_ts
        return _stream_reply(st, device, results=finished, frames_in=len(lm),
                             stream_time=round(st.last_ts - (st.t0 or 0), 3))


@app.post("/stream_frames")
def stream_frames():
    """Live stream of JPEG camera frames; keypoints are extracted here (see extractor.py).
    Returns at once; signs finished since the previous upload come back in `results`."""
    if not extractor.available():
        return jsonify(error="frame upload is not set up on this server "
                             "(needs mediapipe and models/holistic_landmarker.task)"), 503
    try:
        jpegs, ts = extractor.decode_upload(request.get_data())
    except ValueError as e:
        raise BadRequest(str(e)) from None
    keep = ts > np.maximum.accumulate(np.r_[-np.inf, ts[:-1]])     # drop non-advancing frames
    jpegs, ts = [j for j, ok in zip(jpegs, keep) if ok], ts[keep]
    body: dict = {}
    k, device = _top_k(body), _device(body)
    st = _open_stream(device, body, float(ts[0]))
    st.last_in = float(ts[-1])
    st.enqueue(device, jpegs, ts, k)
    if str(_param("wait", body) or "0") in ("1", "true"):   # tests: process before replying
        st.drain()
    with st.qcv:
        queued, dropped = len(st.frame_q), st.dropped
    return _stream_reply(st, device, results=st.take_pending(),
                   frames_in=len(jpegs), queued=queued, dropped=dropped,
                   stream_time=round(max(st.last_ts - (st.t0 or st.last_ts), 0.0), 3),
                   extract_ms=round(st.extract_ms, 1), hands=st.hands, face=st.face)


@app.post("/stream/end")
def stream_end():
    body = request.get_json(silent=True) or {}
    device = _device(body)
    with streams_lock:
        st = streams.pop(device, None)
    if st is None:
        return jsonify(results=[])
    st.drain(timeout=60)
    with st.lock:
        done = st.seg.flush()
        finished = [_finish(st, device, done, _top_k(body))] if done is not None else []
    finished = st.take_pending() + finished
    st.close()
    home.flush(device)
    return jsonify(results=finished, sentence=home.stream_info(device))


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


# --------------------------------------------------------------------------------------
# Routes: smart home (ESP32 lamp + OLED), see home.py
# --------------------------------------------------------------------------------------

def _home_auth(body: dict):
    if HOME_TOKEN and str(_param("token", body) or "") != HOME_TOKEN:
        raise BadRequest("wrong or missing token")


def _client_ip() -> str | None:
    fwd = request.headers.get("X-Forwarded-For", "")
    return fwd.split(",")[0].strip() or request.remote_addr


@app.get("/home/poll")
def home_poll():
    """The ESP32 asks for new commands. ?esp=esp32&after=<last id>&lamp=<level 0-4>"""
    _home_auth({})
    after = request.args.get("after", type=int, default=-1)
    state = {"lamp": request.args.get("lamp", type=int)}
    return jsonify(home.poll(request.args.get("esp", "esp32"), _client_ip(), after, state))


@app.post("/home/words")
def home_words():
    """A sentence as words, without signing: {"text": "lamp please"} or {"words": [...]}.
    Runs exactly like signed words (sentence matching, lamp, OLED)."""
    body = request.get_json(silent=True) or dict(request.form) or {}
    _home_auth(body)
    words = body.get("words") or str(body.get("text") or _param("text", body) or "").replace(",", " ").split()
    words = [str(w).lower().replace("-", "").replace("_", "") for w in words]
    unknown = [w for w in words if w not in model.words]
    if not words or unknown:
        raise BadRequest(f"unknown words: {unknown}" if unknown else "no words given")
    return jsonify(decisions=home.typed(words, device=str(body.get("device", "typed")),
                                        ip=body.get("ip")))


@app.post("/home/command")
def home_command():
    """Direct commands for testing the ESP32: {"lamp": "on|off|up|down"}, {"text": "..."},
    {"intent": "time" | "place" | "weather:rain_now" | ...}."""
    body = request.get_json(silent=True) or {}
    _home_auth(body)
    if body.get("lamp") in ("on", "off", "up", "down"):
        return jsonify(id=home.lamp(body["lamp"]))
    if body.get("text"):
        from home_info import ascii_only
        return jsonify(id=home.push({"type": "screen", "pages": [
            {"title": str(body.get("title", "MESSAGE"))[:16], "text": ascii_only(body["text"]),
             "hold": float(body.get("hold", 10))}]}))
    if body.get("intent"):
        try:
            screen = home.answer(body["intent"], body.get("ip") or home._esp_ip())
        except Exception as e:  # noqa: BLE001
            return jsonify(error=str(e)), 502
        return jsonify(id=home.push({"type": "screen", "pages": [{"hold": 15, **screen}]}), screen=screen)
    raise BadRequest('expected {"lamp": ...}, {"text": ...} or {"intent": ...}')


@app.post("/home/reset")
def home_reset():
    """Signed wrong: drop the signs of the sentence in progress, so the next sign starts a
    new sentence. {"device": "pi1"} for one device; {} for all."""
    body = request.get_json(silent=True) or {}
    _home_auth(body)
    return jsonify(dropped=home.reset(body.get("device") or None))


@app.get("/home/state")
def home_state():
    return jsonify(home.state())


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.INFO)
    app.logger.setLevel(logging.INFO)
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), threaded=True)
