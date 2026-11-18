"""Check preprocessing + Core ML model against the model author's golden fixtures.

Each fixture holds raw MediaPipe landmarks of a real Kaggle competition clip, plus the
reference preprocessed features, logits and decoded text. Fixtures are downloaded from
the OpenGlasses repo into tests/.cache on first run.

    python tests/test_fixtures.py
"""

import base64
import json
import sys
import urllib.request
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import asl_pipeline as P  # noqa: E402

BASE = "https://raw.githubusercontent.com/straff2002/OpenGlasses/main/OpenGlassesTests/Fixtures/"
NAMES = ["fingerspelling_plain", "fingerspelling_left_handed"]
CACHE = HERE / ".cache"


def load(name):
    CACHE.mkdir(exist_ok=True)
    path = CACHE / f"{name}.json"
    if not path.exists():
        print(f"downloading {name}.json ...")
        urllib.request.urlretrieve(BASE + f"{name}.json", path)
    return json.loads(path.read_text())


def f32(b64):
    return np.frombuffer(base64.b64decode(b64), dtype="<f4")


def main():
    model = P.FingerspellingModel(cpu_only=True)
    ok = True
    for name in NAMES:
        fx = load(name)
        raw = f32(fx["raw"]).reshape(fx["rawFrameCount"], P.N_LANDMARKS, 3)
        ref_feats = f32(fx["features"]).reshape(fx["processedFrameCount"], P.FEATURES_PER_FRAME)
        ref_logits = f32(fx["logits"]).reshape(-1, 62)

        feats = P.preprocess(raw)
        feat_err = float(np.abs(feats - ref_feats).max())
        logits = model.logits(feats)
        logit_err = float(np.abs(logits - ref_logits).max())
        result = model.decode_frames(raw)

        passed = (feat_err < 1e-3 and logit_err < 0.5 and result.text == fx["decoded"]
                  and result.left_handed == fx["leftHanded"])
        ok &= passed
        print(f"[{'PASS' if passed else 'FAIL'}] {name}: phrase={fx['phrase']!r} "
              f"decoded={result.text!r} (ref {fx['decoded']!r}) left={result.left_handed} "
              f"feat_err={feat_err:.2e} logit_err={logit_err:.3f}")

    # Timing with the default compute units (ANE/GPU allowed).
    fast = P.FingerspellingModel()
    feats = P.preprocess(raw)
    fast.logits(feats)  # warm-up
    import time
    t0 = time.perf_counter()
    for _ in range(5):
        fast.logits(feats)
    print(f"inference: {(time.perf_counter() - t0) / 5 * 1000:.0f} ms / window (ComputeUnit.ALL)")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
