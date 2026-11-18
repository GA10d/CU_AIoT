"""Download the fingerspelling CTC model (Core ML) and MediaPipe holistic task into models/.

Source: https://huggingface.co/Skunk0/openglasses-fingerspelling-ctc (Apache-2.0)
"""

import urllib.request
from pathlib import Path

REPO = "https://huggingface.co/Skunk0/openglasses-fingerspelling-ctc/resolve/main/"
FILES = [
    "Fingerspelling2P.mlpackage/Manifest.json",
    "Fingerspelling2P.mlpackage/Data/com.apple.CoreML/model.mlmodel",
    "Fingerspelling2P.mlpackage/Data/com.apple.CoreML/weights/weight.bin",
    "holistic_landmarker.task",
    "vocab.txt",
    "LICENSE",
]
OUT = Path(__file__).resolve().parent / "models"

for rel in FILES:
    dest = OUT / rel
    if dest.exists() and dest.stat().st_size > 0:
        print(f"ok      {rel}")
        continue
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"fetch   {rel}")
    urllib.request.urlretrieve(REPO + rel, dest)
print("done ->", OUT)
