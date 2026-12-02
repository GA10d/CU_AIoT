"""Isolated ASL sign (word) recognition: 250-word vocabulary.

Model: 1st place solution of the Kaggle "Google - Isolated Sign Language Recognition"
competition (hoyso48), mirrored at https://huggingface.co/sign/kaggle-asl-signs-1st-place
(MIT). The TFLite graph contains its own preprocessing, so the input is simply the raw
MediaPipe Holistic landmarks of one clip:

    inputs:  (T, 543, 3) float32, same landmark order as asl_pipeline (face, left hand,
             pose, right hand), NaN where a part is not detected
    outputs: (250,) scores; index -> word via sign_to_prediction_index_map.json

One recording = one sign. The vocabulary is the PopSign / early-childhood list
(hello, thankyou, mom, dog, water, ...): see WORDS.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from asl_pipeline import MODEL_DIR

ISLR_DIR = MODEL_DIR / "islr"
ISLR_MODEL_PATH = ISLR_DIR / "model.tflite"
ISLR_MAP_PATH = ISLR_DIR / "sign_to_prediction_index_map.json"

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
    def word(self) -> str:
        return self.top[0][0] if self.top else ""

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
    def __init__(self, model_path: Path = ISLR_MODEL_PATH, map_path: Path = ISLR_MAP_PATH):
        self._runner = _interpreter(model_path).get_signature_runner("serving_default")
        index = json.loads(Path(map_path).read_text())
        self.words = [w for w, _ in sorted(index.items(), key=lambda kv: kv[1])]

    def scores(self, frames: np.ndarray) -> np.ndarray:
        """(T, 543, 3) raw landmarks -> (250,) probabilities."""
        out = self._runner(inputs=np.ascontiguousarray(frames, dtype=np.float32))["outputs"]
        out = np.asarray(out, dtype=np.float64)
        if not (np.all(out >= 0) and abs(out.sum() - 1.0) < 1e-3):  # logits -> softmax
            out = np.exp(out - out.max())
            out /= out.sum()
        return out

    def predict(self, frames: np.ndarray, k: int = 5) -> WordResult:
        frames = np.asarray(frames, dtype=np.float32)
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
    from asl_pipeline import load_landmarks
    ap = argparse.ArgumentParser(description="Recognise one ASL sign from a video or *_landmarks.npy")
    ap.add_argument("path")
    args = ap.parse_args()
    r = SignWordModel().predict(load_landmarks(args.path))
    print(f"{r.frames_used} frames, {r.infer_ms:.0f} ms")
    for w, p in r.top:
        print(f"  {p:6.1%}  {pretty(w)}")
