"""MediaPipe Holistic (Tasks API) -> one (543, 3) keypoint array per frame.

Layout expected by the server: face 0-467, left hand 468-488, pose 489-521,
right hand 522-542; NaN where a part is not detected. Same code path as the Mac demo
(verified to give identical keypoints).
"""

from __future__ import annotations

import urllib.request
from pathlib import Path

import numpy as np

MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/holistic_landmarker/"
             "holistic_landmarker/float16/latest/holistic_landmarker.task")
MODEL_PATH = Path(__file__).resolve().parent / "models" / "holistic_landmarker.task"

N_LANDMARKS = 543
PARTS = (("face_landmarks", 0, 468),        # Tasks API face has 478 points (iris): keep 468
         ("left_hand_landmarks", 468, 21),
         ("pose_landmarks", 489, 33),
         ("right_hand_landmarks", 522, 21))


def ensure_model(path: Path = MODEL_PATH) -> Path:
    if path.exists() and path.stat().st_size > 0:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"downloading {MODEL_URL} ...")
    tmp = path.with_suffix(".part")
    urllib.request.urlretrieve(MODEL_URL, tmp)
    tmp.replace(path)
    return path


class Holistic:
    """HolisticLandmarker in VIDEO mode (timestamps must increase)."""

    def __init__(self, model_path: Path | None = None):
        import mediapipe as mp
        from mediapipe.tasks.python import vision
        from mediapipe.tasks.python.core.base_options import BaseOptions

        self._mp = mp
        options = vision.HolisticLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(model_path or ensure_model())),
            running_mode=vision.RunningMode.VIDEO,
        )
        self._landmarker = vision.HolisticLandmarker.create_from_options(options)
        self._last_ms = -1

    def process(self, rgb: np.ndarray, t_ms: int) -> np.ndarray:
        """rgb: HxWx3 uint8 RGB camera frame, NOT mirrored. Returns (543, 3) float32."""
        t_ms = max(int(t_ms), self._last_ms + 1)
        self._last_ms = t_ms
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))
        result = self._landmarker.detect_for_video(image, t_ms)
        frame = np.full((N_LANDMARKS, 3), np.nan, dtype=np.float32)
        for attr, start, n in PARTS:
            lms = getattr(result, attr)
            if lms and len(lms) >= n:
                frame[start:start + n] = [[p.x, p.y, p.z] for p in lms[:n]]
        return frame

    def close(self):
        self._landmarker.close()
