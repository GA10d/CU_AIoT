"""Fetch single clips of the PopSign ASL v1.0 dataset (Georgia Tech, CC BY 4.0), the data the
word model's vocabulary comes from: https://signdata.cc.gatech.edu/view/datasets/popsign_v1_0/

Full-resolution clips are only published as one uncompressed .tar per word and split
(0.5-2 GB). The server allows HTTP range requests, so instead of downloading the tar we
walk its 512-byte headers and download just the clip we want (~2-6 MB, 1080x1920 selfie
video at 30 fps). The tar index and the clips are cached in ~/Library/Caches/asl-monitor.
"""

from __future__ import annotations

import json
import random
import re
import threading
import urllib.request
from pathlib import Path

BASE = "https://signdata.cc.gatech.edu/data/popsign_v1_0/game/{split}/{word}.tar"
PAGE = "https://signdata.cc.gatech.edu/view/datasets/popsign_v1_0/game/{word}/index.html"
SPLITS = ("test", "val", "train")   # the Kaggle model was trained on the train portion
INDEX_LIMIT = 20                    # clips indexed per word/split (~0.2 s per header)
CACHE = Path.home() / "Library" / "Caches" / "asl-monitor" / "popsign"
TIMEOUT = 30

_lock = threading.Lock()


def site_word(word: str) -> str:
    """Model vocabulary word -> name on the PopSign site (only "TV" differs)."""
    return word.lower()


def signer_of(name: str) -> str:
    """Clip file name -> signer id, e.g. 'after/gtsignstudy4a.8032-after-...mp4' -> '8032'."""
    m = re.search(r"\.(\d+)-", name)
    return m.group(1) if m else name.split("/")[-1].split("-")[0]


def _range(url: str, start: int, n: int) -> bytes:
    req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{start + n - 1}",
                                               "User-Agent": "asl-monitor"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        data = r.read()
    if len(data) != n and not (len(data) < n and start == 0):
        raise OSError(f"server returned {len(data)} bytes instead of {n} (no range support?)")
    return data


def _index_file() -> Path:
    return CACHE / "index.json"


def _load_index() -> dict:
    try:
        return json.loads(_index_file().read_text())
    except (OSError, ValueError):
        return {}


def index(word: str, split: str = "test", limit: int = INDEX_LIMIT, progress=None) -> list[dict]:
    """First `limit` clips of a word: [{"name", "offset", "size"}], cached on disk."""
    key = f"{split}/{site_word(word)}"
    with _lock:
        cached = _load_index().get(key)
    if cached and (len(cached["clips"]) >= limit or cached["complete"]):
        return cached["clips"][:limit]
    url = BASE.format(split=split, word=site_word(word))
    clips, off, complete = [], 0, False
    while len(clips) < limit:
        h = _range(url, off, 512)
        if len(h) < 512 or h == b"\0" * 512:
            complete = True
            break
        name = h[:100].rstrip(b"\0").decode("utf-8", "replace")
        prefix = h[345:500].rstrip(b"\0").decode("utf-8", "replace")
        size = int(h[124:136].rstrip(b"\0 ").decode() or "0", 8)
        if h[156:157] in (b"0", b"\0") and size and name.lower().endswith(".mp4"):
            clips.append({"name": (prefix + "/" if prefix else "") + name,
                          "offset": off + 512, "size": size})
            if progress:
                progress(len(clips), limit)
        off += 512 + (size + 511) // 512 * 512
    with _lock:
        idx = _load_index()
        idx[key] = {"clips": clips, "complete": complete}
        CACHE.mkdir(parents=True, exist_ok=True)
        _index_file().write_text(json.dumps(idx))
    return clips


def pick(clips: list[dict], avoid_signer: str | None = None) -> dict:
    """A random clip, preferably from a different signer than last time."""
    others = [c for c in clips if signer_of(c["name"]) != avoid_signer]
    return random.choice(others or clips)


def fetch(word: str, clip: dict, split: str = "test") -> Path:
    """Download one clip (cached) and return its local path."""
    path = CACHE / split / clip["name"]
    if path.exists() and path.stat().st_size == clip["size"]:
        return path
    data = _range(BASE.format(split=split, word=site_word(word)), clip["offset"], clip["size"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    return path
