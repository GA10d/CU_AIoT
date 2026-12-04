"""Preprocess every teaching-mode demonstration into teach_cache/, so the teaching mode
plays each word at once (and with the skeleton even when the server is down).

For each word of teach_sentences.py: download PopSign clips, send them through the server
exactly like the GUI does, keep the first one the server recognises (up to --tries signers;
otherwise the best try), and store it re-encoded at 720 px with its keypoints (~0.7 MB a word).

    python prefetch_teach.py                         # all words, server from the launcher
    python prefetch_teach.py http://localhost:5050   # another server
    python prefetch_teach.py --words lamp rain       # only these
    python prefetch_teach.py --force                 # redo words that are already stored
"""

from __future__ import annotations

import argparse
import sys
import time

from PySide6.QtCore import QCoreApplication

import popsign
import teach_cache
from monitor_gui import TEACH_DEVICE, TEACH_SPLIT, TeachWorker
from teach_sentences import SENTENCES

DEFAULT_SERVER = "http://34.74.231.112:5000"     # same as "ASL 监视器.app"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("server", nargs="?", default=DEFAULT_SERVER)
    ap.add_argument("--words", nargs="+", help="only these vocabulary words")
    ap.add_argument("--tries", type=int, default=4, help="signers tried per word (default 4)")
    ap.add_argument("--force", action="store_true", help="redo words already in teach_cache/")
    ap.add_argument("--keep-originals", action="store_true",
                    help="keep the full-size PopSign downloads (~6 MB each) in ~/Library/Caches")
    args = ap.parse_args()
    _app = QCoreApplication([])                 # TeachWorker is a QObject

    words = args.words or list(dict.fromkeys(w for _, ws, _, _ in SENTENCES for w in ws))
    todo = [w for w in words if args.force or not teach_cache.has(w)]
    print(f"{len(words)} words, {len(words) - len(todo)} already stored, {len(todo)} to do; server {args.server}")
    t0, wrong, failed = time.time(), [], []
    for n, word in enumerate(todo, 1):
        t = time.time()
        w = TeachWorker(args.server, word, TEACH_SPLIT, None, device=TEACH_DEVICE)
        w.tries, w.use_local = args.tries, False
        try:
            info = w._run()
            if info.get("offline"):
                sys.exit(f"server unreachable: {info['offline']}")
            if not info["correct"]:               # TeachWorker only stores recognised ones
                w._store(info)
                wrong.append(word)
            if not teach_cache.has(word):
                raise OSError("could not store it (see above)")
        except Exception as e:  # noqa: BLE001 - report and go on with the next word
            failed.append(word)
            print(f"[{n}/{len(todo)}] {word}: FAILED {type(e).__name__}: {e}", flush=True)
            continue
        got = [r for r in info["stream"] + [info["whole"]] if r.get("word")]
        best = max(got, key=lambda r: (r["word"] == word, r.get("prob", 0))) if got else {"word": "-", "prob": 0}
        print(f"[{n}/{len(todo)}] {word}: {'ok' if info['correct'] else 'NOT recognised'} "
              f"({best['word']} {best['prob']:.0%}), signer {info['signer']}, {time.time() - t:.1f} s", flush=True)
        if not args.keep_originals:
            for clip in popsign.index(word, TEACH_SPLIT):     # the downloads are only needed once
                (popsign.CACHE / TEACH_SPLIT / clip["name"]).unlink(missing_ok=True)

    size = sum(p.stat().st_size for p in teach_cache.DIR.glob("*")) / 1e6 if teach_cache.DIR.exists() else 0
    print(f"\ndone in {(time.time() - t0) / 60:.1f} min: {len(teach_cache.words())} words in "
          f"{teach_cache.DIR} ({size:.0f} MB)")
    if wrong:
        print("stored, but the server did not recognise any clip tried:", " ".join(wrong))
    if failed:
        print("failed (run again to retry):", " ".join(failed))
        sys.exit(1)


if __name__ == "__main__":
    main()
