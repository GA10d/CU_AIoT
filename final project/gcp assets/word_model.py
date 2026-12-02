"""Isolated ASL sign (word) recognition, 250-word vocabulary. Runs on Linux, macOS, Windows.

Model: 1st place solution of the Kaggle "Google - Isolated Sign Language Recognition"
competition (hoyso48), mirrored at https://huggingface.co/sign/kaggle-asl-signs-1st-place
(MIT). The TFLite graph contains its own preprocessing, so the input is simply the raw
MediaPipe Holistic landmarks of one sign:

    inputs:  (T, 543, 3) float32, landmark order in landmarks.py, NaN where a part is missing
    outputs: (250,) logits; index -> word via sign_to_prediction_index_map.json

Vocabulary: PopSign ASL / early-childhood words (hello, thankyou, mom, dog, water, ...).

    python word_model.py samples/thankyou.npy
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from landmarks import as_landmarks

MODEL_DIR = Path(__file__).resolve().parent / "models"
MODEL_PATH = MODEL_DIR / "model.tflite"
MAP_PATH = MODEL_DIR / "sign_to_prediction_index_map.json"

# Display names for vocabulary entries that are glued together in the label map.
PRETTY = {
    "callonphone": "call (on phone)", "frenchfries": "french fries", "glasswindow": "glass / window",
    "haveto": "have to", "hesheit": "he / she / it", "icecream": "ice cream",
    "minemy": "mine / my", "thankyou": "thank you", "weus": "we / us",
}


def pretty(word: str) -> str:
    return PRETTY.get(word, word)


@dataclass
class WordResult:
    top: list[tuple[str, float]]   # [(word, probability)], best first
    frames_used: int
    infer_ms: float

    @property
    def word(self) -> str | None:
        return self.top[0][0] if self.top else None

    @property
    def prob(self) -> float:
        return self.top[0][1] if self.top else 0.0


def _interpreter(path: Path):
    try:
        from ai_edge_litert.interpreter import Interpreter
    except ImportError:  # fall back to full TensorFlow if LiteRT is not installed
        from tensorflow.lite.python.interpreter import Interpreter
    return Interpreter(model_path=str(path))


class SignWordModel:
    """Not thread-safe: use one instance per thread or guard it with a lock."""

    def __init__(self, model_path: Path = MODEL_PATH, map_path: Path = MAP_PATH):
        if not Path(model_path).exists():
            raise FileNotFoundError(f"{model_path} not found; run `python download_model.py` first")
        self._runner = _interpreter(model_path).get_signature_runner("serving_default")
        index = json.loads(Path(map_path).read_text())
        self.words = [w for w, _ in sorted(index.items(), key=lambda kv: kv[1])]

    def scores(self, frames: np.ndarray) -> np.ndarray:
        """(T, 543, 3) raw landmarks -> (250,) probabilities."""
        out = self._runner(inputs=np.ascontiguousarray(frames, dtype=np.float32))["outputs"]
        out = np.asarray(out, dtype=np.float64).reshape(-1)
        if not (np.all(out >= 0) and abs(out.sum() - 1.0) < 1e-3):  # logits -> softmax
            out = np.exp(out - out.max())
            out /= out.sum()
        return out

    def predict(self, frames, k: int = 5) -> WordResult:
        frames = as_landmarks(frames)
        frames = frames[~np.all(np.isnan(frames), axis=(1, 2))]  # nobody in view
        if len(frames) == 0:
            return WordResult([], 0, 0.0)
        t0 = time.perf_counter()
        p = self.scores(frames)
        infer_ms = (time.perf_counter() - t0) * 1000
        best = np.argsort(-p)[:k]
        return WordResult([(self.words[i], float(p[i])) for i in best], len(frames), infer_ms)


if __name__ == "__main__":
    import argparse
    from landmarks import trim_to_hands
    ap = argparse.ArgumentParser(description="Recognise one ASL sign from a (T, 543, 3) .npy file")
    ap.add_argument("npy")
    args = ap.parse_args()
    arr, _ = trim_to_hands(as_landmarks(np.load(args.npy, allow_pickle=False)))
    r = SignWordModel().predict(arr)
    print(f"{r.frames_used} frames, {r.infer_ms:.0f} ms")
    for w, p in r.top:
        print(f"  {p:6.1%}  {pretty(w)}")
