"""Evaluate the 250-word sign model on labelled WLASL clips (different signers/cameras
from the Kaggle training data, so this approximates real-world accuracy).

Downloads a few clips per word from the Voxel51/WLASL mirror on Hugging Face into
tests/.cache/wlasl on first run (WLASL is for research use; clips are not committed).

    python tests/test_word_model.py            # 20 words x 3 clips
    python tests/test_word_model.py --per-word 1
"""

import argparse
import collections
import json
import random
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import asl_pipeline as P  # noqa: E402
import word_model as W  # noqa: E402

BASE = "https://huggingface.co/datasets/Voxel51/WLASL/resolve/main/"
CACHE = HERE / ".cache" / "wlasl"
WORDS = ["hello", "thankyou", "book", "drink", "cat", "dog", "mom", "dad", "water", "food",
         "yes", "no", "apple", "bird", "happy", "sad", "please", "where", "who", "milk"]


def clips(per_word: int):
    CACHE.mkdir(parents=True, exist_ok=True)
    index = CACHE / "samples.json"
    if not index.exists():
        print("downloading WLASL index ...")
        urllib.request.urlretrieve(BASE + "samples.json", index)
    by_word = collections.defaultdict(list)
    for s in json.loads(index.read_text())["samples"]:
        by_word[s["gloss"]["label"].replace(" ", "").lower()].append(s["filepath"])
    rng = random.Random(0)
    for w in WORDS:
        for f in rng.sample(sorted(by_word[w]), min(per_word, len(by_word[w]))):
            dst = CACHE / f"{w}__{Path(f).name}"
            if not dst.exists():
                urllib.request.urlretrieve(BASE + f, dst)
            yield w, dst


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-word", type=int, default=3)
    args = ap.parse_args()
    model = W.SignWordModel()
    n = top1 = top5 = 0
    for word, path in clips(args.per_word):
        r = model.predict(P.load_landmarks(path))
        guesses = [w for w, _ in r.top]
        n += 1
        top1 += bool(guesses) and guesses[0] == word
        top5 += word in guesses
        mark = "✓" if guesses and guesses[0] == word else ("~" if word in guesses else "✗")
        print(f"{mark} {word:10s} -> {(guesses or ['-'])[0]:10s} {r.prob:5.1%}  top5={guesses}")
    print(f"\ntop-1 {top1}/{n} = {top1 / n:.0%}    top-5 {top5}/{n} = {top5 / n:.0%}")


if __name__ == "__main__":
    main()
