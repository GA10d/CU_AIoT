"""In-memory feed of everything the server receives, for the Mac monitor GUI.

Every keypoint frame that arrives (via /predict, /segment or /stream) and every
recognition result is appended here with an increasing sequence number; the GUI polls
GET /monitor/frames?after=<seq> and GET /monitor/results?after=<id>.

State lives in this process only, so run gunicorn with ONE worker (threads are fine):
    gunicorn -w 1 --threads 8 ...
"""

from __future__ import annotations

import io
import threading
import time
from collections import deque

import numpy as np

MAX_FRAMES = 3000       # ~100 s at 30 fps, ~10 MB as float16
MAX_RESULTS = 500
MAX_FRAMES_PER_POLL = 900
SEG_STATES = {"rest": 0, "signing": 1, "ending": 2}
NO_SEG = (-1, np.nan, np.nan, np.nan)      # frames not from a live stream (/predict, /segment)


class Monitor:
    def __init__(self):
        self._lock = threading.Lock()
        self._frames: deque = deque(maxlen=MAX_FRAMES)   # (seq, clip, t, landmarks f16, seg)
        self._results: deque = deque(maxlen=MAX_RESULTS)
        self._seq = 0
        self._rid = 0
        self._clip = 0

    def new_clip(self) -> int:
        """A clip is a run of frames with a continuous clock (one upload, or one stream)."""
        with self._lock:
            self._clip += 1
            return self._clip

    def add_frames(self, clip: int, lm: np.ndarray, ts: np.ndarray, seg: list | None = None):
        """seg: per frame (state, height, enter, exit) from a live stream's segmenter, with
        state 0 = hands down, 1 = signing, 2 = hands just lowered (about to end)."""
        lm16 = np.asarray(lm, dtype=np.float16)
        with self._lock:
            for i in range(len(lm16)):
                self._seq += 1
                self._frames.append((self._seq, clip, float(ts[i]), lm16[i],
                                     seg[i] if seg is not None else NO_SEG))

    def add_result(self, **fields) -> dict:
        with self._lock:
            self._rid += 1
            item = {"id": self._rid, "server_time": time.time(), **fields}
            self._results.append(item)
            return item

    @property
    def last_seq(self) -> int:
        return self._seq

    def frames_npz(self, after: int) -> bytes:
        """Frames with seq > after (oldest first, at most MAX_FRAMES_PER_POLL) as .npz:
        seq (N,), clip (N,), ts (N,), landmarks (N, 543, 3) float16, last_seq (), and the
        live segmenter per frame: seg_state (N,) int8 (-1 = none, see add_frames),
        seg_height / seg_enter / seg_exit (N,) float32 (wrist height and thresholds)."""
        with self._lock:
            items = [f for f in self._frames if f[0] > after][:MAX_FRAMES_PER_POLL]
            last = self._seq
        buf = io.BytesIO()
        np.savez(buf,
                 seq=np.array([f[0] for f in items], dtype=np.int64),
                 clip=np.array([f[1] for f in items], dtype=np.int64),
                 ts=np.array([f[2] for f in items], dtype=np.float64),
                 landmarks=(np.stack([f[3] for f in items]) if items
                            else np.zeros((0, 543, 3), np.float16)),
                 last_seq=np.array(last, dtype=np.int64),
                 seg_state=np.array([f[4][0] for f in items], dtype=np.int8),
                 **{f"seg_{name}": np.array([f[4][j] for f in items], dtype=np.float32)
                    for j, name in ((1, "height"), (2, "enter"), (3, "exit"))})
        return buf.getvalue()

    def results_after(self, after: int, last_n: int = 20) -> list[dict]:
        """Results with id > after; after < 0 returns the last `last_n` (initial history)."""
        with self._lock:
            items = list(self._results)
        if after < 0:
            return items[-last_n:]
        return [r for r in items if r["id"] > after]
