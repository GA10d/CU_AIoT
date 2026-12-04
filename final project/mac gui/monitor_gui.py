"""Mac monitor GUI for the ASL word server: shows, live, the keypoints the server receives
(body + face outline + both hands, and a rotatable 3-D view of each hand) together with
the recognition results.

    python monitor_gui.py                          # server address from the last run
    python monitor_gui.py http://<VM IP>:5000

Data comes from the server's monitor feed (GET /monitor/frames and /monitor/results),
so it shows whatever any client (the Raspberry Pi, simulate_pi.py, ...) sends.

For live streams it also shows how the server cuts signs: the start line and the
put-down line (from the wrist height thresholds, which adapt to where the hands rest),
whether the server thinks the hands are down, signing, or just lowered, and when a new
stream starts or a movement is ignored.

Test mode (switch at the top right, "PopSign 测试"): pick a word, and a random clip of a real signer from the PopSign
dataset (the model's own vocabulary source) is downloaded, uploaded to the server as JPEG
frames exactly like the Raspberry Pi does (/stream_frames), and played back once with the
keypoints the server extracted, followed by the server's answer.

Teaching mode ("教学"): pick an example sentence built from the vocabulary; each word is
demonstrated by a PopSign clip with the server's skeleton, looping, with the current word
highlighted in the sentence. Live results from the Pi are checked against that word.

Live mode also shows the sentence the server is building from the signs (words so far and
their English, or the last finished sentence) with a "Reset sentence" button (Cmd+R) for
when a sign went wrong: the server drops the words so far and the next sign starts afresh.

The language selector at the top right switches the UI between Chinese and English.
"""

from __future__ import annotations

import io
import json
import threading
import urllib.parse
import math
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from collections import OrderedDict, deque

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSettings, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QImage, QKeySequence, QPainter, QPalette, QPen, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
                               QPushButton, QSizePolicy, QSplitter, QStackedWidget, QVBoxLayout,
                               QWidget)

import popsign
import teach_cache
import skeleton as S
from i18n import LANGS, hint, label, on_change, set_lang, tr
import i18n
from teach_sentences import (ACTIONS, QUERIES, SENTENCES, action_icon, action_text, category, gloss,
                             meaning, tag_tooltip)

DEFAULT_SERVER = "http://localhost:5000"
POLL_INTERVAL = 0.1        # s between polls of the monitor feed
MAX_QUEUE = 300            # frames (~10 s); older ones are dropped if playback falls behind
MAX_STEP = 0.2             # s; longer gaps inside a clip are played as this
CATCHUP_LAG = 0.3          # s behind schedule -> play at CATCHUP_SPEED until caught up
CATCHUP_SPEED = 2.0
SKIP_LAG = 1.5             # s behind schedule -> drop frames instead
IDLE_AFTER = 2.0           # s without new frames -> "waiting" overlay
RESULT_TIMEOUT = 5.0       # s; show a result even if its frames never play
LOW_CONF = 0.5

C_BG = QColor(24, 26, 30)
C_GRID = QColor(40, 43, 50)
C_FACE = QColor(120, 125, 135)
C_POSE = QColor(200, 200, 210)
C_LEFT = QColor(255, 150, 60)     # signer's left hand
C_RIGHT = QColor(70, 190, 255)    # signer's right hand
C_TEXT = QColor(235, 235, 240)
C_DIM = QColor(140, 140, 150)
C_REST = QColor(120, 150, 210)    # segmenter: hands down
C_SIGN = QColor(90, 205, 120)     # signing
C_END = QColor(240, 180, 60)      # hands just lowered, about to end the sign
SEG_STYLE = {0: (("手已放下 · 等待下一个手势", "Hands down · waiting for the next sign"), C_REST),
             1: (("比划中", "Signing"), C_SIGN),
             2: (("手放下了 · 确认中…", "Hands lowered · confirming…"), C_END)}
DEFAULT_ENTER = 0.35              # server defaults; higher means it learned a raised rest
STREAM_REASONS = {"reset": ("设备开始或重连", "device started or reconnected"),
                  "idle": ("超过 5 秒没收到数据", "no data for over 5 s"),
                  "clock": ("设备时间倒退", "device clock went backwards"),
                  "first": ("第一次收到这台设备", "first data from this device")}
DROP_REASONS = {"too_short": ("动作太短，忽略", "Too short, ignored"),
                "moved_to_rest": ("只是把手放到休息位置，忽略", "Just moving the hands to rest, ignored")}
NO_SEG = (-1, float("nan"), float("nan"), float("nan"))
TEST_DEVICE = "mac-test"          # device name the test mode streams as
TEST_JPEG_WIDTH = 640             # same as the Raspberry Pi uploader's default
TEST_JPEG_QUALITY = 70
TEST_DISPLAY_HEIGHT = 720         # video frames kept for display
TEACH_DEVICE = "mac-teach"        # device name the teaching mode streams as
TEACH_SPLIT = "train"             # most clips per word; demonstrations, not a test
TEACH_TRIES = 2                   # signers tried per word for a clip the server gets right
TEACH_CACHE = 24                  # words kept in memory (~5 MB each)
TEACH_HOLD = 0.8                  # s pause on the last frame before the clip loops
HIDDEN_DEVICES = (TEST_DEVICE, TEACH_DEVICE)
HOME_POLL = 0.5                   # s between polls of /home/state (the sentence in progress)


# --------------------------------------------------------------------------------------
# Network: poll the server's monitor feed
# --------------------------------------------------------------------------------------

class FeedWorker(QThread):
    frames = Signal(object, object, object, object)   # clip, ts, landmarks (N, 543, 3), seg (N, 4)
    results = Signal(list, bool)                 # results, is_initial_history
    partial = Signal(dict)                       # device -> partial guess
    home = Signal(dict)                          # /home/state: sentence in progress, last ones
    status = Signal(bool, str)                   # connected, message

    def __init__(self, server: str):
        super().__init__()
        self.server = server.rstrip("/")
        self._stop = False

    def stop(self):
        self._stop = True

    def _get(self, path: str, timeout: float = 5.0) -> bytes:
        with urllib.request.urlopen(self.server + path, timeout=timeout) as resp:
            return resp.read()

    def run(self):
        seq, rid = -1, -1
        connected = False
        n_frames, t_count, rtt = 0, time.time(), 0.0
        t_home = 0.0
        while not self._stop:
            t0 = time.time()
            if t0 - t_home >= HOME_POLL:
                t_home = t0
                try:
                    self.home.emit(json.loads(self._get("/home/state", timeout=3)))
                except (urllib.error.URLError, OSError, ValueError):
                    pass                     # an older server without /home: no sentence bar
            try:
                res = json.loads(self._get(f"/monitor/results?after={rid}"))
                rtt = 0.8 * rtt + 0.2 * (time.time() - t0) if connected else time.time() - t0
                if res["results"]:
                    self.results.emit(res["results"], rid < 0)
                    rid = res["results"][-1]["id"]
                elif rid < 0:
                    rid = 0
                self.partial.emit(res.get("partial") or {})

                d = np.load(io.BytesIO(self._get(f"/monitor/frames?after={seq}")))
                if len(d["seq"]):
                    seq = int(d["seq"][-1])
                    if "seg_state" in d.files:       # (state, height, enter, exit) per frame
                        seg = np.stack([d["seg_state"].astype(np.float32), d["seg_height"],
                                        d["seg_enter"], d["seg_exit"]], axis=1)
                    else:                            # older server
                        seg = np.tile(np.array(NO_SEG, np.float32), (len(d["seq"]), 1))
                    self.frames.emit(d["clip"], d["ts"], d["landmarks"].astype(np.float32), seg)
                    n_frames += len(d["seq"])
                else:
                    seq = max(seq, int(d["last_seq"]))
                connected = True
            except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
                connected = False
                self.status.emit(False, tr("连接失败：", "Connection failed: ") + f"{getattr(e, 'reason', e)}")
                for _ in range(10):
                    if self._stop:
                        return
                    time.sleep(0.1)
                continue

            if time.time() - t_count >= 1.0:
                fps = n_frames / (time.time() - t_count)
                n_frames, t_count = 0, time.time()
                self.status.emit(True, tr(f"已连接 · 收到 {fps:4.1f} 帧/秒 · 往返 {rtt * 1000:.0f} ms",
                                          f"Connected · {fps:4.1f} frames/s · round trip {rtt * 1000:.0f} ms"))
            time.sleep(max(0.0, POLL_INTERVAL - (time.time() - t0)))


# --------------------------------------------------------------------------------------
# Test mode: a PopSign clip -> server (like the Pi) -> keypoints + answer
# --------------------------------------------------------------------------------------

class TestWorker(QThread):
    progress = Signal(str)
    clip_started = Signal(int)        # server clip id: hide it from the live view
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, server: str, word: str, split: str, avoid_signer: str | None,
                 device: str = None):
        super().__init__()
        self.server, self.word, self.split, self.avoid = server.rstrip("/"), word, split, avoid_signer
        self.device = device or TEST_DEVICE

    def _req(self, path: str, data: bytes | None = None, timeout: float = 30.0):
        req = urllib.request.Request(self.server + path, data=data, method="POST" if data is not None else "GET",
                                     headers={"Content-Type": "application/octet-stream"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            body = e.read()
            try:
                return json.dumps({"http_error": e.code, **json.loads(body)}).encode()
            except ValueError:
                raise OSError(f"HTTP {e.code} from {path.split('?')[0]}") from None

    def _json(self, path: str, data: bytes | None = None, timeout: float = 30.0) -> dict:
        return json.loads(self._req(path, data, timeout))

    def run(self):
        try:
            self.done.emit(self._run())
        except Exception as e:  # noqa: BLE001 - shown in the panel
            self.failed.emit(f"{type(e).__name__}: {e}")

    def _run(self) -> dict:
        t_start = time.time()
        out = self._process(self._fetch_video())
        out["total_s"] = time.time() - t_start
        return out

    def _fetch_video(self, display_jpeg: bool = False) -> dict:
        """Pick and download a PopSign clip of the word; decode it into upload JPEGs and
        display frames (QImages, or JPEG bytes when display_jpeg, which use ~15x less
        memory and are decoded while playing)."""
        import cv2   # only the test and teaching modes need OpenCV
        clips = popsign.index(self.word, self.split, progress=lambda i, n: self.progress.emit(
            tr(f"读取 PopSign 目录 {i}/{n}…", f"Reading the PopSign index {i}/{n}…")))
        if not clips:
            raise OSError(f"PopSign has no {self.split} clips for {self.word!r}")
        clip = popsign.pick(clips, self.avoid)
        self.progress.emit(tr(f"下载一段视频（{clip['size'] / 1e6:.1f} MB）…",
                              f"Downloading a clip ({clip['size'] / 1e6:.1f} MB)…"))
        path = popsign.fetch(self.word, clip, self.split)

        cap = cv2.VideoCapture(str(path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        images, jpegs, times = [], [], []
        aspect = None
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            h, w = bgr.shape[:2]
            aspect = aspect or w / h
            small = cv2.resize(bgr, (TEST_JPEG_WIDTH, round(h * TEST_JPEG_WIDTH / w)),
                               interpolation=cv2.INTER_AREA) if w > TEST_JPEG_WIDTH else bgr
            jpegs.append(cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, TEST_JPEG_QUALITY])[1].tobytes())
            disp = cv2.resize(bgr, (round(w * TEST_DISPLAY_HEIGHT / h), TEST_DISPLAY_HEIGHT),
                              interpolation=cv2.INTER_AREA)
            if display_jpeg:
                images.append(cv2.imencode(".jpg", disp, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes())
            else:
                disp = cv2.cvtColor(disp, cv2.COLOR_BGR2RGB)
                images.append(QImage(disp.data, disp.shape[1], disp.shape[0], disp.strides[0],
                                     QImage.Format_RGB888).copy())
            times.append(len(times) / fps)
        cap.release()
        if not jpegs:
            raise OSError(f"could not decode {path.name}")
        return {"clip": clip, "images": images, "jpegs": jpegs, "times": times, "aspect": aspect}

    def _process(self, video: dict) -> dict:
        """Stream the clip to the server like the Pi; return the server's keypoints paired
        with the video frames, plus its streamed and whole-clip answers."""
        clip, images, jpegs, times, aspect = (video[k] for k in ("clip", "images", "jpegs", "times", "aspect"))
        # stream it like the Pi: JPEG batches to /stream_frames, then /stream/end
        last_seq = int(self._json("/monitor/results?after=999999999999")["last_seq"])
        base = time.time()
        ts = np.array(times) + base
        q = urllib.parse.urlencode({"device": self.device, "k": 5})
        clip_id = None
        t_up = time.time()
        for i in range(0, len(jpegs), 30):
            self.progress.emit(tr(f"上传到云端 {min(i + 30, len(jpegs))}/{len(jpegs)} 帧…",
                                  f"Uploading to the cloud {min(i + 30, len(jpegs))}/{len(jpegs)} frames…"))
            batch = jpegs[i:i + 30]
            buf = io.BytesIO()
            np.savez(buf, jpeg=np.frombuffer(b"".join(batch), np.uint8),
                     sizes=np.array([len(j) for j in batch], np.int64), timestamps=ts[i:i + 30])
            res = self._json(f"/stream_frames?{q}" + ("&reset=1" if i == 0 else ""), buf.getvalue())
            if "error" in res:
                raise OSError(f"server: {res['error']}")
            if clip_id is None:
                clip_id = int(res["clip"])
                self.clip_started.emit(clip_id)
        self.progress.emit(tr("云端提取关键点、切分、识别…", "Cloud: extracting keypoints, splitting, recognising…"))
        end = self._json(f"/stream/end?{q}", b"", timeout=120)
        stream_results = end.get("results", [])
        t_cloud = time.time() - t_up

        # the keypoints the server extracted (from its monitor feed)
        frames, after = [], last_seq
        for _ in range(20):
            d = np.load(io.BytesIO(self._req(f"/monitor/frames?after={after}")))
            if len(d["seq"]):
                after = int(d["seq"][-1])
                mine = d["clip"] == clip_id
                for k in np.flatnonzero(mine):
                    seg = (float(d["seg_state"][k]), float(d["seg_height"][k]),
                           float(d["seg_enter"][k]), float(d["seg_exit"][k])) if "seg_state" in d.files else NO_SEG
                    frames.append((float(d["ts"][k]), d["landmarks"][k].astype(np.float32), seg))
            if len(frames) >= len(jpegs) or not len(d["seq"]):
                break
        if not frames:
            raise OSError("server returned no keypoints for this clip")

        # the same keypoints as one sign, without segmentation (separates the two failures)
        buf = io.BytesIO()
        np.savez(buf, landmarks=np.stack([f[1] for f in frames]).astype(np.float16),
                 timestamps=np.array([f[0] for f in frames]))
        whole = self._json(f"/predict?{q}&monitor=0", buf.getvalue())

        # pair each keypoint frame with its video frame
        out = []
        for t, lm, seg in frames:
            i = int(np.argmin(np.abs(ts - t)))
            out.append((t - base, lm, seg, images[i]))
        return {"word": self.word, "split": self.split, "clip": clip, "signer": popsign.signer_of(clip["name"]),
                "frames": out, "aspect": aspect, "n_sent": len(jpegs), "stream": stream_results,
                "whole": whole, "cloud_s": t_cloud,
                "kb_per_frame": sum(map(len, jpegs)) / len(jpegs) / 1024}


class TeachWorker(TestWorker):
    """Teaching mode: a demonstration clip of one word, with the server's keypoints.
    Prefers a clip the server recognises correctly (tries up to TEACH_TRIES signers), and
    falls back to the video alone when the server can't be reached."""

    tries = TEACH_TRIES
    use_local = True                      # prefetch_teach.py turns this off to refresh

    def _run(self) -> dict:
        if self.use_local:                # preprocessed demonstration on disk: no network
            local = teach_cache.load(self.word)
            if local is not None:
                return local
        try:                              # quick check, so a dead server costs 4 s, not 30
            self._json("/health", timeout=4)
        except OSError as e:
            return self._video_only(self._fetch_video(display_jpeg=True), f"{getattr(e, 'reason', e)}")
        tried = []
        for _ in range(self.tries):
            video = self._fetch_video(display_jpeg=True)
            try:
                info = self._process(video)
            except OSError as e:          # includes URLError / timeouts: server unavailable
                return self._video_only(video, f"{getattr(e, 'reason', e)}")
            info["correct"] = teach_correct(info)
            if info["correct"]:
                self._store(info)
                return info
            tried.append(info)
            self.avoid = info["signer"]
            self.progress.emit(tr("服务器没认对这一段，换一个人的示范…",
                                  "The server got this clip wrong, trying another signer…"))
        return tried[0]

    def _store(self, info: dict):
        """Keep a recognised demonstration on disk, so it plays at once next time."""
        try:
            teach_cache.save(info, popsign.CACHE / self.split / info["clip"]["name"])
        except Exception as e:  # noqa: BLE001 - the demonstration still plays from memory
            print(f"teach cache: could not store {self.word}: {e}", file=sys.stderr)

    def _video_only(self, video: dict, reason: str) -> dict:
        frames = [(t, None, NO_SEG, img) for t, img in zip(video["times"], video["images"])]
        return {"word": self.word, "split": self.split, "clip": video["clip"],
                "signer": popsign.signer_of(video["clip"]["name"]), "frames": frames,
                "aspect": video["aspect"], "stream": [], "whole": {}, "correct": None,
                "offline": reason}


PRACTICE_HINT = ("对着树莓派的摄像头比这个词，识别结果会显示在这里。",
                 "Sign this word to the Raspberry Pi's camera; the result appears here.")


def teach_correct(info: dict) -> bool:
    """Did the server recognise the demonstration (streamed or as a whole clip)?"""
    words = [r.get("word") for r in info.get("stream", [])] + [info.get("whole", {}).get("word")]
    return info["word"] in words


class TestPage(QWidget):
    """Test mode: left = the clip with the server's keypoints, right = vocabulary, controls,
    the answer and a log of the tests."""
    play = Signal(str, str)           # word, split
    replay = Signal()

    def __init__(self):
        super().__init__()
        # left: clip + skeleton
        self.view = SkeletonView()
        on_change(lambda: setattr(self.view, "placeholder", tr("在右边选一个词，双击播放",
                                                                "Pick a word on the right, double-click to play")))
        self.view.aspect = 9 / 16
        self.status = hint(QLabel(), "双击单词，或者选中后点「播放」。",
                           "Double-click a word, or select it and press \u201cPlay\u201d.")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("font-size: 15px; padding: 4px;")
        self.replay_btn = label(QPushButton(), "重播这一段", "Replay this clip")
        self.replay_btn.setEnabled(False)
        self.replay_btn.clicked.connect(self.replay)
        srow = QHBoxLayout()
        srow.addWidget(self.status, 1)
        srow.addWidget(self.replay_btn)
        left = QVBoxLayout()
        left.addWidget(self.view, 1)
        left.addLayout(srow)

        # right: vocabulary + controls
        self.search = QLineEdit()
        label(self.search, "搜索单词…", "Search words…", "setPlaceholderText")
        self.search.textChanged.connect(self._filter)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _: self._play())
        self.count = QLabel("")
        self.count.setStyleSheet("color: #888;")
        self.split = QComboBox()
        splits = ((("test（测试集）", "test (test set)"), "test"), (("val（验证集）", "val (validation set)"), "val"),
                  (("train（训练集，模型多半见过）", "train (the model has probably seen it)"), "train"))
        for _, v in splits:
            self.split.addItem("", v)
        on_change(lambda: [self.split.setItemText(i, tr(*names)) for i, (names, _) in enumerate(splits)])
        label(self.split, "test / val 是测试集、验证集；train 很可能是模型训练用过的视频，准确率会偏高",
              "test / val: held-out clips; train: clips the model was probably trained on, so accuracy "
              "looks higher", "setToolTip")
        self.go = label(QPushButton(), "播放随机一段", "Play a random clip")
        self.go.clicked.connect(self._play)
        self.rand = label(QPushButton(), "随机一个词", "Random word")
        self.rand.clicked.connect(self._random)
        brow = QVBoxLayout()
        brow.addWidget(self.go)
        brow.addWidget(self.rand)
        vocab = QVBoxLayout()
        vocab.addWidget(label(QLabel(), "词表（模型认识的 250 个词）", "Vocabulary (the model's 250 words)"))
        vocab.addWidget(self.search)
        vocab.addWidget(self.list, 1)
        vocab.addWidget(self.count)
        vocab.addWidget(label(QLabel(), "数据集划分", "Dataset split"))
        vocab.addWidget(self.split)
        vocab.addLayout(brow)

        # right: answer
        self.answer = QLabel("")
        self.answer.setStyleSheet("color: #aaa; font-size: 15px;")
        self.word = QLabel("—")
        self.word.setStyleSheet("font-size: 40px; font-weight: bold;")
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setTextFormat(Qt.RichText)
        self.bars = TopBars()
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setStyleSheet("color: #888;")
        self.score = QLabel("")
        self.score.setStyleSheet("color: #bbb;")
        self.log = QListWidget()
        link = ("<a style='color:#7aa7ff' href='https://signdata.cc.gatech.edu/view/datasets/"
                "popsign_v1_0/'>PopSign ASL v1.0</a>")
        credit = label(QLabel(), f"视频：{link}（Georgia Tech，CC BY 4.0）", f"Videos: {link} (Georgia Tech, CC BY 4.0)")
        credit.setOpenExternalLinks(True)
        credit.setStyleSheet("color: #888; font-size: 11px;")
        res = QVBoxLayout()
        res.addWidget(label(QLabel(), "识别结果", "Result"))
        res.addWidget(self.answer)
        res.addWidget(self.word)
        res.addWidget(self.detail)
        res.addWidget(self.bars)
        res.addWidget(self.info)
        res.addWidget(self.score)
        res.addWidget(label(QLabel(), "测试记录", "Test log"))
        res.addWidget(self.log, 1)
        res.addWidget(credit)

        right = QHBoxLayout()
        vw, rw = QWidget(), QWidget()
        vw.setLayout(vocab)
        rw.setLayout(res)
        right_split = QSplitter()             # vocabulary | answer, side by side
        right_split.addWidget(vw)
        right_split.addWidget(rw)
        right_split.setSizes([230, 370])
        right.addWidget(right_split)

        split = QSplitter()
        lw, rw2 = QWidget(), QWidget()
        lw.setLayout(left)
        rw2.setLayout(right)
        split.addWidget(lw)
        split.addWidget(rw2)
        split.setSizes([620, 660])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split)
        self.n = self.ok_stream = self.ok_whole = 0
        self.shown = None
        on_change(self._show_count)

    def _show_count(self):
        if self.shown is not None:
            self.count.setText(tr(f"共 {self.shown} 个词", f"{self.shown} words"))

    def set_words(self, words: list[dict]):
        self.list.clear()
        for w in words:
            item = QListWidgetItem(w["label"] if w["label"] == w["word"] else f"{w['label']}  ({w['word']})")
            item.setData(Qt.UserRole, w["word"])
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)
        self.shown = self.list.count()
        self._show_count()

    def _filter(self, text: str):
        text = text.strip().lower()
        shown = 0
        for i in range(self.list.count()):
            item = self.list.item(i)
            hide = bool(text) and text not in item.text().lower()
            item.setHidden(hide)
            shown += not hide
        self.shown = shown
        self._show_count()

    def _random(self):
        visible = [i for i in range(self.list.count()) if not self.list.item(i).isHidden()]
        if visible:
            import random
            self.list.setCurrentRow(random.choice(visible))
            self.list.scrollToItem(self.list.currentItem())
            self._play()

    def _play(self):
        item = self.list.currentItem()
        if item is not None and self.go.isEnabled():
            self.play.emit(item.data(Qt.UserRole), self.split.currentData())

    def set_busy(self, busy: bool, text: str = ""):
        self.go.setEnabled(not busy)
        self.rand.setEnabled(not busy)
        self.replay_btn.setEnabled(not busy and self.replay_btn.property("ready") is True)
        if text:
            self.status.setText(text)

    def show_playing(self, info: dict):
        self.answer.setText(tr("正确答案：", "Correct answer: ") + f"<b>{info['word']}</b>")
        self.answer.setTextFormat(Qt.RichText)
        self.word.setText("…")
        self.word.setStyleSheet("font-size: 40px; font-weight: bold; color: #888;")
        self.detail.setText("")
        self.bars.set_items([])
        self.info.setText(tr("签名者 ", "Signer ") + f"{info['signer']} · {info['split']} · {info['clip']['name'].split('/')[-1]}")
        self.view.caption = ""

    def show_result(self, tp: dict, record: bool):
        want = tp["word"]
        signs = [r for r in tp["stream"] if r.get("word")]
        best = max(signs, key=lambda r: r.get("prob", 0)) if signs else None
        whole = tp["whole"] if tp["whole"].get("word") else None
        s_ok = best is not None and best["word"] == want
        w_ok = whole is not None and whole["word"] == want
        main, ok = (best, s_ok) if best else (whole, w_ok)

        def mark(good):
            return "<span style='color:#5c5'>✓</span>" if good else "<span style='color:#e66'>✗</span>"

        none = tr("（没有结果）", "(no result)")

        def desc(r):
            return f"{r['label']} {r['prob']:.0%}" if r else none
        label = main["label"] if main else none
        self.word.setText(label + (" ✓" if ok else " ✗"))
        self.word.setStyleSheet(f"font-size: 40px; font-weight: bold; color: {'#5c5' if ok else '#e66'};")
        self.detail.setText(
            f"{mark(s_ok)} " + tr("流式（和树莓派一样，服务器切分）：", "Streamed (like the Pi, split by the server): ")
            + (tr("、", ", ").join(desc(r) for r in signs) or tr("没切出手势", "no sign found")) + "<br>"
            f"{mark(w_ok)} " + tr("整段识别（不切分）：", "Whole clip (not split): ") + desc(whole))
        self.bars.set_items([(t["label"], t["prob"]) for t in (main or {}).get("top", [])])
        self.info.setText(tr(f"签名者 {tp['signer']} · {tp['split']} · {tp['n_sent']} 帧，每帧 {tp['kb_per_frame']:.0f} KB"
                             f" · 云端用时 {tp['cloud_s']:.1f} s",
                             f"Signer {tp['signer']} · {tp['split']} · {tp['n_sent']} frames, {tp['kb_per_frame']:.0f} KB each"
                             f" · cloud time {tp['cloud_s']:.1f} s") + f"\n{tp['clip']['name'].split('/')[-1]}")
        self.view.caption, self.view.caption_dim = label, not ok
        self.view.update()
        self.replay_btn.setProperty("ready", True)
        if record:
            self.n += 1
            self.ok_stream += s_ok
            self.ok_whole += w_ok
            self.score.setText(tr(f"已测 {self.n} 段 · 流式对 {self.ok_stream} 段（{self.ok_stream / self.n:.0%}）"
                                  f" · 整段对 {self.ok_whole} 段（{self.ok_whole / self.n:.0%}）",
                                  f"{self.n} clips tested · streamed right {self.ok_stream} ({self.ok_stream / self.n:.0%})"
                                  f" · whole clip right {self.ok_whole} ({self.ok_whole / self.n:.0%})"))
            item = QListWidgetItem(f"{time.strftime('%H:%M:%S')}  {want:<12} {tr('流式', 'stream')} "
                                   f"{best['label'] if best else '—'} {'✓' if s_ok else '✗'} · {tr('整段', 'whole')} "
                                   f"{whole['label'] if whole else '—'} {'✓' if w_ok else '✗'} · "
                                   f"{tr('签名者', 'signer')} {tp['signer']}")
            item.setForeground(QColor(120, 200, 140) if s_ok else QColor(230, 120, 120))
            self.log.insertItem(0, item)


class TeachPage(QWidget):
    """Teaching mode: right = example sentences; left = a demonstration clip of the current
    word (PopSign video + the server's skeleton, looping) above the sentence with the
    current word highlighted, and previous / next word buttons."""
    select = Signal(int, int)         # sentence index, word index
    replay = Signal()

    def __init__(self):
        super().__init__()
        # left: demonstration + sentence strip + controls
        self.view = SkeletonView()
        self.view.aspect = 9 / 16
        self.view.show_seg = False
        self.strip = QLabel("")
        self.strip.setTextFormat(Qt.RichText)
        self.strip.setAlignment(Qt.AlignCenter)
        self.strip.setWordWrap(True)
        self.strip.setStyleSheet("font-size: 28px; font-weight: bold; padding: 8px 4px 2px 4px;")
        self.strip.linkActivated.connect(lambda j: self.select.emit(self.si, int(j)))
        self.meaning = QLabel("")
        self.meaning.setTextFormat(Qt.RichText)
        self.meaning.setAlignment(Qt.AlignCenter)
        self.meaning.setStyleSheet("font-size: 17px; color: #aaa;")
        self.prev_btn = label(QPushButton(), "◀ 上一个词", "◀ Previous word")
        self.next_btn = label(QPushButton(), "下一个词 ▶", "Next word ▶")
        self.replay_btn = label(QPushButton(), "从头播放", "Restart")
        self.prev_btn.clicked.connect(self.go_prev)
        self.next_btn.clicked.connect(self.go_next)
        self.replay_btn.clicked.connect(self.replay)
        for b in (self.prev_btn, self.next_btn):
            b.setStyleSheet("QPushButton { padding: 6px 18px; font-size: 15px; }")
        self.speed = QComboBox()
        speeds = ((("1x 原速", "1x normal"), 1.0), (("0.75x", "0.75x"), 0.75), (("0.5x 慢放", "0.5x slow"), 0.5))
        for _, v in speeds:
            self.speed.addItem("", v)
        on_change(lambda: [self.speed.setItemText(i, tr(*names)) for i, (names, _) in enumerate(speeds)])
        label(self.speed, "播放速度", "Playback speed", "setToolTip")
        crow = QHBoxLayout()
        crow.addWidget(self.prev_btn)
        crow.addWidget(self.next_btn)
        crow.addStretch(1)
        crow.addWidget(self.replay_btn)
        crow.addWidget(label(QLabel(), "速度", "Speed"))
        crow.addWidget(self.speed)
        self.status = hint(QLabel(), "选一个句子开始。用 ← / → 键也可以切换单词。",
                           "Pick a sentence to start. The ← / → keys also move between words.")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color: #999; padding: 2px 4px;")
        left = QVBoxLayout()
        left.addWidget(self.view, 1)
        left.addWidget(self.strip)
        left.addWidget(self.meaning)
        left.addLayout(crow)
        left.addWidget(self.status)

        # right: sentences + current word + practice
        self.list = QListWidget()
        self.list.setStyleSheet("QListWidget { font-size: 14px; } QListWidget::item { padding: 3px; }")
        self.list.currentItemChanged.connect(self._picked)
        self.word = QLabel("—")
        self.word.setStyleSheet("font-size: 40px; font-weight: bold;")
        self.check = QLabel("")
        self.check.setWordWrap(True)
        self.check.setTextFormat(Qt.RichText)
        self.practice = hint(QLabel(), PRACTICE_HINT[0], PRACTICE_HINT[1])
        self.practice.setWordWrap(True)
        self.practice.setTextFormat(Qt.RichText)
        self.practice.setStyleSheet("font-size: 15px; padding: 6px; background: #1d2026;")
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setStyleSheet("color: #888; font-size: 11px;")
        link = ("<a style='color:#7aa7ff' href='https://signdata.cc.gatech.edu/view/datasets/"
                "popsign_v1_0/'>PopSign ASL v1.0</a>")
        credit = label(QLabel(), f"示范视频：{link}（Georgia Tech，CC BY 4.0）",
                       f"Demonstrations: {link} (Georgia Tech, CC BY 4.0)")
        credit.setOpenExternalLinks(True)
        credit.setStyleSheet("color: #888; font-size: 11px;")
        right = QVBoxLayout()
        right.addWidget(label(QLabel(), "例句（ASL 语序：时间放前面，疑问词放最后）",
                              "Example sentences (ASL order: time first, question word last)"))
        legend = QLabel()
        on_change(lambda: legend.setText(
            tr("灯的动作：", "Light:    ") + "　".join(f"{a[0]} {tr(a[1], a[2])}" for a in ACTIONS.values())
            + tr("\n询问：　　", "\nAsks:     ") + "　".join(f"{q[0]} {tr(q[1], q[2])}" for q in QUERIES.values())))
        legend.setStyleSheet("color: #aaa;")
        right.addWidget(legend)
        right.addWidget(self.list, 3)
        right.addWidget(label(QLabel(), "当前单词", "Current word"))
        right.addWidget(self.word)
        right.addWidget(self.check)
        right.addWidget(label(QLabel(), "你的练习", "Your practice"))
        right.addWidget(self.practice)
        right.addWidget(self.info)
        right.addStretch(1)
        right.addWidget(credit)

        split = QSplitter()
        lw, rw = QWidget(), QWidget()
        lw.setLayout(left)
        rw.setLayout(right)
        split.addWidget(lw)
        split.addWidget(rw)
        split.setSizes([760, 520])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split)

        self.si, self.wi = -1, 0
        self.ready: set[str] = set()
        self.check_info = None
        self.rows: dict[int, int] = {}      # sentence index -> list row
        on_change(self._retranslate)

    def _retranslate(self):
        """(Re)build the sentence list in the current language; redraw the current sentence."""
        self.view.placeholder = tr("在右边选一个句子", "Pick a sentence on the right") if self.si < 0 \
            else self.view.placeholder
        self.list.blockSignals(True)
        self.list.clear()
        self.rows.clear()
        cat = None
        for i, (c, words, zh, action) in enumerate(SENTENCES):
            if c != cat:
                cat = c
                head = QListWidgetItem(category(c))
                head.setFlags(Qt.NoItemFlags)
                head.setForeground(QColor(120, 160, 230))
                f = font(12, bold=True)
                head.setFont(f)
                self.list.addItem(head)
            icon = action_icon(action) or "　 "        # keep the gloss columns aligned
            item = QListWidgetItem(f" {icon} {' '.join(gloss(w) for w in words)}    {meaning(words, zh)}")
            if action:
                item.setToolTip(tag_tooltip(action))
            item.setData(Qt.UserRole, i)
            self.rows[i] = self.list.count()
            self.list.addItem(item)
        if self.si >= 0:
            self.list.setCurrentRow(self.rows[self.si])
        self.list.blockSignals(False)
        if self.si >= 0:
            self.show_sentence(self.si, self.wi, self.ready)
            self.show_check(self.check_info)

    def _picked(self, item, _prev=None):
        if item is not None and item.data(Qt.UserRole) is not None:
            i = int(item.data(Qt.UserRole))
            if i != self.si:
                self.select.emit(i, 0)

    def go_prev(self):
        if self.si < 0:
            return
        if self.wi > 0:
            self.select.emit(self.si, self.wi - 1)
        elif self.si > 0:
            self.select.emit(self.si - 1, len(SENTENCES[self.si - 1][1]) - 1)

    def go_next(self):
        if self.si < 0:
            self.select.emit(0, 0)
        elif self.wi + 1 < len(SENTENCES[self.si][1]):
            self.select.emit(self.si, self.wi + 1)
        elif self.si + 1 < len(SENTENCES):
            self.select.emit(self.si + 1, 0)

    def show_sentence(self, si: int, wi: int, ready: set[str]):
        """Highlight word wi of sentence si; words not loaded yet are dimmed."""
        self.si, self.wi, self.ready = si, wi, ready
        _, words, zh, action = SENTENCES[si]
        zh = meaning(words, zh)
        row = self.rows[si]
        if self.list.currentRow() != row:
            self.list.blockSignals(True)
            self.list.setCurrentRow(row)
            self.list.blockSignals(False)
        parts = []
        for j, w in enumerate(words):
            if j == wi:
                style = "color:#ffffff; background-color:#3d6fb4;"
            elif w in ready:
                style = "color:#d8d8de;"
            else:
                style = "color:#6c7078;"
            parts.append(f"<a href='{j}' style='text-decoration:none; {style}'>&nbsp;{gloss(w)}&nbsp;</a>")
        self.strip.setText("&nbsp;&nbsp;".join(parts))
        if action:
            color = {"on": "#f2c94c", "up": "#f2c94c", "time": "#7fc8a9", "place": "#e58f8f",
                     "weather": "#7fb6e6"}.get(action, "#8fa3c8")
            self.meaning.setText(f"{zh}　　<span style='color:{color}; font-weight:bold'>"
                                 f"{action_text(action)}</span>")
        else:
            self.meaning.setText(zh)
        self.word.setText(gloss(words[wi]))
        self.prev_btn.setEnabled(si > 0 or wi > 0)
        self.next_btn.setEnabled(wi + 1 < len(words) or si + 1 < len(SENTENCES))
        self.view.caption, self.view.caption_dim = gloss(words[wi]), False

    def show_check(self, info: dict | None):
        self.check_info = info
        if info is None:
            self.check.setText("")
            self.info.setText("")
            return
        if info.get("offline"):
            self.check.setText("<span style='color:#e6a23c'>" + tr("服务器连不上：只播放视频，没有骨骼。",
                               "Server unreachable: video only, no skeleton.") + "</span>")
        else:
            got = [r for r in info["stream"] if r.get("word")] or ([info["whole"]] if info["whole"].get("word") else [])
            best = max(got, key=lambda r: r.get("prob", 0)) if got else None
            ok = info.get("correct")
            text = f"{best['label']} {best['prob']:.0%}" if best else tr("没有结果", "no result")
            self.check.setText(tr("服务器识别这段示范：", "The server reads this demonstration as: ")
                               + f"<b style='color:{'#5c5' if ok else '#e66'}'>{text} {'✓' if ok else '✗'}</b>"
                               + ("" if ok else "<br><span style='color:#999'>" + tr(
                                   "换了几个人都没认对，仅供参考", "Wrong for every signer tried; for reference only")
                                  + "</span>"))
        self.info.setText(tr("示范者 ", "Signer ") + f"{info['signer']} · {info['split']} · {info['clip']['name'].split('/')[-1]}"
                          + (tr(" · 本地缓存", " · local copy") if info.get("local") else ""))


# --------------------------------------------------------------------------------------
# Drawing helpers
# --------------------------------------------------------------------------------------

def font(size: int, bold: bool = False, italic: bool = False) -> QFont:
    f = QFont()
    f.setPointSize(size)
    f.setBold(bold)
    f.setItalic(italic)
    return f


def round_pen(color: QColor, width: float) -> QPen:
    pen = QPen(color, width)
    pen.setCapStyle(Qt.RoundCap)
    return pen


def _finite(p: np.ndarray) -> bool:
    return bool(np.all(np.isfinite(p)))


def draw_lines(qp: QPainter, pts: np.ndarray, conns, to_xy, pen: QPen):
    qp.setPen(pen)
    for a, b in conns:
        if _finite(pts[a, :2]) and _finite(pts[b, :2]):
            qp.drawLine(to_xy(pts[a]), to_xy(pts[b]))


def draw_dots(qp: QPainter, pts: np.ndarray, to_xy, color: QColor, r: float):
    qp.setPen(Qt.NoPen)
    qp.setBrush(QBrush(color))
    for p in pts:
        if _finite(p[:2]):
            qp.drawEllipse(to_xy(p), r, r)


class SkeletonView(QWidget):
    """Whole-body 2-D view in camera coordinates."""

    def __init__(self):
        super().__init__()
        self.frame: np.ndarray | None = None
        self.last_update = 0.0
        self.aspect = 4 / 3
        self.mirror = True
        self.show_face = True
        self.caption = ""            # big text at the bottom (current word)
        self.caption_dim = False
        self.seg = NO_SEG            # (state, height, enter, exit) of the shown frame
        self.show_seg = True
        self.image: QImage | None = None   # test mode: the video frame behind the skeleton
        on_change(lambda: setattr(self, "placeholder", tr("等待数据…", "Waiting for data…")))
        self.flash_text, self.flash_color, self.flash_until = "", C_TEXT, 0.0
        self.setMinimumSize(480, 360)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_frame(self, lm: np.ndarray, seg=NO_SEG, image: QImage | None = None):
        self.image = image
        state, prev = int(seg[0]), int(self.seg[0])
        if prev in (1, 2) and state == 0:
            self.flash(tr("手已放下 → 识别这个手势", "Hands down → recognising this sign"), C_REST, 1.2)
        self.frame, self.seg = lm, tuple(float(v) for v in seg)
        self.last_update = time.time()
        self.update()

    def flash(self, text: str, color: QColor, seconds: float = 2.0):
        self.flash_text, self.flash_color, self.flash_until = text, color, time.time() + seconds
        self.update()

    def _rect(self) -> QRectF:
        w, h = self.width() - 20, self.height() - 20
        if w / h > self.aspect:
            rw, rh = h * self.aspect, h
        else:
            rw, rh = w, w / self.aspect
        return QRectF((self.width() - rw) / 2, (self.height() - rh) / 2, rw, rh)

    def paintEvent(self, _):
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        qp.fillRect(self.rect(), C_BG)
        r = self._rect()
        if self.image is not None:
            qp.save()
            if self.mirror:
                qp.translate(r.left() + r.right(), 0)
                qp.scale(-1, 1)
            qp.drawImage(r, self.image)
            qp.restore()
            qp.fillRect(r, QColor(0, 0, 0, 90))      # dim it so the skeleton stands out
        qp.setPen(QPen(C_GRID, 1))
        qp.setBrush(Qt.NoBrush)
        qp.drawRect(r)

        def to_xy(p):
            x = 1.0 - p[0] if self.mirror else p[0]
            return QPointF(r.left() + x * r.width(), r.top() + p[1] * r.height())

        lm = self.frame
        idle = time.time() - self.last_update > IDLE_AFTER and self.image is None
        if self.image is not None:
            qp.setClipRect(r)       # keypoints guessed outside the video stay outside
        if lm is not None:
            qp.setOpacity(0.35 if idle else 1.0)
            if self.show_face:
                face = lm[S.FACE]
                draw_lines(qp, face, S.FACE_LINES, to_xy, QPen(C_FACE, 1.2))
            pose = lm[S.POSE]
            draw_lines(qp, pose, S.POSE_UPPER, to_xy, round_pen(C_POSE, 3))
            draw_dots(qp, pose[11:25], to_xy, C_POSE, 3.5)
            for part, color in ((S.LEFT_HAND, C_LEFT), (S.RIGHT_HAND, C_RIGHT)):
                hand = lm[part]
                if _finite(hand[0, :2]):
                    draw_lines(qp, hand, S.HAND, to_xy, round_pen(color, 2.5))
                    draw_dots(qp, hand, to_xy, color.lighter(130), 3.0)
            qp.setOpacity(1.0)
            if self.show_seg and not idle:
                self._draw_segmenter(qp, r, lm, to_xy)
        qp.setClipping(False)

        if self.flash_text and time.time() < self.flash_until:
            qp.setFont(font(18, bold=True))
            band = QRectF(r.left(), r.top() + 56, r.width(), 34)
            qp.setPen(Qt.NoPen)
            qp.setBrush(QColor(0, 0, 0, 150))
            w = qp.fontMetrics().horizontalAdvance(self.flash_text) + 30
            qp.drawRoundedRect(QRectF(band.center().x() - w / 2, band.top(), w, band.height()), 8, 8)
            qp.setPen(self.flash_color)
            qp.drawText(band, Qt.AlignCenter, self.flash_text)

        if idle:
            qp.setPen(C_DIM)
            qp.setFont(font(16))
            qp.drawText(r, Qt.AlignCenter, self.placeholder if lm is None else tr("（没有新数据）", "(no new data)"))

        if self.caption:
            qp.setFont(font(34, bold=True, italic=self.caption_dim))
            band = QRectF(r.left(), r.bottom() - 70, r.width(), 60)
            qp.setPen(C_DIM if self.caption_dim else C_TEXT)
            qp.drawText(band, Qt.AlignCenter, self.caption)
        qp.end()


    def _draw_segmenter(self, qp: QPainter, r: QRectF, lm: np.ndarray, to_xy):
        """Start / put-down lines at the server's wrist-height thresholds, the higher wrist,
        a height meter and the segmenter state."""
        state, height, enter, exit_ = self.seg
        if state < 0:
            return
        pose = lm[S.POSE]
        with np.errstate(invalid="ignore"):
            sh = float(np.nanmean(pose[[11, 12], 1])) if np.isfinite(pose[[11, 12], 1]).any() else float("nan")
            hip = float(np.nanmean(pose[[23, 24], 1])) if np.isfinite(pose[[23, 24], 1]).any() else float("nan")
        names, color = SEG_STYLE.get(int(state), (("", ""), C_DIM))
        text = tr(*names)

        if np.isfinite(sh) and np.isfinite(hip):
            for thr, label, c in ((enter, tr("开始线：手腕高过它 = 开始比划", "Start line: wrist above it = signing"), C_SIGN),
                                  (exit_, tr("放下线：手腕低于它 = 手放下", "Put-down line: wrist below it = hands down"), C_END)):
                y = r.top() + (hip - thr * (hip - sh)) * r.height()
                if not r.top() <= y <= r.bottom():
                    continue
                pen = QPen(c, 1.5, Qt.DashLine)
                qp.setPen(pen)
                qp.drawLine(QPointF(r.left(), y), QPointF(r.right() - 40, y))
                qp.setFont(font(10))
                qp.drawText(QRectF(r.left() + 6, y - 16, r.width() - 50, 14), Qt.AlignLeft, label)
            wrists = pose[[15, 16]]
            if np.isfinite(wrists[:, 1]).any():
                w = wrists[int(np.nanargmin(wrists[:, 1]))]
                if _finite(w[:2]):
                    qp.setPen(QPen(color, 3))
                    qp.setBrush(Qt.NoBrush)
                    qp.drawEllipse(to_xy(w), 11, 11)

        # height meter on the right: -0.2 (below the hips) .. 1.4 (above the shoulders)
        lo, hi = -0.2, 1.4
        bar = QRectF(r.right() - 30, r.top() + 50, 14, r.height() - 140)
        def at(v):
            return bar.bottom() - (min(max(v, lo), hi) - lo) / (hi - lo) * bar.height()
        qp.setPen(Qt.NoPen)
        qp.setBrush(QColor(50, 54, 62))
        qp.drawRoundedRect(bar, 5, 5)
        if np.isfinite(height):
            qp.setBrush(color)
            qp.drawRoundedRect(QRectF(bar.left(), at(height), bar.width(), bar.bottom() - at(height)), 5, 5)
        for thr, c in ((enter, C_SIGN), (exit_, C_END)):
            qp.setPen(QPen(c, 2))
            qp.drawLine(QPointF(bar.left() - 5, at(thr)), QPointF(bar.right() + 5, at(thr)))
        qp.setPen(C_DIM)
        qp.setFont(font(9))
        for v, name in ((1.0, tr("肩", "Sh")), (0.0, tr("臀", "Hip"))):
            qp.drawText(QPointF(bar.left() - 16, at(v) + 4), name)

        # state label, top left
        qp.setFont(font(15, bold=True))
        tw = qp.fontMetrics().horizontalAdvance(text) + 34
        pill = QRectF(r.left() + 10, r.top() + 10, tw, 30)
        qp.setPen(Qt.NoPen)
        qp.setBrush(QColor(0, 0, 0, 150))
        qp.drawRoundedRect(pill, 15, 15)
        qp.setBrush(color)
        qp.drawEllipse(QPointF(pill.left() + 15, pill.center().y()), 6, 6)
        qp.setPen(color)
        qp.drawText(pill.adjusted(26, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, text)
        if enter > DEFAULT_ENTER + 1e-3:
            qp.setFont(font(10))
            qp.setPen(C_DIM)
            qp.drawText(QPointF(pill.right() + 10, pill.center().y() + 4),
                        tr("手放得比较高（坐着/桌面），切分线已自动调高",
                           "Hands rest high (sitting / desk): lines raised automatically"))


class HandView(QWidget):
    """One hand in 3-D (MediaPipe z), drag to rotate, double-click to reset."""

    def __init__(self, title: tuple[str, str], color: QColor):     # title: (Chinese, English)
        super().__init__()
        self.title, self.color = title, color
        self.pts: np.ndarray | None = None
        self.seen = 0.0
        self.yaw, self.pitch = 0.0, 0.0
        self.aspect = 4 / 3
        self.mirror = True
        self._scale = None
        self._drag = None
        self.setMinimumSize(220, 220)

    def set_points(self, pts: np.ndarray):
        if _finite(pts):
            self.pts = pts.copy()
            self.seen = time.time()
        self.update()

    def mousePressEvent(self, e):
        self._drag = (e.position(), self.yaw, self.pitch)

    def mouseMoveEvent(self, e):
        if self._drag:
            p0, yaw, pitch = self._drag
            d = e.position() - p0
            self.yaw = yaw + d.x() * 0.01
            self.pitch = max(-1.5, min(1.5, pitch + d.y() * 0.01))
            self.update()

    def mouseReleaseEvent(self, _):
        self._drag = None

    def mouseDoubleClickEvent(self, _):
        self.yaw = self.pitch = 0.0
        self.update()

    def paintEvent(self, _):
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        qp.fillRect(self.rect(), C_BG)
        qp.setPen(self.color)
        qp.setFont(font(12, bold=True))
        qp.drawText(QRectF(8, 4, self.width() - 16, 20), Qt.AlignLeft, tr(*self.title))
        fresh = self.pts is not None and time.time() - self.seen < 0.5
        if self.pts is None or not fresh:
            qp.setPen(C_DIM)
            qp.setFont(font(11))
            qp.drawText(self.rect(), Qt.AlignCenter, tr("未检测到", "Not detected"))
            if self.pts is None:
                qp.end()
                return
            qp.setOpacity(0.25)

        # isotropic 3-D coordinates: x scaled by the image aspect, z has x's scale
        p = self.pts.astype(np.float64).copy()
        p[:, 0] *= self.aspect
        p[:, 2] *= self.aspect
        if self.mirror:
            p[:, 0] = -p[:, 0]
        p -= p.mean(axis=0)
        cy, sy, cp, sp = math.cos(self.yaw), math.sin(self.yaw), math.cos(self.pitch), math.sin(self.pitch)
        x = p[:, 0] * cy + p[:, 2] * sy
        z = -p[:, 0] * sy + p[:, 2] * cy
        y = p[:, 1] * cp - z * sp
        z = p[:, 1] * sp + z * cp
        radius = max(float(np.max(np.hypot(x, y))), 1e-6)
        self._scale = radius if self._scale is None else 0.85 * self._scale + 0.15 * radius
        s = (min(self.width(), self.height() - 24) * 0.42) / self._scale
        cx, cy0 = self.width() / 2, 24 + (self.height() - 24) / 2
        xy = [QPointF(cx + x[i] * s, cy0 + y[i] * s) for i in range(21)]
        zn = (z - z.min()) / max(float(np.ptp(z)), 1e-6)       # 0 = nearest to the camera

        for a, b in sorted(S.HAND, key=lambda c: -(z[c[0]] + z[c[1]])):   # far bones first
            shade = 1.0 - 0.55 * (zn[a] + zn[b]) / 2
            c = QColor(self.color)
            c.setRgbF(c.redF() * shade, c.greenF() * shade, c.blueF() * shade)
            qp.setPen(round_pen(c, 2 + 3 * shade))
            qp.drawLine(xy[a], xy[b])
        qp.setPen(Qt.NoPen)
        for i in np.argsort(-z):
            shade = 1.0 - 0.55 * zn[i]
            qp.setBrush(QColor(255, 255, 255) if i in S.FINGERTIPS else self.color.lighter(140))
            rr = (2.5 + 3 * shade) * (1.3 if i in S.FINGERTIPS else 1.0)
            qp.drawEllipse(xy[i], rr, rr)
        qp.setOpacity(1.0)
        qp.setPen(C_DIM)
        qp.setFont(font(9))
        qp.drawText(QRectF(8, self.height() - 18, self.width() - 16, 16), Qt.AlignRight,
                    tr("拖动旋转 · 双击复位", "Drag: rotate · Dbl-click: reset"))
        qp.end()


class TopBars(QWidget):
    """Top-k candidates as horizontal bars."""

    def __init__(self):
        super().__init__()
        self.items: list[tuple[str, float]] = []
        self.setMinimumHeight(5 * 24 + 6)

    def set_items(self, items):
        self.items = items[:5]
        self.update()

    def paintEvent(self, _):
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        qp.setFont(font(12))
        w = self.width()
        for i, (label, p) in enumerate(self.items):
            y = 3 + i * 24
            qp.setPen(Qt.NoPen)
            qp.setBrush(QColor(60, 64, 72))
            qp.drawRoundedRect(QRectF(0, y, w, 20), 4, 4)
            qp.setBrush(QColor(70, 160, 110) if i == 0 else QColor(90, 100, 120))
            qp.drawRoundedRect(QRectF(0, y, max(4.0, w * p), 20), 4, 4)
            qp.setPen(C_TEXT)
            qp.drawText(QRectF(8, y, w - 16, 20), Qt.AlignVCenter | Qt.AlignLeft, label)
            qp.drawText(QRectF(8, y, w - 16, 20), Qt.AlignVCenter | Qt.AlignRight, f"{p:.0%}")
        qp.end()


# --------------------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------------------

class MainWindow(QMainWindow):
    reset_done = Signal(object)          # /home/reset reply, or an error message

    def __init__(self, server: str | None):
        super().__init__()
        label(self, "ASL 服务器监视器", "ASL Server Monitor", "setWindowTitle")
        self.resize(1280, 800)
        self.settings = QSettings("CU_AIoT", "asl-monitor")
        server = server or self.settings.value("server", DEFAULT_SERVER)

        # top bar
        self.url = QLineEdit(server)
        self.connect_btn = label(QPushButton(), "连接", "Connect")
        self.connect_btn.clicked.connect(self.reconnect)
        self.url.returnPressed.connect(self.reconnect)
        self.conn_label = hint(QLabel(), "未连接", "Not connected")
        self.aspect = QComboBox()
        self.aspect.addItems(["4:3", "16:9", "9:16", "3:4"])
        self.aspect.currentTextChanged.connect(self._set_aspect)
        self.mirror = label(QCheckBox(), "镜像显示", "Mirror")
        self.mirror.setChecked(True)
        self.mirror.toggled.connect(self._set_mirror)
        self.face = label(QCheckBox(), "显示脸部", "Face")
        self.face.setChecked(True)
        self.face.toggled.connect(self._set_show_face)
        self.segcheck = label(QCheckBox(), "显示切分线", "Split lines")
        self.segcheck.setChecked(True)
        self.segcheck.toggled.connect(self._set_show_seg)
        top = QHBoxLayout()
        top.addWidget(label(QLabel(), "服务器", "Server"))
        top.addWidget(self.url, 1)
        top.addWidget(self.connect_btn)
        top.addWidget(self.conn_label, 1)
        top.addWidget(label(QLabel(), "画面比例", "Aspect"))   # itemAt(4): hidden in test mode
        top.addWidget(self.aspect)
        top.addWidget(self.mirror)
        top.addWidget(self.face)
        top.addWidget(self.segcheck)
        top.addSpacing(12)
        self.mode_live = label(QPushButton(), "实时监视", "Live")
        self.mode_test = label(QPushButton(), "PopSign 测试", "PopSign test")
        self.mode_teach = label(QPushButton(), "教学", "Teaching")
        for btn in (self.mode_live, self.mode_test, self.mode_teach):
            btn.setCheckable(True)
            btn.setStyleSheet("QPushButton { padding: 4px 12px; } "
                              "QPushButton:checked { background: #3d6fb4; color: white; font-weight: bold; }")
            top.addWidget(btn)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_group.addButton(self.mode_live, 0)
        self.mode_group.addButton(self.mode_test, 1)
        self.mode_group.addButton(self.mode_teach, 2)
        self.mode_live.setChecked(True)
        self.mode_group.idToggled.connect(lambda i, on: on and self._set_mode(i))
        self.aspect_label = top.itemAt(4).widget()
        self.lang = QComboBox()                  # UI language (English for demos)
        for code, name in LANGS.items():
            self.lang.addItem(name, code)
        self.lang.setCurrentIndex(max(0, self.lang.findData(i18n.LANG)))
        self.lang.currentIndexChanged.connect(lambda _: self._set_lang(self.lang.currentData()))
        top.addSpacing(12)
        top.addWidget(self.lang)

        # left: body view + caption strip
        self.view = SkeletonView()
        self.caption = QLabel("")
        self.caption.setWordWrap(True)
        self.caption.setTextFormat(Qt.RichText)
        self.caption.setStyleSheet("font-size: 20px; padding: 6px; background: #1d2026; color: #eee;")
        self.caption.setMinimumHeight(48)
        # the sentence the server is building (words so far -> English) + reset
        self.sentence = QLabel("")
        self.sentence.setWordWrap(True)
        self.sentence.setTextFormat(Qt.RichText)
        self.sentence.setStyleSheet("font-size: 18px; padding: 6px; background: #1a2430; color: #eee;")
        self.sentence.setMinimumHeight(40)
        self.reset_btn = label(QPushButton(), "重置句子 (⌘R)", "Reset sentence (⌘R)")
        label(self.reset_btn, "比错了：丢掉这句已经认出的词，下一个手势重新开始一句",
              "Signed wrong: drop the words of this sentence; the next sign starts a new one", "setToolTip")
        self.reset_btn.setStyleSheet("QPushButton { padding: 6px 14px; font-size: 14px; }")
        self.reset_btn.clicked.connect(self._reset_sentence)
        QShortcut(QKeySequence("Ctrl+R"), self, activated=lambda: self.mode == 0 and self._reset_sentence())
        self.reset_done.connect(self._reset_finished)
        self.esp_label = QLabel("")             # is the ESP32 (lamp + OLED) polling?
        self.esp_label.setTextFormat(Qt.RichText)
        self.esp_label.setStyleSheet("font-size: 12px; padding: 0 4px;")
        srow = QHBoxLayout()
        srow.addWidget(self.sentence, 1)
        srow.addWidget(self.esp_label)
        srow.addWidget(self.reset_btn)
        self.home_state: dict = {}
        left = QVBoxLayout()
        left.addWidget(self.view, 1)
        left.addWidget(self.caption)
        left.addLayout(srow)

        # right: hands, result, history
        self.left_hand = HandView(("左手（打手语者）", "Left hand (signer's)"), C_LEFT)
        self.right_hand = HandView(("右手（打手语者）", "Right hand (signer's)"), C_RIGHT)
        hands = QHBoxLayout()
        hands.addWidget(self.left_hand)
        hands.addWidget(self.right_hand)
        self.word = QLabel("—")
        self.word.setStyleSheet("font-size: 40px; font-weight: bold;")
        self.detail = QLabel("")
        self.detail.setStyleSheet("color: #999;")
        self.bars = TopBars()
        self.history = QListWidget()
        clear = label(QPushButton(), "清空字幕和历史", "Clear subtitles and history")
        clear.clicked.connect(self._clear)
        right = QVBoxLayout()
        right.addLayout(hands, 3)
        right.addWidget(label(QLabel(), "识别结果", "Result"))
        right.addWidget(self.word)
        right.addWidget(self.detail)
        right.addWidget(self.bars)
        right.addWidget(label(QLabel(), "历史", "History"))
        right.addWidget(self.history, 2)
        right.addWidget(clear)

        split = QSplitter()
        lw, rw = QWidget(), QWidget()
        lw.setLayout(left)
        rw.setLayout(right)
        split.addWidget(lw)
        split.addWidget(rw)
        split.setSizes([800, 480])
        self.test_page = TestPage()
        self.test_page.play.connect(self._start_test)
        self.test_page.replay.connect(self._replay_test)
        self.stack = QStackedWidget()
        self.stack.addWidget(split)
        self.stack.addWidget(self.test_page)
        self.teach_page = TeachPage()
        self.teach_page.select.connect(self._teach_select)
        self.teach_page.replay.connect(self._teach_restart)
        self.teach_page.speed.currentIndexChanged.connect(lambda _: self._teach_restart())
        self.stack.addWidget(self.teach_page)
        for key, slot in ((Qt.Key_Left, self.teach_page.go_prev), (Qt.Key_Right, self.teach_page.go_next)):
            sc = QShortcut(QKeySequence(key), self)
            sc.activated.connect(lambda slot=slot: self.mode == 2 and slot())
        root = QVBoxLayout()
        root.addLayout(top)
        root.addWidget(self.stack, 1)
        central = QWidget()
        central.setLayout(root)
        self.setCentralWidget(central)

        # playback state
        self.queue: deque = deque()          # (clip, ts, landmarks, seg, arrival wall time)
        self.cur_clip, self.cur_ts, self.due = -1, 0.0, 0.0
        self.clip_t0: dict[int, float] = {}  # first timestamp seen per clip
        self.clip_wall: dict[int, float] = {}  # wall time that first frame arrived
        self.pending: list[tuple[float, dict]] = []   # results waiting for their frames
        self.words: list[tuple[str, bool]] = []
        self.partial: dict = {}
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(15)

        # test / teaching mode
        self.mode = 0                         # 0 live, 1 test, 2 teach
        self.teach_cache: OrderedDict = OrderedDict()   # word -> demonstration (TeachWorker result)
        self.teach_jobs: list[str] = []        # words waiting to be loaded, in order
        self.teach_worker: TeachWorker | None = None
        self.teach_loading: str | None = None
        self.teach_play: dict | None = None
        self.teach_failed: dict[str, str] = {}
        self.test_worker: TestWorker | None = None
        self.test_play: dict | None = None    # clip being played back
        self.last_test: dict | None = None
        self.hidden_clips: set[int] = set()   # test clips: not shown as live data
        self.last_signer: str | None = None
        self.vocab_loaded = False

        self.worker: FeedWorker | None = None
        self._set_aspect(self.aspect.currentText())
        self.reconnect()
        saved = self.settings.value("mode", "live")
        if saved == "test":
            self.mode_test.setChecked(True)
        elif saved == "teach":
            self.mode_teach.setChecked(True)

    # --- connection -------------------------------------------------------------------
    def reconnect(self):
        if self.worker:
            self.worker.stop()
            self.worker.wait(2000)
        server = self.url.text().strip() or DEFAULT_SERVER
        if "://" not in server:
            server = "http://" + server
        self.url.setText(server)
        self.settings.setValue("server", server)
        self.queue.clear()
        self.cur_clip = -1
        self.conn_label.setText(tr("连接中…", "Connecting…"))
        self.worker = FeedWorker(server)
        self.worker.frames.connect(self._on_frames)
        self.worker.results.connect(self._on_results)
        self.worker.partial.connect(self._on_partial)
        self.worker.home.connect(self._on_home)
        self.worker.status.connect(self._on_status)
        self.worker.start()

    def _on_status(self, ok: bool, msg: str):
        self.conn_label.setText(msg)
        self.conn_label.setStyleSheet(f"color: {'#5c5' if ok else '#e66'};")

    # --- data in ------------------------------------------------------------------------
    def _on_frames(self, clip, ts, lm, seg):
        if self.mode != 0:          # live view hidden: don't queue
            return
        now = time.time()
        for c, t, f, sg in zip(clip.tolist(), ts.tolist(), lm, seg):
            if c in self.hidden_clips:
                continue
            self.clip_t0.setdefault(c, t)
            self.clip_wall.setdefault(c, now)
            self.queue.append((c, t, f, sg, now))
        while len(self.queue) > MAX_QUEUE:
            self.queue.popleft()

    def _on_results(self, results: list, initial: bool):
        results = [r for r in results if r.get("clip") not in self.hidden_clips
                   and r.get("device") not in HIDDEN_DEVICES]
        if initial:   # results from before we connected: history list only
            for r in results:
                self._add_history(r)
            return
        if self.mode != 0:          # keep the live history up to date, nothing else
            for r in results:
                self._add_history(r)
                if self.mode == 2:
                    self._teach_practice(r)
            return
        now = time.time()
        for r in results:
            self.pending.append((now, r))

    def _on_partial(self, partial: dict):
        self.partial = {d: p for d, p in partial.items() if d not in HIDDEN_DEVICES}

    # --- the sentence in progress ---------------------------------------------------------
    def _on_home(self, state: dict):
        self.home_state = state
        self._show_sentence()

    def _show_sentence(self):
        st = self.home_state
        if not st:
            self.sentence.setText("")
            return
        pending = {d: w for d, w in (st.get("pending") or {}).items() if d not in HIDDEN_DEVICES}
        done = [x for x in st.get("sentences", []) if x.get("device") not in HIDDEN_DEVICES]
        esp = st.get("esp32") or []
        online = any(e.get("online") for e in esp)
        self.esp_label.setText(f"<span style='color:{'#5c5' if online else '#777'}'>●</span> ESP32")
        self.esp_label.setToolTip(tr("ESP32 在线（每 0.5 秒来取命令）", "ESP32 online (polls every 0.5 s)") if online
                                  else tr("ESP32 不在线", "ESP32 offline"))
        tail = ""
        if pending:
            dev, words = next(iter(pending.items()))
            preview = (st.get("preview") or {}).get(dev, "")
            self.sentence.setText(
                f"<span style='color:#9ab'>{tr('正在比：', 'Signing: ')}</span>"
                f"<b>{' '.join(gloss(w) for w in words)}</b>"
                + (f" → <span style='color:#ffd479'>{preview}</span>" if preview else "") + tail)
        elif done:
            last = done[-1]
            text = last.get("text")
            gl = " ".join(gloss(w) for w in (last.get("gloss") or last.get("words") or []))
            body = (f"<span style='color:#7fd3a0'>{text}</span>" if text
                    else f"<span style='color:#e88'>{tr('没看懂', 'Not understood')}</span>")
            self.sentence.setText(f"<span style='color:#9ab'>{tr('上一句：', 'Last sentence: ')}</span>{body}"
                                  f"<span style='color:#777'>&nbsp;&nbsp;{gl}</span>" + tail)
        else:
            self.sentence.setText(f"<span style='color:#777'>{tr('还没有句子', 'No sentence yet')}</span>" + tail)

    def _reset_sentence(self):
        url = self.url.text().rstrip("/") + "/home/reset"

        def work():
            try:
                req = urllib.request.Request(url, data=b"{}", method="POST",
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.reset_done.emit(json.loads(resp.read()))
            except (urllib.error.URLError, OSError, ValueError) as e:
                self.reset_done.emit(f"{getattr(e, 'reason', e)}")
        threading.Thread(target=work, daemon=True).start()

    def _reset_finished(self, res):
        if isinstance(res, str):
            self.view.flash(tr("重置失败：", "Reset failed: ") + res, QColor(230, 110, 110), 3.0)
            return
        self.words.clear()                       # the subtitles start over with the sentence
        self.caption.setText("")
        dropped = " ".join(gloss(w) for ws in (res.get("dropped") or {}).values() for w in ws)
        self.view.flash(tr("句子已重置，请重新比", "Sentence reset, sign again")
                        + (f"（{dropped}）" if dropped and i18n.LANG == "zh" else f" ({dropped})" if dropped else ""),
                        C_END, 2.5)
        self.home_state = {**self.home_state, "pending": {}}
        self._show_sentence()

    def _set_lang(self, lang: str):
        set_lang(lang)
        self.settings.setValue("lang", lang)
        self._show_sentence()
        for v in (self.view, self.left_hand, self.right_hand, self.test_page.view, self.teach_page.view):
            v.update()

    # --- playback -----------------------------------------------------------------------
    def _lag(self, clip: int, t: float, arrived: float, now: float) -> float:
        """How far behind its natural schedule a frame is. The schedule is the clip's own
        timing from when its first frame arrived, but never before the frame itself
        arrived: a whole uploaded sign replays at 1x, a live stream stays near real time."""
        target = max(arrived, self.clip_wall[clip] + (t - self.clip_t0[clip]))
        return now - target

    def _tick(self):
        now = time.time()
        if self.mode == 2:
            self._tick_teach(now)
            return
        if self.mode == 1:
            if self.test_play is not None:
                self._tick_test(now)
            elif now - self.test_page.view.last_update > IDLE_AFTER:
                self.test_page.view.update()
            return
        shown = None
        while self.queue:
            clip, t, f, sg, arrived = self.queue[0]
            lag = self._lag(clip, t, arrived, now)
            if lag > SKIP_LAG and len(self.queue) > 1:    # far behind (network stall): skip
                self.queue.popleft()
                self.cur_clip, self.cur_ts, self.due = clip, t, now
                continue
            speed = CATCHUP_SPEED if lag > CATCHUP_LAG else 1.0
            if clip != self.cur_clip:
                due = now                                   # new clip: start right away
            else:
                due = self.due + min(max(t - self.cur_ts, 0.0), MAX_STEP) / speed
            if now < due:
                break
            self.queue.popleft()
            if now - due > 0.25:                            # fell behind: resync clock
                due = now
            self.cur_clip, self.cur_ts, self.due = clip, t, due
            shown = (f, sg)
        if shown is not None:
            f, sg = shown
            self.view.set_frame(f, sg)
            self.left_hand.set_points(f[S.LEFT_HAND])
            self.right_hand.set_points(f[S.RIGHT_HAND])
        else:
            self.left_hand.update()
            self.right_hand.update()
            if now - self.view.last_update > IDLE_AFTER:
                self.view.update()

        # release results once their sign has been played back
        keep = []
        for arrived, r in self.pending:
            t0 = self.clip_t0.get(r.get("clip"))
            played = (t0 is None or self.cur_clip > r["clip"]
                      or (self.cur_clip == r["clip"] and self.cur_ts >= t0 + r.get("end_s", 0)))
            if played or now - arrived > RESULT_TIMEOUT:
                self._show_result(r)
            else:
                keep.append((arrived, r))
        self.pending = keep

        # live guess while a sign is in progress (only from /stream)
        if self.partial and not self.pending:
            p = max(self.partial.values(), key=lambda x: x.get("time", 0))
            self.view.caption, self.view.caption_dim = f"{p['label']}?", True

    def _show_result(self, r: dict):
        if r.get("kind") == "event":
            text, color = self._event_text(r)
            self.view.flash(text, color, 2.5)
            self._add_history(r)
            return
        label = r.get("label") or tr("（没有检测到手）", "(no hands found)")
        low = bool(r.get("low_confidence", True))
        self.word.setText(label + ("?" if low and r.get("word") else ""))
        self.word.setStyleSheet(f"font-size: 40px; font-weight: bold; color: {'#888' if low else '#eee'};")
        self.detail.setText(f"{r.get('prob', 0):.0%} · {r.get('device', '?')} · {r.get('kind', '')}"
                            f" · {r.get('start_s', 0):.1f}–{r.get('end_s', 0):.1f}s"
                            + (tr(" · 置信度低，可能不在词表里", " · low confidence, maybe not in the vocabulary")
                               if low and r.get("word") else ""))
        self.bars.set_items([(t["label"], t["prob"]) for t in r.get("top", [])])
        self.view.caption, self.view.caption_dim = label, low
        if r.get("word"):
            self.words.append((label, low))
            self.words = self.words[-30:]
            self.caption.setText("  ".join(
                f"<span style='color:#777'>{w}?</span>" if lo else w for w, lo in self.words))
        self._add_history(r)

    @staticmethod
    def _event_text(r: dict) -> tuple[str, QColor]:
        if r.get("event") == "stream_start":
            why = r.get("reason", "")
            return tr("新的一段：", "New stream: ") + tr(*STREAM_REASONS.get(why, (why, why))), C_REST
        return tr(*DROP_REASONS.get(r.get("why"), ("这一段不算手势，忽略", "Not a sign, ignored"))), C_DIM

    def _add_history(self, r: dict):
        stamp = time.strftime("%H:%M:%S", time.localtime(r.get("server_time", time.time())))
        if r.get("kind") == "event":
            text, color = self._event_text(r)
            item = QListWidgetItem(f"{stamp}  {r.get('device', '?'):<8} —— {text} ——")
            item.setForeground(color if r.get("event") == "stream_start" else QColor(110, 110, 110))
            self.history.insertItem(0, item)
            return
        label = r.get("label") or tr("（没有检测到手）", "(no hands found)")
        low = bool(r.get("low_confidence", True))
        item = QListWidgetItem(f"{stamp}  {r.get('device', '?'):<8} {label}  {r.get('prob', 0):.0%}")
        if low:
            item.setForeground(QColor(130, 130, 130))
        self.history.insertItem(0, item)
        while self.history.count() > 200:
            self.history.takeItem(self.history.count() - 1)

    # --- test mode ----------------------------------------------------------------------
    def _set_mode(self, mode: int):
        self.mode = mode
        self.settings.setValue("mode", ("live", "test", "teach")[mode])
        self.stack.setCurrentIndex(mode)
        self.aspect.setVisible(mode == 0)
        self.aspect_label.setVisible(mode == 0)
        self.segcheck.setVisible(mode != 2)     # the teaching view has no segmentation overlay
        if mode != 0:
            self.queue.clear()
            self.pending.clear()
        else:
            self.cur_clip = -1
        if mode != 1:
            self.test_play = None
        if mode == 1 and not self.vocab_loaded:
            self._load_vocab()
        if mode == 2 and self.teach_page.si < 0:
            self._teach_select(0, 0)

    def _load_vocab(self):
        page = self.test_page
        try:
            with urllib.request.urlopen(self.url.text().rstrip("/") + "/vocab", timeout=5) as r:
                words = json.loads(r.read())["words"]
        except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
            page.set_busy(False, tr(f"读取词表失败（{getattr(e, 'reason', e)}）。检查服务器地址后，再切换一次模式。",
                                    f"Could not read the vocabulary ({getattr(e, 'reason', e)}). "
                                    "Check the server address, then switch modes again."))
            return
        words.sort(key=lambda w: w["label"].lower())
        page.set_words(words)
        self.vocab_loaded = True

    def _start_test(self, word: str, split: str):
        if self.test_worker is not None and self.test_worker.isRunning():
            return
        page = self.test_page
        self.test_play = None
        page.set_busy(True, f"{word}{tr('：准备中…', ': preparing…')}")
        w = TestWorker(self.url.text(), word, split, self.last_signer)
        w.progress.connect(lambda m: page.set_busy(True, f"{word}{tr('：', ': ')}{m}"))
        w.clip_started.connect(self.hidden_clips.add)
        w.done.connect(self._test_ready)
        w.failed.connect(lambda m: page.set_busy(False, tr("失败：", "Failed: ") + m))
        self.test_worker = w
        w.start()

    def _test_ready(self, info: dict, replay: bool = False):
        self.last_signer = info["signer"]
        self.last_test = info
        page = self.test_page
        page.set_busy(True, tr(f"{info['word']}：播放中（签名者 {info['signer']}，{len(info['frames'])} 帧）…",
                               f"{info['word']}: playing (signer {info['signer']}, {len(info['frames'])} frames)…"))
        page.view.aspect = info["aspect"]
        page.show_playing(info)
        self.test_play = {**info, "start": time.time(), "i": -1, "replay": replay}

    def _replay_test(self):
        if self.last_test is not None and self.test_play is None:
            self._test_ready(self.last_test, replay=True)

    def _tick_test(self, now: float):
        tp = self.test_play
        el = now - tp["start"]
        frames = tp["frames"]
        i = tp["i"]
        while i + 1 < len(frames) and frames[i + 1][0] - frames[0][0] <= el:
            i += 1
        if i != tp["i"] and i >= 0:
            tp["i"] = i
            _, lm, seg, img = frames[i]
            self.test_page.view.set_frame(lm, seg, img)
        if el > frames[-1][0] - frames[0][0] + 0.1:
            self.test_play = None
            self.test_page.show_result(tp, record=not tp["replay"])
            self.test_page.set_busy(False, tr("播放完了。可以重播，或者选下一个词。",
                                              "Done. Replay it, or pick the next word."))

    # --- teaching mode ------------------------------------------------------------------
    def _teach_word(self) -> str | None:
        page = self.teach_page
        return SENTENCES[page.si][1][page.wi] if page.si >= 0 else None

    def _teach_select(self, si: int, wi: int):
        """Show word wi of sentence si; load the sentence's words in the background
        (the selected one first)."""
        page = self.teach_page
        words = SENTENCES[si][1]
        wi = max(0, min(wi, len(words) - 1))
        changed_sentence = si != page.si
        page.show_sentence(si, wi, set(self.teach_cache))
        word = words[wi]
        if changed_sentence or word not in self.teach_cache:
            order = words[wi:] + words[:wi]
            self.teach_jobs = [w for w in dict.fromkeys(order)
                               if w not in self.teach_cache and w != self.teach_loading]
        self.teach_failed.pop(word, None)
        self.teach_page.practice.setText(tr(*PRACTICE_HINT))
        if word in self.teach_cache:
            self.teach_cache.move_to_end(word)
            self._teach_play(self.teach_cache[word])
        else:
            self.teach_play = None
            page.view.set_frame(None, NO_SEG, None)
            page.view.last_update = 0.0       # show the placeholder right away
            page.view.placeholder = tr(f"正在准备 {gloss(word)} 的示范…", f"Preparing the {gloss(word)} demonstration…")
            page.show_check(None)
            page.status.setText(gloss(word) + (tr("：排队中…", ": queued…") if self.teach_loading
                                               else tr("：准备中…", ": preparing…")))
        self._teach_next_job()

    def _teach_next_job(self):
        if self.teach_worker is not None and self.teach_worker.isRunning():
            return
        while self.teach_jobs and self.teach_jobs[0] in self.teach_cache:
            self.teach_jobs.pop(0)
        if not self.teach_jobs:
            self.teach_loading = None
            return
        word = self.teach_jobs.pop(0)
        self.teach_loading = word
        w = TeachWorker(self.url.text(), word, TEACH_SPLIT, None, device=TEACH_DEVICE)
        w.progress.connect(lambda m, word=word: self._teach_progress(word, m))
        w.clip_started.connect(self.hidden_clips.add)
        w.done.connect(self._teach_done)
        w.failed.connect(lambda m, word=word: self._teach_failed(word, m))
        self.teach_worker = w
        w.start()

    def _teach_progress(self, word: str, msg: str):
        if word == self._teach_word() and self.teach_play is None:
            self.teach_page.status.setText(f"{gloss(word)}{tr('：', ': ')}{msg}")

    def _teach_done(self, info: dict):
        word = info["word"]
        self.teach_cache[word] = info
        self.teach_cache.move_to_end(word)
        while len(self.teach_cache) > TEACH_CACHE:
            self.teach_cache.popitem(last=False)
        self.teach_loading = None
        page = self.teach_page
        if page.si >= 0:
            page.show_sentence(page.si, page.wi, set(self.teach_cache))
        if word == self._teach_word():
            self._teach_play(info)
        self._teach_next_job()

    def _teach_failed(self, word: str, msg: str):
        self.teach_failed[word] = msg
        self.teach_loading = None
        if word == self._teach_word():
            self.teach_page.view.placeholder = tr(f"{gloss(word)} 的示范加载失败",
                                                  f"Could not load the {gloss(word)} demonstration")
            self.teach_page.view.update()
            self.teach_page.status.setText(tr(f"{gloss(word)}：加载失败（{msg}）。再点一次这个词可以重试。",
                                              f"{gloss(word)}: failed to load ({msg}). Click the word again to retry."))
        self._teach_next_job()

    def _teach_play(self, info: dict):
        page = self.teach_page
        page.view.aspect = info["aspect"]
        page.show_check(info)
        self.teach_play = {"info": info, "start": time.time(), "i": -1}
        n = len(info["frames"])
        dur = info["frames"][-1][0] - info["frames"][0][0]
        page.status.setText(tr(f"{gloss(info['word'])}：示范 {dur:.1f} 秒，{n} 帧，循环播放",
                               f"{gloss(info['word'])}: demonstration {dur:.1f} s, {n} frames, looping")
                            + (tr("（没有骨骼：服务器连不上）", " (no skeleton: server unreachable)")
                               if info.get("offline") else "")
                            + (tr("（本地）", " (local)") if info.get("local") else ""))

    def _teach_restart(self):
        if self.teach_play is not None:
            self.teach_play["start"] = time.time()
            self.teach_play["i"] = -1

    def _tick_teach(self, now: float):
        tp = self.teach_play
        if tp is None:
            if now - self.teach_page.view.last_update > IDLE_AFTER:
                self.teach_page.view.update()
            return
        frames = tp["info"]["frames"]
        speed = self.teach_page.speed.currentData() or 1.0
        el = (now - tp["start"]) * speed
        dur = frames[-1][0] - frames[0][0]
        if el > dur + TEACH_HOLD * speed:              # loop after a short pause
            tp["start"], tp["i"], el = now, -1, 0.0
        i = tp["i"]
        while i + 1 < len(frames) and frames[i + 1][0] - frames[0][0] <= el:
            i += 1
        if i != tp["i"] and i >= 0:
            tp["i"] = i
            _, lm, seg, img = frames[i]
            if isinstance(img, (bytes, bytearray)):
                img = QImage.fromData(img, "JPG")
            self.teach_page.view.set_frame(lm, NO_SEG, img)

    def _teach_practice(self, r: dict):
        """A live result (from the Pi) while teaching: does it match the current word?"""
        word = self._teach_word()
        if not word or not r.get("word") or r.get("kind") == "event":
            return
        ok = r["word"] == word
        color = "#5c5" if ok else "#e66"
        verdict = tr("对了！", "Correct!") if ok else tr(f"识别成了 {r['label']}，再试一次",
                                                        f"Recognised as {r['label']}, try again")
        top = tr("、", ", ").join(f"{t['label']} {t['prob']:.0%}" for t in r.get("top", [])[:3])
        self.teach_page.practice.setText(
            f"<span style='color:{color}; font-size:22px; font-weight:bold'>{'✓' if ok else '✗'} {verdict}</span>"
            f"<br><span style='color:#999'>{r.get('device', '?')} · {r['label']} {r.get('prob', 0):.0%}"
            f" · {tr('候选：', 'candidates: ')}{top}</span>")

    # --- options ------------------------------------------------------------------------
    def _set_aspect(self, text: str):
        a, b = (float(v) for v in text.split(":"))
        for w in (self.view, self.left_hand, self.right_hand):
            w.aspect = a / b
            w.update()

    def _set_show_face(self, on: bool):
        for v in (self.view, self.test_page.view, self.teach_page.view):
            v.show_face = on
            v.update()

    def _set_show_seg(self, on: bool):
        for v in (self.view, self.test_page.view):
            v.show_seg = on
            v.update()

    def _set_mirror(self, on: bool):
        for w in (self.view, self.left_hand, self.right_hand, self.test_page.view, self.teach_page.view):
            w.mirror = on
            w.update()

    def _clear(self):
        self.words.clear()
        self.caption.setText("")
        self.history.clear()

    def closeEvent(self, e):
        if self.worker:
            self.worker.stop()
            self.worker.wait(2000)
        # a QThread destroyed while running aborts the whole app: let downloads finish
        # briefly, then stop them
        self.teach_jobs.clear()
        for w in (self.teach_worker, self.test_worker):
            if w is not None and w.isRunning():
                w.wait(3000)
                if w.isRunning():
                    w.terminate()
                    w.wait(1000)
        super().closeEvent(e)


def dark_palette() -> QPalette:
    pal = QPalette()
    for role, color in ((QPalette.Window, "#202329"), (QPalette.WindowText, "#e6e6ea"),
                        (QPalette.Base, "#181a1e"), (QPalette.AlternateBase, "#25282e"),
                        (QPalette.Text, "#e6e6ea"), (QPalette.Button, "#2c3038"),
                        (QPalette.ButtonText, "#e6e6ea"), (QPalette.Highlight, "#3d6fb4"),
                        (QPalette.HighlightedText, "#ffffff"), (QPalette.ToolTipBase, "#2c3038"),
                        (QPalette.ToolTipText, "#e6e6ea"), (QPalette.PlaceholderText, "#888888")):
        pal.setColor(role, QColor(color))
    return pal


def main():
    app = QApplication(sys.argv)
    set_lang(QSettings("CU_AIoT", "asl-monitor").value("lang", "zh"))   # before any widget
    app.setApplicationName(tr("ASL 监视器", "ASL Monitor"))
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("icon.png"))))   # Dock icon
    app.setStyle("Fusion")
    app.setPalette(dark_palette())
    win = MainWindow(sys.argv[1] if len(sys.argv) > 1 else None)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
