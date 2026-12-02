"""ASL fingerspelling pipeline: camera frame -> MediaPipe Holistic landmarks -> CTC model -> text.

Model: Skunk0/openglasses-fingerspelling-ctc (Apache-2.0), a CTC model trained on the
Google ASL Fingerspelling Kaggle corpus, converted to Core ML. The preprocessing below
mirrors the model's reference pipeline (OpenGlasses `HolisticWindower.swift`):

1. 543 landmarks per frame, order: face 0-467, left hand 468-488, pose 489-521,
   right hand 522-542; NaN where a part is not detected; all-NaN frames dropped.
2. Handedness vote over the window (fewer NaNs in the left-hand block -> left-handed)
   -> horizontal mirror (x -> 1 - x, plus left/right landmark swap).
3. Per-window standardisation: one mean/std per coordinate channel (x, y, z) over all
   finite values.
4. Flatten landmark-major (x0 y0 z0 x1 y1 z1 ...) to 1629 features, NaN -> 0,
   zero-pad to 768 frames with a validity mask.
5. Output (1, 384, 62) CTC logits (stride 2): class 0 = blank, 1..59 = charset,
   last two = auxiliary tokens (ignored). Greedy decode over the first ceil(T/2) rows.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
MODEL_DIR = ROOT / "models"
MLPACKAGE_PATH = MODEL_DIR / "Fingerspelling2P.mlpackage"
HOLISTIC_TASK_PATH = MODEL_DIR / "holistic_landmarker.task"

N_LANDMARKS = 543
FEATURES_PER_FRAME = N_LANDMARKS * 3
WINDOW = 768
FACE = slice(0, 468)
LEFT_HAND = slice(468, 489)
POSE = slice(489, 522)
RIGHT_HAND = slice(522, 543)

CHARSET = " !#$%&'()*+,-./0123456789:;=?@[_abcdefghijklmnopqrstuvwxyz~"
BLANK = 0

# Output landmark i takes the x-flipped value of input landmark MIRROR_SOURCE[i]
# (face halves, hands and pose sides swap). Copied from the model's reference pipeline.
MIRROR_SOURCE = np.array([
    0, 1, 2, 248, 4, 5, 6, 249, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 250, 251, 252,
    253, 254, 255, 256, 257, 258, 259, 260, 261, 262, 263, 264, 265, 266, 267, 268, 269, 270,
    271, 272, 273, 274, 275, 276, 277, 278, 279, 280, 281, 282, 283, 284, 285, 286, 287, 288,
    289, 290, 291, 292, 293, 294, 295, 296, 297, 298, 299, 300, 301, 302, 303, 304, 305, 306,
    307, 308, 309, 310, 311, 312, 313, 314, 315, 316, 317, 318, 319, 320, 321, 322, 323, 94,
    324, 325, 326, 327, 328, 329, 330, 331, 332, 333, 334, 335, 336, 337, 338, 339, 340, 341,
    342, 343, 344, 345, 346, 347, 348, 349, 350, 351, 352, 353, 354, 355, 356, 357, 358, 359,
    360, 361, 362, 363, 364, 365, 366, 367, 368, 369, 370, 371, 372, 373, 374, 375, 376, 377,
    378, 379, 151, 152, 380, 381, 382, 383, 384, 385, 386, 387, 388, 389, 390, 164, 391, 392,
    393, 168, 394, 395, 396, 397, 398, 399, 175, 400, 401, 402, 403, 404, 405, 406, 407, 408,
    409, 410, 411, 412, 413, 414, 415, 416, 417, 418, 195, 419, 197, 420, 199, 200, 421, 422,
    423, 424, 425, 426, 427, 428, 429, 430, 431, 432, 433, 434, 435, 436, 437, 438, 439, 440,
    441, 442, 443, 444, 445, 446, 447, 448, 449, 450, 451, 452, 453, 454, 455, 456, 457, 458,
    459, 460, 461, 462, 463, 464, 465, 466, 467, 3, 7, 20, 21, 22, 23, 24, 25, 26, 27, 28,
    29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50,
    51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 69, 70, 71, 72,
    73, 74, 75, 76, 77, 78, 79, 80, 81, 82, 83, 84, 85, 86, 87, 88, 89, 90, 91, 92, 93, 95,
    96, 97, 98, 99, 100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111, 112, 113,
    114, 115, 116, 117, 118, 119, 120, 121, 122, 123, 124, 125, 126, 127, 128, 129, 130, 131,
    132, 133, 134, 135, 136, 137, 138, 139, 140, 141, 142, 143, 144, 145, 146, 147, 148, 149,
    150, 153, 154, 155, 156, 157, 158, 159, 160, 161, 162, 163, 165, 166, 167, 169, 170, 171,
    172, 173, 174, 176, 177, 178, 179, 180, 181, 182, 183, 184, 185, 186, 187, 188, 189, 190,
    191, 192, 193, 194, 196, 198, 201, 202, 203, 204, 205, 206, 207, 208, 209, 210, 211, 212,
    213, 214, 215, 216, 217, 218, 219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230,
    231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242, 243, 244, 245, 246, 247, 522,
    523, 524, 525, 526, 527, 528, 529, 530, 531, 532, 533, 534, 535, 536, 537, 538, 539, 540,
    541, 542, 489, 493, 494, 495, 490, 491, 492, 497, 496, 499, 498, 501, 500, 503, 502, 505,
    504, 507, 506, 509, 508, 511, 510, 513, 512, 515, 514, 517, 516, 519, 518, 521, 520, 468,
    469, 470, 471, 472, 473, 474, 475, 476, 477, 478, 479, 480, 481, 482, 483, 484, 485, 486,
    487, 488,
])
assert MIRROR_SOURCE.shape == (N_LANDMARKS,)


# --------------------------------------------------------------------------------------
# Landmark extraction
# --------------------------------------------------------------------------------------

@dataclass
class LandmarkFrame:
    """One frame of holistic landmarks, shape (543, 3), NaN where a part is missing."""
    points: np.ndarray
    timestamp_ms: int

    @property
    def has_any(self) -> bool:
        return bool(np.isfinite(self.points).any())

    @property
    def has_hand(self) -> bool:
        return bool(np.isfinite(self.points[LEFT_HAND]).any()
                    or np.isfinite(self.points[RIGHT_HAND]).any())


def _to_array(landmarks, expected: int) -> np.ndarray | None:
    if not landmarks or len(landmarks) < expected:
        return None
    return np.array([[lm.x, lm.y, lm.z] for lm in landmarks[:expected]], dtype=np.float32)


class HolisticExtractor:
    """MediaPipe Tasks HolisticLandmarker in VIDEO mode (needs increasing timestamps)."""

    def __init__(self, task_path: Path = HOLISTIC_TASK_PATH):
        import mediapipe as mp
        from mediapipe.tasks.python.core.base_options import BaseOptions
        from mediapipe.tasks.python import vision

        self._mp = mp
        options = vision.HolisticLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(task_path)),
            running_mode=vision.RunningMode.VIDEO,
        )
        self._landmarker = vision.HolisticLandmarker.create_from_options(options)
        self._last_ts = -1

    def process(self, frame_rgb: np.ndarray, timestamp_ms: int) -> LandmarkFrame:
        """frame_rgb: HxWx3 uint8 RGB image (NOT mirrored)."""
        timestamp_ms = max(int(timestamp_ms), self._last_ts + 1)
        self._last_ts = timestamp_ms
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB,
                               data=np.ascontiguousarray(frame_rgb))
        result = self._landmarker.detect_for_video(image, timestamp_ms)

        points = np.full((N_LANDMARKS, 3), np.nan, dtype=np.float32)
        for part, sl in ((result.face_landmarks, FACE),
                         (result.left_hand_landmarks, LEFT_HAND),
                         (result.pose_landmarks, POSE),
                         (result.right_hand_landmarks, RIGHT_HAND)):
            arr = _to_array(part, sl.stop - sl.start)  # face may carry 478 (iris) -> keep 468
            if arr is not None:
                points[sl] = arr
        return LandmarkFrame(points=points, timestamp_ms=timestamp_ms)

    def close(self):
        self._landmarker.close()


# --------------------------------------------------------------------------------------
# Preprocessing (reference-exact)
# --------------------------------------------------------------------------------------

def is_left_handed(frames: np.ndarray) -> bool:
    """frames: (T, 543, 3). Fewer NaNs in the left-hand block -> left hand is signing."""
    left_nans = np.isnan(frames[:, LEFT_HAND]).sum()
    right_nans = np.isnan(frames[:, RIGHT_HAND]).sum()
    return bool(left_nans < right_nans)


def mirror(frames: np.ndarray) -> np.ndarray:
    out = frames[:, MIRROR_SOURCE].copy()
    out[..., 0] = 1.0 - out[..., 0]
    return out


def preprocess(frames: np.ndarray) -> np.ndarray:
    """(T_raw, 543, 3) raw landmarks -> (T, 1629) features (all-NaN frames dropped)."""
    frames = np.asarray(frames, dtype=np.float32)
    keep = ~np.all(np.isnan(frames), axis=(1, 2))
    frames = frames[keep][:WINDOW]
    if len(frames) == 0:
        return np.zeros((0, FEATURES_PER_FRAME), dtype=np.float32)

    if is_left_handed(frames):
        frames = mirror(frames)

    flat = frames.reshape(-1, 3).astype(np.float64)
    mean = np.nanmean(flat, axis=0) if np.isfinite(flat).any() else np.array([0.5, 0.5, 0.0])
    mean = np.where(np.isnan(mean), [0.5, 0.5, 0.0], mean)
    with np.errstate(invalid="ignore", divide="ignore"):
        std = np.sqrt(np.nanmean((flat - mean) ** 2, axis=0))
        feats = (frames.astype(np.float64) - mean) / std
    feats = np.where(np.isfinite(feats), feats, 0.0).astype(np.float32)
    return feats.reshape(len(frames), FEATURES_PER_FRAME)


# --------------------------------------------------------------------------------------
# Model + decoding
# --------------------------------------------------------------------------------------

SPEEDS = (1.0, 1.5, 2.0, 3.0)


def speed_up(frames: np.ndarray, speed: float) -> np.ndarray:
    """Play the clip `speed` times faster by keeping every `speed`-th frame.

    The model was trained on native signers (~3-5 letters/s, ~0.2-0.35 s per letter).
    Holding a letter much longer makes CTC emit it repeatedly ("caaat"); resampling
    slow signing brings it back to the training rhythm. All-NaN frames (nobody in view)
    are dropped first so they don't eat into the sampling grid.
    """
    frames = frames[~np.all(np.isnan(frames), axis=(1, 2))]
    if speed <= 1.0 or len(frames) < 2:
        return frames
    idx = np.round(np.arange(0, len(frames), speed)).astype(int)
    return frames[idx[idx < len(frames)]]


def ctc_greedy_decode(logits: np.ndarray) -> str:
    """logits: (rows, 62). Argmax, collapse repeats, drop blanks and auxiliary classes."""
    ids = logits.argmax(-1)
    out, prev = [], -1
    for i in ids:
        if i != prev and i != BLANK and 0 <= i - 1 < len(CHARSET):
            out.append(CHARSET[i - 1])
        prev = i
    return "".join(out)


def mean_confidence(logits: np.ndarray) -> float:
    """Mean softmax probability of the non-blank argmax rows (rough quality signal)."""
    z = logits - logits.max(-1, keepdims=True)
    p = np.exp(z) / np.exp(z).sum(-1, keepdims=True)
    ids = p.argmax(-1)
    nonblank = ids != BLANK
    return float(p.max(-1)[nonblank].mean()) if nonblank.any() else 0.0


@dataclass
class DecodeResult:
    text: str
    confidence: float
    frames_used: int
    frames_total: int
    left_handed: bool
    infer_ms: float
    speed: float = 1.0
    alternatives: dict[float, str] | None = None  # decodes at other speeds, for comparison


def compiled_model_path(mlpackage: Path = MLPACKAGE_PATH) -> Path:
    """Compile the .mlpackage once and cache the .mlmodelc next to it (loading the
    package directly recompiles on every start, which takes ~30 s)."""
    import shutil
    import coremltools as ct
    cached = mlpackage.with_suffix(".mlmodelc")
    src_mtime = max(p.stat().st_mtime for p in mlpackage.rglob("*") if p.is_file())
    if cached.exists() and cached.stat().st_mtime >= src_mtime:
        return cached
    tmp = Path(ct.models.utils.compile_model(str(mlpackage)))
    if cached.exists():
        shutil.rmtree(cached)
    shutil.move(str(tmp), str(cached))
    return cached


class FingerspellingModel:
    def __init__(self, mlpackage: Path = MLPACKAGE_PATH, cpu_only: bool = False):
        import coremltools as ct
        units = ct.ComputeUnit.CPU_ONLY if cpu_only else ct.ComputeUnit.ALL
        self._model = ct.models.CompiledMLModel(str(compiled_model_path(mlpackage)),
                                                compute_units=units)

    def logits(self, feats: np.ndarray) -> np.ndarray:
        """feats: (T, 1629), T <= 768 -> (ceil(T/2), 62) float32 logits."""
        t = len(feats)
        x = np.zeros((1, WINDOW, FEATURES_PER_FRAME), dtype=np.float32)
        x[0, :t] = feats
        mask = np.zeros((1, WINDOW), dtype=np.float32)
        mask[0, :t] = 1.0
        out = self._model.predict({"features": x, "mask": mask})
        rows = np.asarray(next(iter(out.values())), dtype=np.float32)[0]
        return rows[: (t + 1) // 2]

    def decode_frames(self, frames: np.ndarray, speed: float = 1.0) -> DecodeResult:
        """frames: (T_raw, 543, 3) raw landmarks. speed > 1 compresses slow signing."""
        frames = np.asarray(frames, dtype=np.float32)
        total = len(frames)
        frames = speed_up(frames, speed)
        feats = preprocess(frames)
        if len(feats) == 0:
            return DecodeResult("", 0.0, 0, total, False, 0.0, speed)
        kept = frames[~np.all(np.isnan(frames), axis=(1, 2))][:WINDOW]
        t0 = time.perf_counter()
        rows = self.logits(feats)
        infer_ms = (time.perf_counter() - t0) * 1000
        return DecodeResult(
            text=ctc_greedy_decode(rows),
            confidence=mean_confidence(rows),
            frames_used=len(feats),
            frames_total=total,
            left_handed=is_left_handed(kept),
            infer_ms=infer_ms,
            speed=speed,
        )


def frames_to_array(frames: list[LandmarkFrame]) -> np.ndarray:
    if not frames:
        return np.zeros((0, N_LANDMARKS, 3), dtype=np.float32)
    return np.stack([f.points for f in frames])


def trim_to_hands(frames: list[LandmarkFrame], pad: int = 5) -> list[LandmarkFrame]:
    """Drop leading/trailing frames without any hand (keeps `pad` frames of context)."""
    idx = [i for i, f in enumerate(frames) if f.has_hand]
    if not idx:
        return []
    return frames[max(0, idx[0] - pad): idx[-1] + pad + 1]


def trim_array_to_hands(arr: np.ndarray, pad: int = 5) -> np.ndarray:
    """Array version of trim_to_hands: (T, 543, 3) -> span where a hand is visible."""
    if len(arr) == 0:
        return arr
    hand = (np.isfinite(arr[:, LEFT_HAND]).any(axis=(1, 2))
            | np.isfinite(arr[:, RIGHT_HAND]).any(axis=(1, 2)))
    idx = np.flatnonzero(hand)
    if len(idx) == 0:
        return arr[:0]
    return arr[max(0, idx[0] - pad): idx[-1] + pad + 1]


def load_landmarks(path: str | Path) -> np.ndarray:
    """Video file (runs MediaPipe) or saved recordings/*_landmarks.npy -> (T, 543, 3),
    trimmed to the span where a hand is visible."""
    path = str(path)
    if path.endswith(".npy"):
        frames = [LandmarkFrame(points=p, timestamp_ms=i) for i, p in enumerate(np.load(path))]
    else:
        import cv2
        extractor = HolisticExtractor()  # fresh: VIDEO mode needs its own rising timestamps
        cap = cv2.VideoCapture(path)
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        frames = []
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            frames.append(extractor.process(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB),
                                            int(len(frames) * 1000 / fps)))
        cap.release()
        extractor.close()
    return frames_to_array(trim_to_hands(frames))


def decode_with_alternatives(model: FingerspellingModel, frames: np.ndarray,
                             speed: float) -> DecodeResult:
    """Decode at `speed`, and record the text at every speed in SPEEDS for comparison
    (each extra decode costs ~20 ms)."""
    result = model.decode_frames(frames, speed)
    result.alternatives = {s: (result.text if s == speed else model.decode_frames(frames, s).text)
                           for s in SPEEDS}
    return result


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Decode a video or a saved *_landmarks.npy file")
    ap.add_argument("path")
    ap.add_argument("--speed", type=float, nargs="*", default=list(SPEEDS),
                    help="speed-up factors to try (default: all)")
    args = ap.parse_args()
    model = FingerspellingModel()
    arr = load_landmarks(args.path)
    for s in args.speed:
        r = model.decode_frames(arr, s)
        print(f"{s:>4}x  text={r.text!r:<24} conf={r.confidence:.2f} "
              f"frames={r.frames_used}/{r.frames_total} left_handed={r.left_handed}")
