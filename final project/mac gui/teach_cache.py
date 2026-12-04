"""Local store of teaching-mode demonstrations, so a word plays at once instead of being
downloaded from PopSign and run through the server (12-25 s) every time the GUI starts.

Each word is two files in teach_cache/ next to this module:
  <word>.mp4  the PopSign clip re-encoded at 720 px high (H.264, ~1 MB instead of ~6 MB)
  <word>.npz  the server's keypoints for it (float16), their times, the video frame each one
              belongs to, and the server's answers (JSON): ~0.2 MB
Filled by prefetch_teach.py, and by the GUI whenever it loads a demonstration the server
recognises. Delete the folder to start over.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

DIR = Path(__file__).with_name("teach_cache")
HEIGHT = 720                    # same as the GUI's display frames
VIDEO_QUALITY = 50              # macOS H.264 encoder quality (0-100)
JPEG_QUALITY = 85               # display frames are kept as JPEG bytes in memory
NO_SEG = (-1, float("nan"), float("nan"), float("nan"))
META_KEYS = ("word", "split", "clip", "signer", "aspect", "stream", "whole", "correct")


def paths(word: str) -> tuple[Path, Path]:
    return DIR / f"{word}.npz", DIR / f"{word}.mp4"


def has(word: str) -> bool:
    return all(p.exists() for p in paths(word))


def words() -> list[str]:
    return sorted(p.stem for p in DIR.glob("*.npz") if has(p.stem))


def _writer(path: Path, fps: float, size: tuple[int, int]):
    import cv2
    fourcc = cv2.VideoWriter_fourcc(*"avc1")
    # macOS's own H.264 encoder at quality 50: half the size of OpenCV's default, looks the same
    w = cv2.VideoWriter(str(path), cv2.CAP_AVFOUNDATION, fourcc, fps, size,
                        [cv2.VIDEOWRITER_PROP_QUALITY, VIDEO_QUALITY])
    if not w.isOpened():
        w = cv2.VideoWriter(str(path), fourcc, fps, size)
    if not w.isOpened():
        raise OSError("OpenCV cannot write H.264 video here")
    return w


def encode(src: Path, dst: Path) -> tuple[float, int]:
    """Re-encode a clip at HEIGHT px high; returns (fps, frame count)."""
    import cv2
    cap = cv2.VideoCapture(str(src))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    writer, n = None, 0
    while True:
        ok, bgr = cap.read()
        if not ok:
            break
        h, w = bgr.shape[:2]
        size = (round(w * HEIGHT / h / 2) * 2, HEIGHT)     # H.264 wants even sizes
        if writer is None:
            writer = _writer(dst, fps, size)
        writer.write(cv2.resize(bgr, size, interpolation=cv2.INTER_AREA) if (w, h) != size else bgr)
        n += 1
    cap.release()
    if writer is None:
        raise OSError(f"could not decode {src}")
    writer.release()
    return fps, n


def save(info: dict, src: Path) -> None:
    """Store a demonstration (TeachWorker output with keypoints) and its source clip."""
    if info.get("offline") or not any(f[1] is not None for f in info["frames"]):
        raise ValueError("no keypoints to store")
    npz_path, mp4_path = paths(info["word"])
    DIR.mkdir(exist_ok=True)

    tmp = mp4_path.with_name(mp4_path.stem + ".part.mp4")
    fps, n = encode(src, tmp)

    t = np.array([f[0] for f in info["frames"]])
    vidx = np.clip(np.rint(t * fps), 0, n - 1).astype(np.int32)    # video frame i is at i / fps
    meta = {k: info.get(k) for k in META_KEYS}
    meta.update(fps=fps, n_video=n)
    tmp_npz = npz_path.with_name(npz_path.stem + ".part.npz")
    np.savez_compressed(tmp_npz, landmarks=np.stack([f[1] for f in info["frames"]]).astype(np.float16),
                        t=t, vidx=vidx, meta=np.array(json.dumps(meta)))
    tmp.replace(mp4_path)
    tmp_npz.replace(npz_path)


def load(word: str) -> dict | None:
    """A stored demonstration in the GUI's format (frames carry JPEG bytes), or None."""
    if not has(word):
        return None
    import cv2
    npz_path, mp4_path = paths(word)
    try:
        d = np.load(npz_path)
        meta = json.loads(str(d["meta"]))
        cap = cv2.VideoCapture(str(mp4_path))
        images = []
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            images.append(cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])[1].tobytes())
        cap.release()
        if not images:
            return None
        lms = d["landmarks"].astype(np.float32)
        frames = [(float(t), lm, NO_SEG, images[min(int(i), len(images) - 1)])
                  for t, lm, i in zip(d["t"], lms, d["vidx"])]
    except (OSError, ValueError, KeyError):
        return None                     # damaged file: the GUI falls back to loading online
    info = {k: meta.get(k) for k in META_KEYS}
    info.update(frames=frames, local=True)
    return info
