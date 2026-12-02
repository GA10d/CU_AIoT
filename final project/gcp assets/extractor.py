"""Server-side keypoint extraction, for clients too slow to run MediaPipe themselves
(a Raspberry Pi 4 manages only ~3-4 fps with Holistic). The client uploads small JPEG
camera frames; the server runs MediaPipe Holistic on them and feeds the keypoints into
the same segmentation / recognition as /stream.

Upload format (POST /stream_frames, body = .npz):
    jpeg        (N,) uint8   all JPEG files concatenated
    sizes       (N,) int64   byte length of each JPEG
    timestamps  (N,) float64 capture time of each frame in seconds (any increasing clock)

Frames must NOT be mirrored. ~640 px wide keeps small hands detailed (320 px loses accuracy
when the signer is small in the frame); larger only costs bandwidth.
"""

from __future__ import annotations

import io
import threading
from pathlib import Path

import numpy as np

MODEL_PATH = Path(__file__).resolve().parent / "models" / "holistic_landmarker.task"
MAX_FRAMES_PER_REQUEST = 120
PARTS = (("face_landmarks", 0, 468),        # face has 478 points (iris): keep 468
         ("left_hand_landmarks", 468, 21),
         ("pose_landmarks", 489, 33),
         ("right_hand_landmarks", 522, 21))

_import_lock = threading.Lock()
_mp = None


def _mediapipe():
    """Import lazily: only servers that receive frames need mediapipe / OpenCV."""
    global _mp
    with _import_lock:
        if _mp is None:
            import cv2
            import mediapipe as mp
            from mediapipe.tasks.python import vision
            from mediapipe.tasks.python.core.base_options import BaseOptions
            _mp = (cv2, mp, vision, BaseOptions)
    return _mp


_available: bool | None = None


def available() -> bool:
    """True if a Holistic graph can actually be built here (package, native libraries such
    as libEGL, and the model file). Checked once, by building and closing one graph."""
    global _available
    with _import_lock:
        if _available is not None:
            return _available
    ok = MODEL_PATH.exists()
    if ok:
        try:
            FrameExtractor().close()
        except Exception:  # noqa: BLE001 - missing package or system library
            ok = False
    with _import_lock:
        _available = ok
    return ok


def decode_upload(raw: bytes) -> tuple[list[bytes], np.ndarray]:
    """.npz upload -> ([jpeg bytes], timestamps). Raises ValueError with a readable message."""
    try:
        d = np.load(io.BytesIO(raw), allow_pickle=False)
        data, sizes, ts = d["jpeg"], d["sizes"], d["timestamps"]
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"body must be an .npz with jpeg, sizes, timestamps ({e})") from None
    sizes = np.asarray(sizes, dtype=np.int64).reshape(-1)
    ts = np.asarray(ts, dtype=np.float64).reshape(-1)
    if data.dtype != np.uint8 or data.ndim != 1:
        raise ValueError("jpeg must be a 1-D uint8 array")
    if len(sizes) != len(ts) or len(sizes) == 0:
        raise ValueError(f"{len(sizes)} sizes but {len(ts)} timestamps")
    if len(sizes) > MAX_FRAMES_PER_REQUEST:
        raise ValueError(f"at most {MAX_FRAMES_PER_REQUEST} frames per request")
    if np.any(sizes <= 0) or sizes.sum() != len(data):
        raise ValueError("sizes do not add up to the jpeg data length")
    if not np.all(np.isfinite(ts)):
        raise ValueError("timestamps must be finite numbers (seconds)")
    ends = np.cumsum(sizes)
    buf = data.tobytes()
    jpegs = [buf[e - s:e] for s, e in zip(sizes, ends)]
    if any(j[:2] != b"\xff\xd8" for j in jpegs):   # every JPEG starts with the SOI marker
        raise ValueError("could not decode a JPEG frame (missing JPEG header)")
    return jpegs, ts


class FrameExtractor:
    """One per live stream: Holistic in VIDEO mode tracks between consecutive frames."""

    def __init__(self):
        cv2, mp, vision, BaseOptions = _mediapipe()
        self._cv2, self._mp = cv2, mp
        options = vision.HolisticLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(MODEL_PATH)),
            running_mode=vision.RunningMode.VIDEO)
        self._landmarker = vision.HolisticLandmarker.create_from_options(options)
        self._last_ms = -1

    def process(self, jpeg: bytes, t: float) -> np.ndarray:
        """JPEG bytes + timestamp (s) -> (543, 3) float32 keypoints, NaN where missing."""
        bgr = self._cv2.imdecode(np.frombuffer(jpeg, np.uint8), self._cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError("could not decode a JPEG frame")
        rgb = self._cv2.cvtColor(bgr, self._cv2.COLOR_BGR2RGB)
        ms = max(int(round(t * 1000)), self._last_ms + 1)
        self._last_ms = ms
        result = self._landmarker.detect_for_video(
            self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb), ms)
        frame = np.full((543, 3), np.nan, dtype=np.float32)
        for attr, start, n in PARTS:
            lms = getattr(result, attr)
            if lms and len(lms) >= n:
                frame[start:start + n] = [[p.x, p.y, p.z] for p in lms[:n]]
        return frame

    def close(self):
        try:
            self._landmarker.close()
        except Exception:  # noqa: BLE001
            pass
