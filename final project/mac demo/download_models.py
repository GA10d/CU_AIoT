"""Download the models into models/.

- Fingerspelling CTC model (Core ML) + MediaPipe holistic task:
  https://huggingface.co/Skunk0/openglasses-fingerspelling-ctc (Apache-2.0)
- Word (isolated sign) model, Kaggle ISLR 1st place, TFLite, 250 words:
  https://huggingface.co/sign/kaggle-asl-signs-1st-place (MIT) -> models/islr/
"""

import urllib.request
from pathlib import Path

SPELL_REPO = "https://huggingface.co/Skunk0/openglasses-fingerspelling-ctc/resolve/main/"
WORD_REPO = "https://huggingface.co/sign/kaggle-asl-signs-1st-place/resolve/main/"
FILES = [  # (source url, destination relative to models/)
    *[(SPELL_REPO + f, f) for f in (
        "Fingerspelling2P.mlpackage/Manifest.json",
        "Fingerspelling2P.mlpackage/Data/com.apple.CoreML/model.mlmodel",
        "Fingerspelling2P.mlpackage/Data/com.apple.CoreML/weights/weight.bin",
        "holistic_landmarker.task",
        "vocab.txt",
        "LICENSE",
    )],
    *[(WORD_REPO + f, f"islr/{f}") for f in ("model.tflite", "sign_to_prediction_index_map.json",
                                            "README.md")],
]
OUT = Path(__file__).resolve().parent / "models"

for url, rel in FILES:
    dest = OUT / rel
    if dest.exists() and dest.stat().st_size > 0:
        print(f"ok      {rel}")
        continue
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"fetch   {rel}")
    urllib.request.urlretrieve(url, dest)
print("done ->", OUT)
