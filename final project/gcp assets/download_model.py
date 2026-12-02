"""Download the models into models/.

- Word model (Kaggle ISLR 1st place, TFLite, 250 words, MIT):
  https://huggingface.co/sign/kaggle-asl-signs-1st-place
- MediaPipe Holistic (Apache-2.0), only used by /stream_frames (server-side keypoints):
  https://storage.googleapis.com/mediapipe-models/holistic_landmarker/
"""

import urllib.request
from pathlib import Path

WORD_REPO = "https://huggingface.co/sign/kaggle-asl-signs-1st-place/resolve/main/"
FILES = [(WORD_REPO + name, name)
         for name in ("model.tflite", "sign_to_prediction_index_map.json", "README.md")]
FILES.append(("https://storage.googleapis.com/mediapipe-models/holistic_landmarker/"
              "holistic_landmarker/float16/latest/holistic_landmarker.task",
              "holistic_landmarker.task"))
OUT = Path(__file__).resolve().parent / "models"

OUT.mkdir(exist_ok=True)
for url, name in FILES:
    dest = OUT / name
    if dest.exists() and dest.stat().st_size > 0:
        print(f"ok      {name}")
        continue
    print(f"fetch   {name}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    urllib.request.urlretrieve(url, tmp)
    tmp.rename(dest)
print("done ->", OUT)
