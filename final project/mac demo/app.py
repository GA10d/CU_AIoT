"""ASL fingerspelling demo GUI (macOS webcam -> MediaPipe Holistic -> CTC model -> text).

Run:  python app.py            (Space = start/stop recording)
      python app.py --camera 1 (pick another camera)
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import Qt, QThread, Signal, Slot
from PySide6.QtGui import QFont, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QListWidget, QMainWindow,
    QMessageBox, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

import asl_pipeline as P

RECORDINGS_DIR = P.ROOT / "recordings"
LIVE_DECODE_EVERY = 10  # frames between provisional decodes while recording

HAND_CONNECTIONS = [
    (0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10),
    (10, 11), (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (17, 18),
    (18, 19), (19, 20), (0, 17),
]


class CameraWorker(QThread):
    """Owns the camera, MediaPipe and the Core ML model; all ML runs on this thread."""

    frame_ready = Signal(QImage, float, bool)          # image, fps, hand detected
    partial_text = Signal(str, int)                    # provisional text, frames recorded
    final_result = Signal(object)                      # DecodeResult
    file_result = Signal(str, object)                  # path, DecodeResult
    status = Signal(str)
    failed = Signal(str)

    def __init__(self, camera_index: int):
        super().__init__()
        self.camera_index = camera_index
        self._running = True
        self._recording = False
        self._stop_requested = False
        self._file_requests: list[str] = []
        self.live_decode = True
        self.draw_landmarks = True
        self.save_recordings = False
        self.speed = 1.0
        self._buffer: list[P.LandmarkFrame] = []
        self._writer = None
        self._rec_name = ""

    # ---- commands from the GUI thread (simple flags; read on the worker thread) ----
    def start_recording(self):
        self._buffer = []
        self._stop_requested = False
        self._recording = True

    def stop_recording(self):
        self._stop_requested = True

    def decode_file(self, path: str):
        self._file_requests.append(path)

    def shutdown(self):
        self._running = False

    # ---- worker loop ----
    def run(self):
        try:
            self.status.emit("加载模型…")
            model = P.FingerspellingModel()
            extractor = P.HolisticExtractor()
        except Exception as e:  # noqa: BLE001
            self.failed.emit(f"模型加载失败：{e}")
            return

        cap = cv2.VideoCapture(self.camera_index, cv2.CAP_AVFOUNDATION)
        if not cap.isOpened():
            self.failed.emit("无法打开摄像头。请在 系统设置 → 隐私与安全性 → 相机 中允许"
                             "运行本程序的终端（Terminal / iTerm / VS Code）访问相机，然后重启程序。")
            return
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        self.status.emit("就绪：按「开始录制」或空格键")

        t_start = time.monotonic()
        fps, last = 0.0, time.monotonic()
        while self._running:
            while self._file_requests:
                path = self._file_requests.pop(0)
                self.status.emit(f"正在识别视频文件：{Path(path).name} …")
                try:
                    # A fresh extractor: VIDEO mode needs its own monotonically rising timestamps.
                    result = P.decode_with_alternatives(model, P.load_landmarks(path), self.speed)
                    self.file_result.emit(path, result)
                except Exception as e:  # noqa: BLE001
                    self.status.emit(f"视频识别失败：{e}")

            ok, bgr = cap.read()
            if not ok:
                self.msleep(10)
                continue
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            ts = int((time.monotonic() - t_start) * 1000)
            lm = extractor.process(rgb, ts)   # raw (un-mirrored) frame, like the training data

            if self._recording:
                self._buffer.append(lm)
                if self.save_recordings:
                    self._write_video(bgr)
                n = len(self._buffer)
                if self.live_decode and n % LIVE_DECODE_EVERY == 0:
                    r = model.decode_frames(P.frames_to_array(P.trim_to_hands(self._buffer)),
                                            self.speed)
                    self.partial_text.emit(r.text, n)
                elif n % LIVE_DECODE_EVERY == 0:
                    self.partial_text.emit("", n)
                hand_frames = sum(f.has_any for f in self._buffer)
                if hand_frames >= P.WINDOW * self.speed:  # model window is 768 frames after speed-up
                    self.status.emit(f"已达到模型上限 {P.WINDOW} 帧（{self.speed:g}x 后），自动停止")
                    self._stop_requested = True

            if self._recording and self._stop_requested:
                self._recording = False
                self._finish_recording(model)

            now = time.monotonic()
            fps = 0.9 * fps + 0.1 * (1.0 / max(now - last, 1e-3))
            last = now
            self.frame_ready.emit(self._render(rgb, lm), fps, lm.has_hand)

        cap.release()
        extractor.close()
        self._close_writer()

    def _finish_recording(self, model: P.FingerspellingModel):
        frames = P.trim_to_hands(self._buffer)
        result = P.decode_with_alternatives(model, P.frames_to_array(frames), self.speed)
        if self.save_recordings and self._rec_name:
            np.save(RECORDINGS_DIR / f"{self._rec_name}_landmarks.npy",
                    P.frames_to_array(self._buffer))
        self._close_writer()
        self.final_result.emit(result)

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

    def _render(self, rgb: np.ndarray, lm: P.LandmarkFrame) -> QImage:
        img = np.ascontiguousarray(rgb[:, ::-1])  # mirror for display only
        h, w = img.shape[:2]
        if self.draw_landmarks:
            for sl, color in ((P.LEFT_HAND, (80, 200, 255)), (P.RIGHT_HAND, (255, 140, 60))):
                pts = lm.points[sl]
                if not np.isfinite(pts).all():
                    continue
                xy = np.stack([(1 - pts[:, 0]) * w, pts[:, 1] * h], -1).astype(int)
                for a, b in HAND_CONNECTIONS:
                    cv2.line(img, tuple(xy[a]), tuple(xy[b]), color, 2, cv2.LINE_AA)
                for p in xy:
                    cv2.circle(img, tuple(p), 3, (255, 255, 255), -1, cv2.LINE_AA)
        if self._recording:
            cv2.circle(img, (30, 30), 12, (230, 40, 40), -1, cv2.LINE_AA)
            cv2.putText(img, f"REC {len(self._buffer)}", (50, 40), cv2.FONT_HERSHEY_SIMPLEX,
                        0.9, (230, 40, 40), 2, cv2.LINE_AA)
        return QImage(img.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


class MainWindow(QMainWindow):
    def __init__(self, camera_index: int):
        super().__init__()
        self.setWindowTitle("ASL Fingerspelling Demo")
        self.resize(1280, 720)

        self.video = QLabel("正在打开摄像头…")
        self.video.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video.setMinimumSize(640, 360)
        self.video.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.video.setStyleSheet("background:#111; color:#aaa;")

        self.result = QLabel("—")
        self.result.setWordWrap(True)
        self.result.setFont(QFont("Menlo", 30, QFont.Weight.Bold))
        self.result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.result.setMinimumHeight(120)
        self.detail = QLabel("")
        self.detail.setStyleSheet("color:#888;")
        self.status = QLabel("启动中…")
        self.status.setWordWrap(True)
        self.fps = QLabel("")
        self.fps.setStyleSheet("color:#888;")

        self.record_btn = QPushButton("● 开始录制 (Space)")
        self.record_btn.setMinimumHeight(48)
        self.record_btn.setEnabled(False)
        self.record_btn.clicked.connect(self.toggle_recording)
        open_btn = QPushButton("打开视频文件识别…")
        open_btn.clicked.connect(self.open_file)
        clear_btn = QPushButton("清空历史")

        self.speed_box = QComboBox()
        for s in P.SPEEDS:
            self.speed_box.addItem(f"{s:g}x" + ("（原速）" if s == 1.0 else ""), s)
        self.speed_box.setToolTip("模型按母语者速度训练（每个字母约 0.2–0.35 秒）。\n"
                                  "比得慢、出现重复字母（如 caaat）时调高倍速。")
        self.speed_box.currentIndexChanged.connect(self.on_speed_changed)
        speed_row = QHBoxLayout()
        speed_row.addWidget(QLabel("加速（比得慢就调高）"))
        speed_row.addWidget(self.speed_box, 1)
        self.alts = QLabel("")
        self.alts.setWordWrap(True)
        self.alts.setStyleSheet("color:#888;")
        self.last_result: P.DecodeResult | None = None

        self.live_cb = QCheckBox("录制时实时显示识别结果")
        self.live_cb.setChecked(True)
        self.lm_cb = QCheckBox("显示手部关键点")
        self.lm_cb.setChecked(True)
        self.save_cb = QCheckBox("保存录像和关键点到 recordings/")

        self.history = QListWidget()
        clear_btn.clicked.connect(self.history.clear)

        side = QVBoxLayout()
        side.addWidget(QLabel("识别结果"))
        side.addWidget(self.result)
        side.addWidget(self.detail)
        side.addWidget(self.alts)
        side.addWidget(self.record_btn)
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
        side_w.setFixedWidth(380)

        root = QHBoxLayout()
        root.addWidget(self.video, 1)
        root.addWidget(side_w)
        central = QWidget()
        central.setLayout(root)
        self.setCentralWidget(central)

        QShortcut(QKeySequence(Qt.Key.Key_Space), self, activated=self.toggle_recording)

        self.recording = False
        self.worker = CameraWorker(camera_index)
        self.worker.frame_ready.connect(self.on_frame)
        self.worker.partial_text.connect(self.on_partial)
        self.worker.final_result.connect(self.on_result)
        self.worker.file_result.connect(self.on_file_result)
        self.worker.status.connect(self.on_status)
        self.worker.failed.connect(self.on_failed)
        self.live_cb.toggled.connect(lambda v: setattr(self.worker, "live_decode", v))
        self.lm_cb.toggled.connect(lambda v: setattr(self.worker, "draw_landmarks", v))
        self.save_cb.toggled.connect(lambda v: setattr(self.worker, "save_recordings", v))
        self.worker.start()

    @Slot()
    def toggle_recording(self):
        if not self.record_btn.isEnabled():
            return
        if not self.recording:
            self.recording = True
            self.worker.start_recording()
            self.record_btn.setText("■ 停止并识别 (Space)")
            self.result.setText("…")
            self.detail.setText("")
            self.status.setText("录制中：请在镜头前拼写，结束后再按一次")
        else:
            self.recording = False
            self.worker.stop_recording()
            self.record_btn.setText("● 开始录制 (Space)")
            self.status.setText("识别中…")

    @Slot()
    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择手语视频", str(P.ROOT),
                                              "Video (*.mp4 *.mov *.avi *.mkv *.webm)")
        if path:
            self.worker.decode_file(path)

    @Slot(QImage, float, bool)
    def on_frame(self, img: QImage, fps: float, hand: bool):
        pix = QPixmap.fromImage(img).scaled(self.video.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation)
        self.video.setPixmap(pix)
        self.fps.setText(f"{fps:4.1f} FPS · 手部{'已检测到' if hand else '未检测到'}")

    @Slot(str, int)
    def on_partial(self, text: str, n: int):
        if self.recording:
            if text:
                self.result.setText(text)
            self.detail.setText(f"已录制 {n} 帧")

    @Slot(object)
    def on_result(self, r: P.DecodeResult):
        self.recording = False
        self.record_btn.setText("● 开始录制 (Space)")
        self._show(r, "摄像头")

    @Slot(str, object)
    def on_file_result(self, path: str, r: P.DecodeResult):
        self._show(r, Path(path).name)

    def _show(self, r: P.DecodeResult, source: str):
        self.last_result = None
        self.alts.setText("")
        if r.frames_used == 0:
            self.result.setText("（没有检测到手）")
            self.detail.setText("")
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
        self.status.setText("就绪：按「开始录制」或空格键")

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

    @Slot(str)
    def on_status(self, msg: str):
        self.status.setText(msg)
        if msg.startswith("就绪"):
            self.record_btn.setEnabled(True)
        if "自动停止" in msg and self.recording:
            self.recording = False
            self.record_btn.setText("● 开始录制 (Space)")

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
    missing = [p for p in (P.MLPACKAGE_PATH, P.HOLISTIC_TASK_PATH) if not p.exists()]
    if missing:
        print("缺少模型文件，请先运行: python download_models.py")
        sys.exit(1)
    app = QApplication(sys.argv)
    win = MainWindow(args.camera)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
