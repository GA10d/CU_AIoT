"""ASL demo GUI (macOS webcam / video file -> MediaPipe Holistic -> model -> text).

Two recognition modes:
  * 字母拼写 (fingerspelling): CTC model, a clip -> a string of letters
  * 单词 (isolated signs):      Kaggle ISLR 1st-place model, a clip -> one of 250 words

Two sources:
  * 摄像头: Space starts / stops a recording, which is then recognised
  * 视频文件: the left panel becomes a player (play/pause, seek). Space marks the start
    of a segment, Space again marks the end and recognises that segment.
    「自动切分」cuts the whole video into signs (hands raised = one sign) and lists them;
    「导出切片」writes each sign to its own .mp4 plus a CSV.

「连续识别」: cut and recognise automatically while the camera runs or the video plays,
building a running caption line.

Run:  python app.py            (python app.py --camera 1 to pick another camera)
"""

from __future__ import annotations

import argparse
import csv
import json
import queue
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import Qt, QThread, Signal, Slot
from PySide6.QtGui import QFont, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy, QSlider,
    QVBoxLayout, QWidget,
)

import asl_pipeline as P
import segmentation as G
import word_model as WM

RECORDINGS_DIR = P.ROOT / "recordings"
SEGMENTS_DIR = P.ROOT / "segments"
LIVE_DECODE_EVERY = 10   # frames between provisional decodes while recording / marking
MAX_PROCESS_SIDE = 1280  # downscale big frames (e.g. 4K / screen recordings) before MediaPipe
LOW_CONF = 0.5           # below this a result is shown as uncertain ("?")

HAND_CONNECTIONS = [
    (0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10),
    (10, 11), (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (17, 18),
    (18, 19), (19, 20), (0, 17),
]


def fmt_time(seconds: float) -> str:
    return f"{int(seconds // 60):02d}:{seconds % 60:04.1f}"


def downscale(bgr: np.ndarray, max_side: int = MAX_PROCESS_SIDE) -> np.ndarray:
    h, w = bgr.shape[:2]
    s = max_side / max(h, w)
    return cv2.resize(bgr, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA) if s < 1 else bgr


def result_text(r) -> str:
    return WM.pretty(r.word) if isinstance(r, WM.WordResult) else r.text


def result_conf(r) -> float:
    return r.prob if isinstance(r, WM.WordResult) else r.confidence


class Worker(QThread):
    """Owns the camera / video file, MediaPipe and both models; all ML runs on this thread.
    The GUI talks to it only through a command queue and Qt signals."""

    frame_ready = Signal(QImage, float, bool)          # image, fps, hand detected
    partial_text = Signal(str, int)                    # provisional text, frames so far
    result_ready = Signal(str, object)                 # source label, DecodeResult | WordResult
    caption_ready = Signal(str, object)                # continuous mode: label, result
    caption_partial = Signal(str)                      # continuous mode: sign in progress
    segments_ready = Signal(list)                      # auto split: [(a, b, t0, t1, result)]
    status = Signal(str)
    failed = Signal(str)
    video_loaded = Signal(str, int, float)             # name, frame count, duration (s)
    video_pos = Signal(int, float)                     # frame index on screen, its time (s)
    video_playing = Signal(bool, bool)                 # playing, reached the end
    camera_active = Signal()

    def __init__(self, camera_index: int):
        super().__init__()
        self.camera_index = camera_index
        self._cmds: queue.Queue = queue.Queue()
        self._running = True
        # settings mirrored from the GUI (plain attributes, read on this thread)
        self.live_decode = True
        self.draw_landmarks = True
        self.save_recordings = False
        self.continuous = False
        self.speed = 1.0
        self.mode = "spell"                            # "spell" | "word"
        self._oseg = G.OnlineSegmenter()
        # camera state
        self._cap = None
        self._recording = False
        self._buffer: list[P.LandmarkFrame] = []
        self._writer = None
        self._rec_name = ""
        # video state
        self.source = "camera"                         # "camera" | "video"
        self._vpath = ""
        self._vcap = None
        self._vlm: np.ndarray | None = None            # (N, 543, 3) landmarks of every frame
        self._vts: np.ndarray | None = None            # (N,) timestamps in seconds, from 0
        self._vts_raw: np.ndarray | None = None        # (N,) decoder timestamps (ms)
        self._vname = ""
        self._vidx = -1                                # frame currently on screen
        self._playing = False
        self._clock: tuple[float, float] | None = None  # (wall time, video time) at play start
        self._stop_at: int | None = None
        self._seek_to: int | None = None
        self._seg_start: int | None = None
        self._segments: list = []

    # ---- commands from the GUI thread ----
    def send(self, *cmd):
        self._cmds.put(cmd)

    def shutdown(self):
        self._running = False

    # ---- main loop ----
    def run(self):
        try:
            self.status.emit("加载模型…")
            self.model = P.FingerspellingModel()
            self.wmodel = WM.SignWordModel()
            self.extractor = P.HolisticExtractor()
        except Exception as e:  # noqa: BLE001
            self.failed.emit(f"模型加载失败：{e}")
            return
        if not self._open_camera():
            return
        self.status.emit("就绪：按「开始录制」或空格键")

        self._t_start = time.monotonic()
        self._fps, self._last = 0.0, time.monotonic()
        while self._running:
            self._handle_commands()
            if self.source == "camera":
                self._camera_step()
            else:
                self._video_step()

        if self._cap is not None:
            self._cap.release()
        if self._vcap is not None:
            self._vcap.release()
        self.extractor.close()
        self._close_writer()

    def _handle_commands(self):
        while True:
            try:
                cmd, *args = self._cmds.get_nowait()
            except queue.Empty:
                return
            if cmd == "record_start":
                self._buffer, self._recording = [], True
            elif cmd == "record_stop":
                if self._recording:
                    self._recording = False
                    self._finish_recording()
            elif cmd == "open_video":
                self._load_video(args[0])
            elif cmd == "camera":
                self._back_to_camera()
            elif cmd == "continuous":
                self.continuous = bool(args[0])
                self._oseg.reset()
            elif self._vlm is None:
                continue                               # the rest needs a loaded video
            elif cmd == "play":
                if args[0] and self._vidx >= len(self._vlm) - 1:
                    self._seek_to = 0                  # replay from the start
                self._set_playing(bool(args[0]))
            elif cmd == "play_range":
                self._seek_to, self._stop_at = int(args[0]), int(args[1])
                self._set_playing(True)
            elif cmd == "seek":
                self._seek_to = int(np.clip(args[0], 0, len(self._vlm) - 1))
            elif cmd == "mark":
                self._seg_start = args[0]
            elif cmd == "recognize":
                a, b = sorted(int(x) for x in args)
                label = f"{self._vname} {fmt_time(self._vts[a])}–{fmt_time(self._vts[b])}"
                self.result_ready.emit(label, self._recognize(self._vlm[a:b + 1],
                                                              self._vts[a:b + 1]))
            elif cmd == "auto_split":
                self._auto_split()
            elif cmd == "export":
                self._export_segments()

    # ---- recognition ----
    def _recognize(self, arr: np.ndarray, ts: np.ndarray | None = None, k: int = 5):
        if ts is not None and len(ts) == len(arr):
            arr = G.resample(arr, ts)                  # normalise to ~30 fps like the training data
        arr = P.trim_array_to_hands(arr)
        if self.mode == "word":
            return self.wmodel.predict(arr, k=k)
        return P.decode_with_alternatives(self.model, arr, self.speed)

    def _emit_partial(self, arr: np.ndarray, n: int, ts: np.ndarray | None = None):
        if not self.live_decode:
            self.partial_text.emit("", n)
            return
        self.partial_text.emit(self._partial_text(arr, ts), n)

    def _partial_text(self, arr: np.ndarray, ts: np.ndarray | None) -> str:
        if ts is not None:
            arr = G.resample(arr, ts)
        arr = P.trim_array_to_hands(arr)
        if self.mode == "word":
            w = self.wmodel.predict(arr, k=1)
            return WM.pretty(w.word) if w.top else ""
        return self.model.decode_frames(arr, self.speed).text

    def _continuous_push(self, pts: np.ndarray, t: float, label_prefix: str):
        """Feed one frame to the online segmenter; emit a caption when a sign ends."""
        done = self._oseg.push(pts, t)
        if done is not None:
            arr, ts = done
            self.caption_ready.emit(f"{label_prefix} {fmt_time(ts[0])}–{fmt_time(ts[-1])}",
                                    self._recognize(arr, ts))
        elif self._oseg.active and self.live_decode and len(self._oseg._seg) % LIVE_DECODE_EVERY == 0:
            cur = self._oseg.current()
            if cur is not None and len(cur[0]) > 5:
                self.caption_partial.emit(self._partial_text(*cur))

    # ---- camera ----
    def _open_camera(self) -> bool:
        self._cap = cv2.VideoCapture(self.camera_index, cv2.CAP_AVFOUNDATION)
        if not self._cap.isOpened():
            self.failed.emit("无法打开摄像头。请在 系统设置 → 隐私与安全性 → 相机 中允许"
                             "运行本程序的终端（Terminal / iTerm / VS Code）访问相机，然后重启程序。")
            return False
        self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        return True

    def _camera_step(self):
        ok, bgr = self._cap.read()
        if not ok:
            self.msleep(10)
            return
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        t = time.monotonic() - self._t_start
        lm = self.extractor.process(rgb, int(t * 1000))

        if self._recording:
            self._buffer.append(lm)
            if self.save_recordings:
                self._write_video(bgr)
            n = len(self._buffer)
            if n % LIVE_DECODE_EVERY == 0:
                self._emit_partial(P.frames_to_array(self._buffer), n)
            hand_frames = sum(f.has_any for f in self._buffer)
            if self.mode == "spell" and hand_frames >= P.WINDOW * self.speed:
                # the CTC model window is 768 frames after speed-up
                self.status.emit(f"已达到模型上限 {P.WINDOW} 帧（{self.speed:g}x 后），自动停止")
                self._recording = False
                self._finish_recording()
        elif self.continuous:
            self._continuous_push(lm.points, t, "摄像头")

        now = time.monotonic()
        self._fps = 0.9 * self._fps + 0.1 * (1.0 / max(now - self._last, 1e-3))
        self._last = now
        label = (f"REC {len(self._buffer)}" if self._recording
                 else "AUTO" if self.continuous and self._oseg.active else "")
        self.frame_ready.emit(self._render(rgb, lm.points, mirror=True, label=label),
                              self._fps, lm.has_hand)

    def _finish_recording(self):
        arr = P.frames_to_array(self._buffer)
        ts = np.array([f.timestamp_ms / 1000 for f in self._buffer])
        self.result_ready.emit("摄像头", self._recognize(arr, ts))
        if self.save_recordings and self._rec_name:
            np.save(RECORDINGS_DIR / f"{self._rec_name}_landmarks.npy", arr)
        self._close_writer()

    def _write_video(self, bgr):
        if self._writer is None:
            RECORDINGS_DIR.mkdir(exist_ok=True)
            self._rec_name = datetime.now().strftime("%Y%m%d_%H%M%S")
            h, w = bgr.shape[:2]
            self._writer = cv2.VideoWriter(str(RECORDINGS_DIR / f"{self._rec_name}.mp4"),
                                           cv2.VideoWriter_fourcc(*"mp4v"), 30, (w, h))
        self._writer.write(bgr)

    def _close_writer(self):
        if self._writer is not None:
            self._writer.release()
            self._writer = None

    # ---- video file ----
    def _load_video(self, path: str):
        """One pass over the file: extract landmarks + timestamps for every frame (with
        progress), then reopen it for playback. Everything later uses this cache."""
        if self._recording:
            self._recording = False
            self._close_writer()
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            self.status.emit(f"无法打开视频：{path}")
            return
        if self._cap is not None:                      # free the camera (turns its light off)
            self._cap.release()
            self._cap = None
        name = Path(path).name
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
        extractor = P.HolisticExtractor()              # fresh: VIDEO mode needs rising timestamps
        frames, stamps = [], []
        t_load = time.monotonic()
        while self._running:
            ok, bgr = cap.read()
            if not ok:
                break
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if stamps and t <= stamps[-1]:             # missing / non-monotonic timestamps
                t = stamps[-1] + 1 / fps
            stamps.append(t)
            rgb = cv2.cvtColor(downscale(bgr), cv2.COLOR_BGR2RGB)
            frames.append(extractor.process(rgb, int(t * 1000)).points)
            if len(frames) % 20 == 1:
                pct = f"{len(frames) / total:.0%}" if total else f"{len(frames)} 帧"
                self.status.emit(f"正在提取关键点：{name} {pct}")
                self.frame_ready.emit(self._render(rgb, frames[-1], mirror=False,
                                                   label=f"Extracting {pct}"), 0.0, False)
        cap.release()
        extractor.close()
        if not frames:
            self.status.emit(f"视频里没有可读的帧：{name}")
            self._back_to_camera()
            return

        if self._vcap is not None:
            self._vcap.release()
        self._vcap = cv2.VideoCapture(path)
        self._vpath, self._vname = path, name
        self._vlm = np.stack(frames)
        self._vts_raw = np.array(stamps) * 1000
        self._vts = np.array(stamps) - stamps[0]
        self._vidx, self._seek_to, self._seg_start, self._stop_at = -1, 0, None, None
        self._segments = []
        self._set_playing(False)
        self._oseg.reset()
        self.source = "video"
        self.video_loaded.emit(name, len(frames), float(self._vts[-1]))
        self.status.emit(f"视频已载入（{time.monotonic() - t_load:.0f} 秒）：播放/拖动进度条，"
                         "空格标记片段，或点「自动切分」")

    def _set_playing(self, playing: bool):
        self._playing = playing
        self._clock = None
        if not playing:
            self._stop_at = None
        self.video_playing.emit(playing, False)

    def _video_step(self):
        n = len(self._vlm)
        if self._seek_to is not None:
            target = self._seek_to
            self._seek_to = None
            self._clock = None
            if target == self._vidx + 1:               # next frame: no seek needed
                self._show_next(feed=False)
                return
            self._oseg.reset()
            bgr, idx = self._seek_exact(target)
            if bgr is not None:
                self._show_frame(bgr, idx, feed=False)
            return
        if not self._playing:
            self.msleep(15)
            return
        if self._vidx + 1 >= n:
            self._end_of_video()
            return
        if self._clock is None:                        # (re)start the playback clock
            self._clock = (time.monotonic(), float(self._vts[max(self._vidx, 0)]))
        now_t = self._clock[1] + time.monotonic() - self._clock[0]
        if self._vts[self._vidx + 1] > now_t:          # next frame not due yet
            self.msleep(max(1, int((self._vts[self._vidx + 1] - now_t) * 1000)))
            return
        # Catch up to real time: skip decoding frames that are already late, but still feed
        # their cached landmarks to the continuous segmenter.
        while self._vidx + 2 < n and self._vts[self._vidx + 2] <= now_t and \
                (self._stop_at is None or self._vidx + 1 < self._stop_at):
            self._vcap.grab()
            self._vidx += 1
            self._after_frame(self._vidx)
        self._show_next(feed=True)

    def _frame_index(self) -> int:
        """Index of the frame just decoded, from its timestamp. OpenCV's own frame position
        is unreliable after seeking in variable-frame-rate video (e.g. iPhone .MOV)."""
        t = self._vcap.get(cv2.CAP_PROP_POS_MSEC)
        i = int(np.searchsorted(self._vts_raw, t))
        if i > 0 and (i == len(self._vts_raw) or t - self._vts_raw[i - 1] < self._vts_raw[i] - t):
            i -= 1
        return i

    def _seek_exact(self, target: int):
        """Seek by timestamp, then decode forward to exactly `target` (backing off further
        if the seek overshot). Returns (bgr, index)."""
        bgr, idx = None, -1
        for back_ms in (0, 1000, 3000, None):
            if back_ms is None:
                self._vcap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            else:
                self._vcap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, self._vts_raw[target] - back_ms))
            ok, bgr = self._vcap.read()
            if not ok:
                continue
            idx = self._frame_index()
            if idx <= target:
                break
        while bgr is not None and idx < target:
            ok, nxt = self._vcap.read()
            if not ok:
                break
            bgr, idx = nxt, self._frame_index()
        return bgr, idx

    def _show_next(self, feed: bool):
        ok, bgr = self._vcap.read()
        if not ok:
            self._end_of_video()
            return
        idx = max(self._frame_index(), self._vidx + 1)
        if feed:                                       # frames the decoder skipped, if any
            for j in range(self._vidx + 1, min(idx, len(self._vlm))):
                self._after_frame(j)
        self._show_frame(bgr, min(idx, len(self._vlm) - 1), feed)

    def _show_frame(self, bgr: np.ndarray, idx: int, feed: bool):
        self._vidx = idx
        rgb = cv2.cvtColor(downscale(bgr), cv2.COLOR_BGR2RGB)
        pts = self._vlm[idx]
        label = ""
        if self._seg_start is not None:
            label = f"MARK {fmt_time(self._vts[self._seg_start])} -> {fmt_time(self._vts[idx])}"
        elif self.continuous and self._oseg.active:
            label = "AUTO"
        if feed:
            self._after_frame(idx)
        hand = bool(np.isfinite(pts[P.LEFT_HAND]).any() or np.isfinite(pts[P.RIGHT_HAND]).any())
        self.frame_ready.emit(self._render(rgb, pts, mirror=False, label=label), 0.0, hand)
        self.video_pos.emit(idx, float(self._vts[idx]))
        if self._stop_at is not None and idx >= self._stop_at:
            self._set_playing(False)

    def _after_frame(self, idx: int):
        """Per played frame: live partial for a marked segment, continuous recognition."""
        if self._seg_start is not None:
            n = abs(idx - self._seg_start) + 1
            if n % LIVE_DECODE_EVERY == 0:
                a, b = sorted((self._seg_start, idx))
                self._emit_partial(self._vlm[a:b + 1], n, self._vts[a:b + 1])
        elif self.continuous:
            self._continuous_push(self._vlm[idx], float(self._vts[idx]), self._vname)

    def _end_of_video(self):
        if self.continuous:
            done = self._oseg.flush()
            if done is not None:
                arr, ts = done
                self.caption_ready.emit(f"{self._vname} {fmt_time(ts[0])}–{fmt_time(ts[-1])}",
                                        self._recognize(arr, ts))
        self._playing, self._clock, self._stop_at = False, None, None
        self.video_playing.emit(False, True)

    def _auto_split(self):
        self.status.emit("自动切分中…")
        cuts = G.segment_signs(self._vlm, self._vts)
        self._segments = []
        for a, b in cuts:
            r = self._recognize(self._vlm[a:b + 1], self._vts[a:b + 1])
            self._segments.append((a, b, float(self._vts[a]), float(self._vts[b]), r))
        self.segments_ready.emit(list(self._segments))
        self.status.emit(f"自动切分完成：{len(cuts)} 段。单击列表里的一段可以播放它")

    def _export_segments(self):
        if not self._segments:
            self.status.emit("请先「自动切分」")
            return
        out = SEGMENTS_DIR / Path(self._vname).stem
        out.mkdir(parents=True, exist_ok=True)
        # One sequential pass (seeking is not frame-accurate in variable-frame-rate video):
        # frame i goes to every segment whose [a, b] contains it.
        names, writers, rows = [], {}, []
        for i, (a, b, t0, t1, r) in enumerate(self._segments, 1):
            text = result_text(r) or "unknown"
            slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "unknown"
            names.append(f"{i:02d}_{slug}_{t0:05.1f}-{t1:05.1f}s.mp4")
            top = [(WM.pretty(w), p) for w, p in r.top] if isinstance(r, WM.WordResult) else []
            rows.append({"index": i, "start_s": f"{t0:.2f}", "end_s": f"{t1:.2f}",
                         "result": text, "confidence": f"{result_conf(r):.3f}",
                         "top5": "; ".join(f"{w} {p:.0%}" for w, p in top), "file": names[-1]})
        last = max(b for _, b, *_ in self._segments)
        cap = cv2.VideoCapture(self._vpath)
        for i in range(last + 1):
            ok, bgr = cap.read()
            if not ok:
                break
            for k, (a, b, t0, t1, _) in enumerate(self._segments):
                if a <= i <= b:
                    if k not in writers:
                        h, w = bgr.shape[:2]
                        fps = (b - a) / max(t1 - t0, 1e-6)
                        writers[k] = cv2.VideoWriter(str(out / names[k]),
                                                     cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
                        self.status.emit(f"导出切片 {k + 1}/{len(names)}：{names[k]}")
                    writers[k].write(bgr)
                elif i > b and k in writers:
                    writers.pop(k).release()
        for w in writers.values():
            w.release()
        cap.release()
        with open(out / "segments.csv", "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        self.status.emit(f"已导出 {len(rows)} 个切片和 segments.csv 到 {out}")

    def _back_to_camera(self):
        if self._vcap is not None:
            self._vcap.release()
        self._vcap, self._vlm, self._vts = None, None, None
        self._playing, self._seg_start, self._segments = False, None, []
        self._oseg.reset()
        self.source = "camera"
        if self._cap is None and not self._open_camera():
            return
        self.camera_active.emit()
        self.status.emit("就绪：按「开始录制」或空格键")

    def _render(self, rgb: np.ndarray, pts: np.ndarray, mirror: bool, label: str = "") -> QImage:
        img = np.ascontiguousarray(rgb[:, ::-1] if mirror else rgb)  # camera: mirror for display
        h, w = img.shape[:2]
        if self.draw_landmarks:
            for sl, color in ((P.LEFT_HAND, (80, 200, 255)), (P.RIGHT_HAND, (255, 140, 60))):
                hand = pts[sl]
                if not np.isfinite(hand).all():
                    continue
                x = (1 - hand[:, 0]) if mirror else hand[:, 0]
                xy = np.stack([x * w, hand[:, 1] * h], -1).astype(int)
                for a, b in HAND_CONNECTIONS:
                    cv2.line(img, tuple(xy[a]), tuple(xy[b]), color, 2, cv2.LINE_AA)
                for p in xy:
                    cv2.circle(img, tuple(p), 3, (255, 255, 255), -1, cv2.LINE_AA)
        if label:
            scale = max(0.6, w / 1400)
            color = (40, 170, 90) if label == "AUTO" else (230, 40, 40)
            cv2.circle(img, (int(30 * scale), int(30 * scale)), int(12 * scale), color, -1,
                       cv2.LINE_AA)
            cv2.putText(img, label, (int(50 * scale), int(40 * scale)), cv2.FONT_HERSHEY_SIMPLEX,
                        0.9 * scale, color, 2, cv2.LINE_AA)
        return QImage(img.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


class MainWindow(QMainWindow):
    def __init__(self, camera_index: int):
        super().__init__()
        self.setWindowTitle("ASL Recognition Demo")
        self.resize(1320, 800)
        self.recording = False        # camera recording, or a video segment being marked
        self.source = "camera"
        self.seg_start: int | None = None
        self.v_idx, self.v_n, self.v_dur, self.v_t = 0, 0, 0.0, 0.0
        self.last_result: P.DecodeResult | None = None
        self.captions: list[tuple[str, float]] = []

        # ---- left: video + caption + player bar + segment list ----
        self.video = QLabel("正在打开摄像头…")
        self.video.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video.setMinimumSize(640, 360)
        self.video.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.video.setStyleSheet("background:#111; color:#aaa;")

        self.caption = QLabel("")
        self.caption.setWordWrap(True)
        self.caption.setTextFormat(Qt.TextFormat.RichText)
        self.caption.setStyleSheet("background:#000; color:#fff; padding:8px; font-size:22px;")
        self.caption.hide()

        self.play_btn = QPushButton("▶ 播放 (P)")
        self.play_btn.clicked.connect(self.toggle_play)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.valueChanged.connect(self.on_slider)
        self.time_label = QLabel("00:00.0 / 00:00.0")
        self.time_label.setStyleSheet("font-family: Menlo;")
        self.seg_label = QLabel("空格：标记片段起点 → 再按空格：标记终点并识别")
        self.seg_label.setStyleSheet("color:#888;")
        self.auto_btn = QPushButton("自动切分")
        self.auto_btn.setToolTip("按「举手 = 一个手势、放下 = 结束」自动切出每个手势并识别")
        self.auto_btn.clicked.connect(self.auto_split)
        self.export_btn = QPushButton("导出切片")
        self.export_btn.setToolTip(f"把每段写成单独的 .mp4，并生成 segments.csv（{SEGMENTS_DIR.name}/）")
        self.export_btn.clicked.connect(lambda: self.worker.send("export"))
        self.export_btn.setEnabled(False)
        whole_btn = QPushButton("识别整段")
        whole_btn.clicked.connect(self.recognize_whole)
        camera_btn = QPushButton("返回摄像头")
        camera_btn.clicked.connect(lambda: self.worker.send("camera"))
        for w in (self.play_btn, self.slider, self.auto_btn, self.export_btn, whole_btn, camera_btn):
            w.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # keep Space / arrows for our shortcuts
        row1 = QHBoxLayout()
        row1.addWidget(self.play_btn)
        row1.addWidget(self.slider, 1)
        row1.addWidget(self.time_label)
        row2 = QHBoxLayout()
        row2.addWidget(self.seg_label, 1)
        for b in (self.auto_btn, self.export_btn, whole_btn, camera_btn):
            row2.addWidget(b)
        self.seg_list = QListWidget()
        self.seg_list.setMaximumHeight(170)
        self.seg_list.setFont(QFont("Menlo", 12))
        self.seg_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.seg_list.itemClicked.connect(self.play_segment)
        self.seg_list.hide()
        self.player_bar = QWidget()
        bar = QVBoxLayout(self.player_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.addLayout(row1)
        bar.addLayout(row2)
        bar.addWidget(self.seg_list)
        self.player_bar.hide()

        left = QVBoxLayout()
        left.addWidget(self.video, 1)
        left.addWidget(self.caption)
        left.addWidget(self.player_bar)

        # ---- right: controls + results ----
        self.mode_box = QComboBox()
        self.mode_box.addItem("字母拼写（fingerspelling）", "spell")
        self.mode_box.addItem("单词（250 个常用词）", "word")
        self.mode_box.currentIndexChanged.connect(self.on_mode_changed)
        vocab_btn = QPushButton("词表")
        vocab_btn.setToolTip("查看单词模式能识别的 250 个词")
        vocab_btn.clicked.connect(self.show_vocab)
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("模式"))
        mode_row.addWidget(self.mode_box, 1)
        mode_row.addWidget(vocab_btn)

        self.result = QLabel("—")
        self.result.setWordWrap(True)
        self.result.setFont(QFont("Menlo", 30, QFont.Weight.Bold))
        self.result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.result.setMinimumHeight(110)
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setStyleSheet("color:#888;")
        self.alts = QLabel("")
        self.alts.setWordWrap(True)
        self.alts.setStyleSheet("color:#888;")
        self.status = QLabel("启动中…")
        self.status.setWordWrap(True)
        self.fps = QLabel("")
        self.fps.setStyleSheet("color:#888;")

        self.record_btn = QPushButton()
        self.record_btn.setMinimumHeight(48)
        self.record_btn.setEnabled(False)
        self.record_btn.clicked.connect(self.on_space)

        self.cont_cb = QCheckBox("连续识别：举手开始、放下结束，自动切分并识别")
        self.cont_cb.setToolTip("摄像头：一直在识别，不用按空格。\n视频：边播放边识别。\n"
                                "每个手势之间请把手放下（低于腰部附近）。")
        self.cont_cb.toggled.connect(self.on_continuous)

        self.speed_box = QComboBox()
        for s in P.SPEEDS:
            self.speed_box.addItem(f"{s:g}x" + ("（原速）" if s == 1.0 else ""), s)
        self.speed_box.setToolTip("模型按母语者速度训练（每个字母约 0.2–0.35 秒）。\n"
                                  "比得慢、出现重复字母（如 caaat）时调高倍速。")
        self.speed_box.currentIndexChanged.connect(self.on_speed_changed)
        self.speed_label = QLabel("加速（比得慢就调高）")
        speed_row = QHBoxLayout()
        speed_row.addWidget(self.speed_label)
        speed_row.addWidget(self.speed_box, 1)

        self.live_cb = QCheckBox("实时显示识别中的结果")
        self.live_cb.setChecked(True)
        self.lm_cb = QCheckBox("显示手部关键点")
        self.lm_cb.setChecked(True)
        self.save_cb = QCheckBox("保存录像和关键点到 recordings/")
        open_btn = QPushButton("打开视频…")
        open_btn.clicked.connect(self.open_file)
        self.history = QListWidget()
        clear_btn = QPushButton("清空历史和字幕")
        clear_btn.clicked.connect(self.clear_history)
        for w in (self.record_btn, open_btn, clear_btn, vocab_btn, self.live_cb, self.lm_cb,
                  self.save_cb, self.cont_cb):
            w.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        side = QVBoxLayout()
        side.addLayout(mode_row)
        side.addWidget(QLabel("识别结果"))
        side.addWidget(self.result)
        side.addWidget(self.detail)
        side.addWidget(self.alts)
        side.addWidget(self.record_btn)
        side.addWidget(self.cont_cb)
        side.addLayout(speed_row)
        side.addWidget(self.live_cb)
        side.addWidget(self.lm_cb)
        side.addWidget(self.save_cb)
        side.addWidget(open_btn)
        side.addWidget(QLabel("历史"))
        side.addWidget(self.history, 1)
        side.addWidget(clear_btn)
        side.addWidget(self.status)
        side.addWidget(self.fps)
        side_w = QWidget()
        side_w.setLayout(side)
        side_w.setFixedWidth(390)

        root = QHBoxLayout()
        root.addLayout(left, 1)
        root.addWidget(side_w)
        central = QWidget()
        central.setLayout(root)
        self.setCentralWidget(central)

        QShortcut(QKeySequence(Qt.Key.Key_Space), self, activated=self.on_space)
        QShortcut(QKeySequence(Qt.Key.Key_P), self, activated=self.toggle_play)
        QShortcut(QKeySequence(Qt.Key.Key_Left), self, activated=lambda: self.step(-1.0))
        QShortcut(QKeySequence(Qt.Key.Key_Right), self, activated=lambda: self.step(1.0))
        QShortcut(QKeySequence(Qt.Key.Key_Comma), self, activated=lambda: self.step_frames(-1))
        QShortcut(QKeySequence(Qt.Key.Key_Period), self, activated=lambda: self.step_frames(1))

        self.worker = Worker(camera_index)
        self.worker.frame_ready.connect(self.on_frame)
        self.worker.partial_text.connect(self.on_partial)
        self.worker.result_ready.connect(self.on_result)
        self.worker.caption_ready.connect(self.on_caption)
        self.worker.caption_partial.connect(self.on_caption_partial)
        self.worker.segments_ready.connect(self.on_segments)
        self.worker.status.connect(self.on_status)
        self.worker.failed.connect(self.on_failed)
        self.worker.video_loaded.connect(self.on_video_loaded)
        self.worker.video_pos.connect(self.on_video_pos)
        self.worker.video_playing.connect(self.on_video_playing)
        self.worker.camera_active.connect(self.on_camera_active)
        self.live_cb.toggled.connect(lambda v: setattr(self.worker, "live_decode", v))
        self.lm_cb.toggled.connect(lambda v: setattr(self.worker, "draw_landmarks", v))
        self.save_cb.toggled.connect(lambda v: setattr(self.worker, "save_recordings", v))
        self.update_record_btn()
        self.worker.start()

    # ---- Space: camera recording, or video segment marking ----
    @Slot()
    def on_space(self):
        if not self.record_btn.isEnabled():
            return
        if self.source == "video":
            self.mark_segment()
        elif not self.recording:
            self.recording = True
            self.worker.send("record_start")
            self._reset_result("…")
            self.status.setText("录制中：请在镜头前" + ("比一个单词" if self.worker.mode == "word"
                                                     else "拼写") + "，结束后再按一次空格")
        else:
            self.recording = False
            self.worker.send("record_stop")
            self.status.setText("识别中…")
        self.update_record_btn()

    def mark_segment(self):
        if self.seg_start is None:
            self.seg_start = self.v_idx
            self.recording = True
            self.worker.send("mark", self.v_idx)
            self._reset_result("…")
            self.seg_label.setText(f"片段起点 {fmt_time(self.v_t)}，播放或拖到终点后再按空格")
        else:
            a, b = sorted((self.seg_start, self.v_idx))
            self.seg_start, self.recording = None, False
            self.worker.send("mark", None)
            if b - a < 2:
                self.seg_label.setText("片段太短（少于 3 帧），请重新标记")
            else:
                self.seg_label.setText("识别片段中…")
                self.worker.send("recognize", a, b)
        self.update_record_btn()

    def update_record_btn(self):
        if self.source == "video":
            self.record_btn.setText("■ 标记终点并识别 (Space)" if self.seg_start is not None
                                    else "⚑ 标记片段起点 (Space)")
        else:
            self.record_btn.setText("■ 停止并识别 (Space)" if self.recording
                                    else "● 开始录制 (Space)")

    def _reset_result(self, text: str):
        self.result.setText(text)
        self.detail.setText("")
        self.alts.setText("")

    # ---- continuous recognition / captions ----
    @Slot(bool)
    def on_continuous(self, on: bool):
        self.worker.send("continuous", on)
        self.caption.setVisible(on)
        self._render_caption()

    @Slot(str, object)
    def on_caption(self, label: str, r):
        text = result_text(r)
        if not text:
            return
        self.captions.append((text, result_conf(r)))
        self._render_caption()
        self.on_result(label + "（连续）", r)

    @Slot(str)
    def on_caption_partial(self, text: str):
        if self.cont_cb.isChecked() and text:
            self._render_caption(pending=text)

    def _render_caption(self, pending: str = ""):
        parts = []
        for text, conf in self.captions[-14:]:
            if conf < LOW_CONF:
                parts.append(f"<span style='color:#888'>{text}?</span>")
            else:
                parts.append(text)
        if pending:
            parts.append(f"<span style='color:#7fd1ff'>{pending}…</span>")
        self.caption.setText(" · ".join(parts) if parts else
                             "<span style='color:#888'>连续识别中：每个手势之间把手放下</span>")

    @Slot()
    def clear_history(self):
        self.history.clear()
        self.captions = []
        self._render_caption()

    # ---- video player ----
    @Slot()
    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择手语视频", str(P.ROOT),
                                              "Video (*.mp4 *.mov *.MOV *.m4v *.avi *.mkv *.webm)")
        if path:
            self.recording, self.seg_start = False, None
            self.record_btn.setEnabled(False)
            self.worker.send("open_video", path)

    @Slot(str, int, float)
    def on_video_loaded(self, name: str, n: int, duration: float):
        self.source, self.v_n, self.v_dur, self.v_idx, self.v_t = "video", n, duration, 0, 0.0
        self.seg_start, self.recording = None, False
        self.slider.blockSignals(True)
        self.slider.setRange(0, n - 1)
        self.slider.setPageStep(max(1, int(n / max(duration, 1e-6))))
        self.slider.setValue(0)
        self.slider.blockSignals(False)
        self.player_bar.show()
        self.seg_list.clear()
        self.seg_list.hide()
        self.export_btn.setEnabled(False)
        self.play_btn.setText("▶ 播放 (P)")
        self.seg_label.setText("空格：标记片段起点 → 再按空格：标记终点并识别")
        self.save_cb.setEnabled(False)
        self.record_btn.setEnabled(True)
        self.setWindowTitle(f"ASL Recognition Demo — {name}")
        self.update_record_btn()

    @Slot()
    def on_camera_active(self):
        self.source, self.seg_start, self.recording = "camera", None, False
        self.player_bar.hide()
        self.save_cb.setEnabled(True)
        self.setWindowTitle("ASL Recognition Demo")
        self.record_btn.setEnabled(True)
        self.update_record_btn()

    @Slot()
    def toggle_play(self):
        if self.source == "video":
            self.worker.send("play", self.play_btn.text().startswith("▶"))

    @Slot(bool, bool)
    def on_video_playing(self, playing: bool, ended: bool):
        self.play_btn.setText("⏸ 暂停 (P)" if playing else "▶ 播放 (P)")
        if ended and self.seg_start is not None:      # reached the end while marking: finish
            self.mark_segment()

    def step(self, seconds: float):
        if self.source == "video" and self.v_n:
            fps = self.v_n / max(self.v_dur, 1e-6)
            self.worker.send("seek", self.v_idx + int(round(seconds * fps)))

    def step_frames(self, n: int):
        if self.source == "video":
            self.worker.send("seek", self.v_idx + n)

    @Slot(int)
    def on_slider(self, value: int):
        self.worker.send("seek", value)

    @Slot(int, float)
    def on_video_pos(self, idx: int, t: float):
        self.v_idx, self.v_t = idx, t
        if not self.slider.isSliderDown():
            self.slider.blockSignals(True)
            self.slider.setValue(idx)
            self.slider.blockSignals(False)
        self.time_label.setText(f"{fmt_time(t)} / {fmt_time(self.v_dur)}")

    @Slot()
    def recognize_whole(self):
        if self.source == "video" and self.v_n:
            self._reset_result("…")
            self.worker.send("recognize", 0, self.v_n - 1)

    @Slot()
    def auto_split(self):
        if self.source == "video":
            self.seg_list.clear()
            self.seg_list.show()
            self.seg_list.addItem("自动切分中…")
            self.worker.send("auto_split")

    @Slot(list)
    def on_segments(self, segs: list):
        self.seg_list.clear()
        if not segs:
            self.seg_list.addItem("没有找到手势（手需要举起来，手势之间要放下）")
            return
        words = []
        for i, (a, b, t0, t1, r) in enumerate(segs, 1):
            text, conf = result_text(r) or "—", result_conf(r)
            extra = ""
            if isinstance(r, WM.WordResult):
                extra = "   候选: " + ", ".join(WM.pretty(w) for w, _ in r.top[1:4])
            flag = " ?" if conf < LOW_CONF else ""
            item = QListWidgetItem(f"{i:02d}  {fmt_time(t0)}–{fmt_time(t1)}  "
                                   f"{text + flag:<16} {conf:4.0%}{extra}")
            item.setData(Qt.ItemDataRole.UserRole, (a, b))
            if conf < LOW_CONF:
                item.setForeground(Qt.GlobalColor.gray)
            self.seg_list.addItem(item)
            words.append(text + flag)
        self.export_btn.setEnabled(True)
        self.result.setText(" · ".join(words))
        self.detail.setText(f"自动切分：{len(segs)} 段（灰色 / 带 ? 的置信度低于 {LOW_CONF:.0%}，"
                            "可能不在词表里）")
        self.alts.setText("")

    @Slot(QListWidgetItem)
    def play_segment(self, item: QListWidgetItem):
        rng = item.data(Qt.ItemDataRole.UserRole)
        if rng:
            self.worker.send("play_range", *rng)

    # ---- mode / vocab / speed ----
    @Slot(int)
    def on_mode_changed(self, _index: int):
        mode = self.mode_box.currentData()
        self.worker.mode = mode
        spell = mode == "spell"
        self.speed_box.setEnabled(spell)
        self.speed_label.setEnabled(spell)
        self.last_result = None
        self._reset_result("—")
        self.alts.setText("" if spell else "单词模式：每段只比一个词。")

    @Slot()
    def show_vocab(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("单词模式词表（250 个）")
        box = QPlainTextEdit(dlg)
        box.setReadOnly(True)
        words = sorted(WM.pretty(w) for w in json.loads(WM.ISLR_MAP_PATH.read_text()))
        box.setPlainText("\n".join(words))
        lay = QVBoxLayout(dlg)
        lay.addWidget(box)
        dlg.resize(320, 520)
        dlg.exec()

    @Slot(int)
    def on_speed_changed(self, _index: int):
        speed = float(self.speed_box.currentData())
        self.worker.speed = speed
        # Re-show the last result at the new speed (alternatives were decoded at every speed).
        r = self.last_result
        if r and r.alternatives and speed in r.alternatives and not self.recording:
            self.result.setText(r.alternatives[speed] or "（未识别出字符）")
            self.detail.setText(f"{speed:g}x · {r.frames_total} 帧 · "
                                f"{'左手→已镜像' if r.left_handed else '右手'}")

    # ---- worker signals ----
    @Slot(QImage, float, bool)
    def on_frame(self, img: QImage, fps: float, hand: bool):
        pix = QPixmap.fromImage(img).scaled(self.video.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation)
        self.video.setPixmap(pix)
        src = "视频" if self.source == "video" else f"{fps:4.1f} FPS"
        self.fps.setText(f"{src} · 手部{'已检测到' if hand else '未检测到'}")

    @Slot(str, int)
    def on_partial(self, text: str, n: int):
        if self.recording:
            if text:
                self.result.setText(text)
            self.detail.setText(f"已{'标记' if self.source == 'video' else '录制'} {n} 帧")

    @Slot(str, object)
    def on_result(self, source: str, r):
        if self.source == "camera" and not source.endswith("（连续）"):
            self.recording = False
            self.update_record_btn()
        elif self.source == "video" and self.seg_start is None:
            self.seg_label.setText("空格：标记片段起点 → 再按空格：标记终点并识别")
        self.last_result = None
        self.alts.setText("")
        if isinstance(r, WM.WordResult):
            self._show_word(r, source)
        else:
            self._show_spelling(r, source)

    def _show_spelling(self, r: P.DecodeResult, source: str):
        if r.frames_used == 0:
            self._reset_result("（没有检测到手）")
            self.status.setText("请确认手在画面内、光线充足")
            return
        self.last_result = r
        self.result.setText(r.text or "（未识别出字符）")
        self.detail.setText(f"{r.speed:g}x · 置信度 {r.confidence:.2f} · {r.frames_total} 帧 · "
                            f"{'左手→已镜像' if r.left_handed else '右手'} · 推理 {r.infer_ms:.0f} ms")
        if r.alternatives:
            self.alts.setText("各倍速对比：" + "  ·  ".join(
                f"{s:g}x {t or '∅'}" for s, t in r.alternatives.items()))
        self.history.insertItem(0, f"{datetime.now():%H:%M:%S}  [{source}]  {r.speed:g}x  {r.text}")
        self._ready()

    def _show_word(self, r: WM.WordResult, source: str):
        if r.frames_used == 0:
            self._reset_result("（没有检测到人）")
            self.status.setText("请确认上半身和手在画面内、光线充足")
            return
        low = r.prob < LOW_CONF
        self.result.setText(WM.pretty(r.word) + (" ?" if low else ""))
        self.detail.setText(f"置信度 {r.prob:.0%} · {r.frames_used} 帧 · 推理 {r.infer_ms:.0f} ms"
                            + ("（低置信度：这个手势可能不在词表里）" if low else ""))
        self.alts.setText("候选：" + "  ·  ".join(f"{WM.pretty(w)} {p:.0%}" for w, p in r.top))
        self.history.insertItem(0, f"{datetime.now():%H:%M:%S}  [{source}]  单词  "
                                   f"{WM.pretty(r.word)} ({r.prob:.0%})")
        self._ready()

    def _ready(self):
        if self.source == "video":
            self.status.setText("就绪：空格标记片段，或「自动切分」")
        elif self.cont_cb.isChecked():
            self.status.setText("连续识别中：举手比划，放下手结束一个词")
        else:
            self.status.setText("就绪：按「开始录制」或空格键")

    @Slot(str)
    def on_status(self, msg: str):
        self.status.setText(msg)
        if msg.startswith("就绪"):
            self.record_btn.setEnabled(True)
        if "自动停止" in msg and self.recording:
            self.recording = False
            self.update_record_btn()

    @Slot(str)
    def on_failed(self, msg: str):
        self.status.setText(msg)
        QMessageBox.critical(self, "错误", msg)

    def closeEvent(self, event):
        self.worker.shutdown()
        self.worker.wait(3000)
        super().closeEvent(event)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--camera", type=int, default=0, help="camera index (default 0)")
    args = parser.parse_args()
    missing = [p for p in (P.MLPACKAGE_PATH, P.HOLISTIC_TASK_PATH, WM.ISLR_MODEL_PATH,
                           WM.ISLR_MAP_PATH) if not p.exists()]
    if missing:
        print("缺少模型文件，请先运行: python download_models.py")
        sys.exit(1)
    app = QApplication(sys.argv)
    win = MainWindow(args.camera)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
