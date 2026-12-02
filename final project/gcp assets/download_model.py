"""Download the word model (Kaggle ISLR 1st place, TFLite, 250 words, MIT) into models/.

Source: https://huggingface.co/sign/kaggle-asl-signs-1st-place
"""

import urllib.request
from pathlib import Path

REPO = "https://huggingface.co/sign/kaggle-asl-signs-1st-place/resolve/main/"
FILES = ("model.tflite", "sign_to_prediction_index_map.json", "README.md")
OUT = Path(__file__).resolve().parent / "models"

OUT.mkdir(exist_ok=True)
for name in FILES:
    dest = OUT / name
    if dest.exists() and dest.stat().st_size > 0:
        print(f"ok      {name}")
        continue
    print(f"fetch   {name}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    urllib.request.urlretrieve(REPO + name, tmp)
    tmp.rename(dest)
print("done ->", OUT)
