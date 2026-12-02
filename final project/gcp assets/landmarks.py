"""MediaPipe Holistic landmark layout shared by the server modules.

One frame = 543 landmarks x (x, y, z), in this order (same as the Kaggle ISLR data):

    face        0-467   (468 points; drop the 10 iris points if your face mesh has 478)
    left hand   468-488 (21)
    pose        489-521 (33)
    right hand  522-542 (21)

Parts that were not detected in a frame are NaN.
"""

from __future__ import annotations

import numpy as np

N_LANDMARKS = 543
FACE = slice(0, 468)
LEFT_HAND = slice(468, 489)
POSE = slice(489, 522)
RIGHT_HAND = slice(522, 543)


def as_landmarks(arr) -> np.ndarray:
    """Validate and convert to float32 (T, 543, 3). Also accepts flattened (T, 1629).
    Raises ValueError with a readable message on a wrong shape."""
    arr = np.asarray(arr, dtype=np.float32)
    if arr.ndim == 2 and arr.shape[1] == N_LANDMARKS * 3:
        arr = arr.reshape(len(arr), N_LANDMARKS, 3)
    if arr.ndim != 3 or arr.shape[1:] != (N_LANDMARKS, 3):
        raise ValueError(f"landmarks must have shape (T, 543, 3), got {arr.shape}")
    return arr


def has_hand(arr: np.ndarray) -> np.ndarray:
    """(T, 543, 3) -> (T,) bool: at least one hand detected in the frame."""
    return (np.isfinite(arr[:, LEFT_HAND]).any(axis=(1, 2))
            | np.isfinite(arr[:, RIGHT_HAND]).any(axis=(1, 2)))


def trim_to_hands(arr: np.ndarray, pad: int = 5) -> tuple[np.ndarray, int]:
    """Drop leading/trailing frames without any hand, keeping `pad` frames of context.
    Returns (trimmed, index of the first kept frame)."""
    idx = np.flatnonzero(has_hand(arr)) if len(arr) else np.array([], dtype=int)
    if len(idx) == 0:
        return arr[:0], 0
    start = max(0, int(idx[0]) - pad)
    return arr[start: int(idx[-1]) + pad + 1], start
