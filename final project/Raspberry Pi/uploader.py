"""Background uploader to the cloud server, in one of two forms:

- kind="keypoints": (543, 3) MediaPipe keypoints extracted on this device -> POST /stream
- kind="jpeg":      JPEG camera frames; the server runs MediaPipe     -> POST /stream_frames

The capture loop calls put() for every frame and never waits for the network. A
separate thread sends whatever has accumulated (at least `chunk` frames, or after
`max_wait` seconds) as one .npz (keypoints or JPEGs, plus timestamps). If the network is
slower than the camera, uploads simply get bigger; if the server is unreachable, only
the newest `max_backlog` frames are kept and the next successful upload starts a new
stream on the server.
"""

from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from typing import Callable

import numpy as np


class StreamUploader(threading.Thread):
    def __init__(self, server: str, device: str, kind: str = "keypoints", chunk: int = 5,
                 max_wait: float = 0.2, max_backlog: int = 90, timeout: float = 5.0,
                 on_result: Callable[[dict], None] | None = None,
                 on_sentence: Callable[[dict], None] | None = None):
        super().__init__(daemon=True)
        if kind not in ("keypoints", "jpeg"):
            raise ValueError(f"unknown kind {kind!r}")
        self.kind = kind
        self.endpoint = "/stream" if kind == "keypoints" else "/stream_frames"
        self.base = server.rstrip("/")
        self.device = device
        self.chunk, self.max_wait, self.timeout = chunk, max_wait, timeout
        self.on_result = on_result
        self.on_sentence = on_sentence      # called with each sentence the server finishes
        self._buf: deque = deque(maxlen=max_backlog)
        self._cv = threading.Condition()
        self._stopping = False
        self._reset = True          # first upload (and the one after an outage) starts a new stream
        # status for the UI (read-only from other threads)
        self.connected = False
        self.error = ""
        self.rtt_ms = 0.0
        self.partial: dict | None = None
        self.active = False
        self.sent = 0
        self.dropped = 0
        self.results: list[dict] = []
        self.last_response: dict = {}       # e.g. server-side extract_ms / hands for kind="jpeg"
        self.seg: dict = {}                 # server's segmenter: state, thresholds, line y, ...
        self.events: deque = deque(maxlen=20)   # ("new_stream", reason) / ("end", last_end)
        # the server's sentence for this device: {"pending": [words so far], "last": {...}}
        # (gcp assets/API.md section 6); sentences = the ones finished since we started
        self.sentence: dict = {}
        self.sentences: list[dict] = []
        self._last_seen = None               # "time" of the newest sentence already reported
        self._sentence_primed = False

    # --- called from the capture loop --------------------------------------------------
    def put(self, item, t: float):
        """item: (543, 3) keypoints for kind="keypoints", JPEG bytes for kind="jpeg"."""
        if self.kind == "keypoints":
            item = np.asarray(item).astype(np.float16)
        with self._cv:
            if len(self._buf) == self._buf.maxlen:
                self.dropped += 1
            self._buf.append((item, float(t)))
            if len(self._buf) >= self.chunk:
                self._cv.notify()

    def close(self, timeout: float = 10.0) -> list[dict]:
        """Send what is left, tell the server the stream ended, return its last results."""
        with self._cv:
            self._stopping = True
            self._cv.notify()
        self.join(timeout)
        try:
            res = self._post(f"/stream/end?device={urllib.parse.quote(self.device)}", b"")
            self._handle_results(res.get("results", []))
            self._handle_sentence(res.get("sentence"))
            return res.get("results", [])
        except (urllib.error.URLError, OSError, ValueError) as e:
            self.error = str(e)
            return []

    # --- upload thread -----------------------------------------------------------------
    def run(self):
        while True:
            with self._cv:
                deadline = time.monotonic() + self.max_wait
                while not self._stopping and len(self._buf) < self.chunk:
                    left = deadline - time.monotonic()
                    if left <= 0 and self._buf:
                        break
                    self._cv.wait(timeout=max(left, 0.05))
                batch = list(self._buf)
                self._buf.clear()
                stopping = self._stopping
            if batch:
                self._send(batch)
            if stopping:
                with self._cv:
                    if not self._buf:
                        return

    def _send(self, batch):
        buf = io.BytesIO()
        ts = np.array([t for _, t in batch], dtype=np.float64)
        if self.kind == "keypoints":
            np.savez(buf, landmarks=np.stack([p for p, _ in batch]), timestamps=ts)
        else:
            np.savez(buf, jpeg=np.frombuffer(b"".join(j for j, _ in batch), np.uint8),
                     sizes=np.array([len(j) for j, _ in batch], dtype=np.int64), timestamps=ts)
        query = {"device": self.device}
        if self._reset:
            query["reset"] = 1
        t0 = time.monotonic()
        try:
            res = self._post(self.endpoint + "?" + urllib.parse.urlencode(query), buf.getvalue())
        except (urllib.error.URLError, OSError, ValueError) as e:
            self.connected, self.error = False, f"{getattr(e, 'reason', e)}"
            self.dropped += len(batch)
            self._reset = True      # frames were lost: don't glue the next ones onto this sign
            time.sleep(0.5)
            return
        self.rtt_ms = (time.monotonic() - t0) * 1000
        if "error" in res and "results" not in res:
            self.connected, self.error = True, res["error"]
            return
        self.connected, self.error, self._reset = True, "", False
        self.last_response = res
        self.sent += len(batch)
        self.partial, self.active = res.get("partial"), bool(res.get("active"))
        if res.get("new_stream"):
            self.events.append(("new_stream", res["new_stream"]))
        seg = res.get("seg") or {}
        if seg.get("ends", 0) > self.seg.get("ends", 0) and seg.get("last_end"):
            self.events.append(("end", seg["last_end"]))   # hands went down (sign or not)
        self.seg = seg
        self._handle_results(res.get("results", []))
        self._handle_sentence(res.get("sentence"))

    def _handle_results(self, results: list[dict]):
        for r in results:
            self.results.append(r)
            if self.on_result:
                self.on_result(r)

    def _handle_sentence(self, info: dict | None):
        """The reply carries the device's latest finished sentence; report it once when it is new.
        A sentence finishes on the server after a pause, so it arrives with the next reply."""
        if not info:
            return
        self.sentence = info
        last = info.get("last") or {}
        stamp = last.get("time")
        if not self._sentence_primed:        # left over from before we started: not ours
            self._sentence_primed, self._last_seen = True, stamp
            return
        if stamp is None or stamp == self._last_seen:
            return
        self._last_seen = stamp
        self.sentences.append(last)
        if self.on_sentence:
            self.on_sentence(last)

    def _post(self, path: str, data: bytes) -> dict:
        req = urllib.request.Request(self.base + path, data=data, method="POST",
                                     headers={"Content-Type": "application/octet-stream"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:   # 4xx/5xx with a JSON body
            body = e.read()
            try:
                return json.loads(body)
            except ValueError:
                raise urllib.error.URLError(f"HTTP {e.code}") from None
