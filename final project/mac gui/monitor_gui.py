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
"""

from __future__ import annotations

import io
import json
import math
import sys
import time
import urllib.error
import urllib.request
from collections import deque

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSettings, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPalette, QPen
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
                               QPushButton, QSizePolicy, QSplitter, QVBoxLayout, QWidget)

import skeleton as S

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
SEG_STYLE = {0: ("手已放下 · 等待下一个手势", C_REST), 1: ("比划中", C_SIGN),
             2: ("手放下了 · 确认中…", C_END)}
DEFAULT_ENTER = 0.35              # server defaults; higher means it learned a raised rest
STREAM_REASONS = {"reset": "设备开始或重连", "idle": "超过 5 秒没收到数据", "clock": "设备时间倒退",
                  "first": "第一次收到这台设备"}
DROP_REASONS = {"too_short": "动作太短，忽略", "moved_to_rest": "只是把手放到休息位置，忽略"}
NO_SEG = (-1, float("nan"), float("nan"), float("nan"))


# --------------------------------------------------------------------------------------
# Network: poll the server's monitor feed
# --------------------------------------------------------------------------------------

class FeedWorker(QThread):
    frames = Signal(object, object, object, object)   # clip, ts, landmarks (N, 543, 3), seg (N, 4)
    results = Signal(list, bool)                 # results, is_initial_history
    partial = Signal(dict)                       # device -> partial guess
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
        while not self._stop:
            t0 = time.time()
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
                self.status.emit(False, f"连接失败：{getattr(e, 'reason', e)}")
                for _ in range(10):
                    if self._stop:
                        return
                    time.sleep(0.1)
                continue

            if time.time() - t_count >= 1.0:
                fps = n_frames / (time.time() - t_count)
                n_frames, t_count = 0, time.time()
                self.status.emit(True, f"已连接 · 收到 {fps:4.1f} 帧/秒 · 往返 {rtt * 1000:.0f} ms")
            time.sleep(max(0.0, POLL_INTERVAL - (time.time() - t0)))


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
        self.flash_text, self.flash_color, self.flash_until = "", C_TEXT, 0.0
        self.setMinimumSize(480, 360)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_frame(self, lm: np.ndarray, seg=NO_SEG):
        state, prev = int(seg[0]), int(self.seg[0])
        if prev in (1, 2) and state == 0:
            self.flash("手已放下 → 识别这个手势", C_REST, 1.2)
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
        qp.setPen(QPen(C_GRID, 1))
        qp.setBrush(Qt.NoBrush)
        qp.drawRect(r)

        def to_xy(p):
            x = 1.0 - p[0] if self.mirror else p[0]
            return QPointF(r.left() + x * r.width(), r.top() + p[1] * r.height())

        lm = self.frame
        idle = time.time() - self.last_update > IDLE_AFTER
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
            qp.drawText(r, Qt.AlignCenter, "等待数据…" if lm is None else "（没有新数据）")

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
        text, color = SEG_STYLE.get(int(state), ("", C_DIM))

        if np.isfinite(sh) and np.isfinite(hip):
            for thr, label, c in ((enter, "开始线：手腕高过它 = 开始比划", C_SIGN),
                                  (exit_, "放下线：手腕低于它 = 手放下", C_END)):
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
        for v, name in ((1.0, "肩"), (0.0, "臀")):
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
                        "手放得比较高（坐着/桌面），切分线已自动调高")


class HandView(QWidget):
    """One hand in 3-D (MediaPipe z), drag to rotate, double-click to reset."""

    def __init__(self, title: str, color: QColor):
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
        qp.drawText(QRectF(8, 4, self.width() - 16, 20), Qt.AlignLeft, self.title)
        fresh = self.pts is not None and time.time() - self.seen < 0.5
        if self.pts is None or not fresh:
            qp.setPen(C_DIM)
            qp.setFont(font(11))
            qp.drawText(self.rect(), Qt.AlignCenter, "未检测到")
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
                    "拖动旋转 · 双击复位")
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
    def __init__(self, server: str | None):
        super().__init__()
        self.setWindowTitle("ASL 服务器监视器")
        self.resize(1280, 800)
        self.settings = QSettings("CU_AIoT", "asl-monitor")
        server = server or self.settings.value("server", DEFAULT_SERVER)

        # top bar
        self.url = QLineEdit(server)
        self.connect_btn = QPushButton("连接")
        self.connect_btn.clicked.connect(self.reconnect)
        self.url.returnPressed.connect(self.reconnect)
        self.conn_label = QLabel("未连接")
        self.aspect = QComboBox()
        self.aspect.addItems(["4:3", "16:9", "9:16", "3:4"])
        self.aspect.currentTextChanged.connect(self._set_aspect)
        self.mirror = QCheckBox("镜像显示")
        self.mirror.setChecked(True)
        self.mirror.toggled.connect(self._set_mirror)
        self.face = QCheckBox("显示脸部")
        self.face.setChecked(True)
        self.face.toggled.connect(lambda v: setattr(self.view, "show_face", v))
        self.segcheck = QCheckBox("显示切分线")
        self.segcheck.setChecked(True)
        self.segcheck.toggled.connect(self._set_show_seg)
        top = QHBoxLayout()
        top.addWidget(QLabel("服务器"))
        top.addWidget(self.url, 1)
        top.addWidget(self.connect_btn)
        top.addWidget(self.conn_label, 1)
        top.addWidget(QLabel("画面比例"))
        top.addWidget(self.aspect)
        top.addWidget(self.mirror)
        top.addWidget(self.face)
        top.addWidget(self.segcheck)

        # left: body view + caption strip
        self.view = SkeletonView()
        self.caption = QLabel("")
        self.caption.setWordWrap(True)
        self.caption.setTextFormat(Qt.RichText)
        self.caption.setStyleSheet("font-size: 20px; padding: 6px; background: #1d2026; color: #eee;")
        self.caption.setMinimumHeight(48)
        left = QVBoxLayout()
        left.addWidget(self.view, 1)
        left.addWidget(self.caption)

        # right: hands, result, history
        self.left_hand = HandView("左手（打手语者）", C_LEFT)
        self.right_hand = HandView("右手（打手语者）", C_RIGHT)
        hands = QHBoxLayout()
        hands.addWidget(self.left_hand)
        hands.addWidget(self.right_hand)
        self.word = QLabel("—")
        self.word.setStyleSheet("font-size: 40px; font-weight: bold;")
        self.detail = QLabel("")
        self.detail.setStyleSheet("color: #999;")
        self.bars = TopBars()
        self.history = QListWidget()
        clear = QPushButton("清空字幕和历史")
        clear.clicked.connect(self._clear)
        right = QVBoxLayout()
        right.addLayout(hands, 3)
        right.addWidget(QLabel("识别结果"))
        right.addWidget(self.word)
        right.addWidget(self.detail)
        right.addWidget(self.bars)
        right.addWidget(QLabel("历史"))
        right.addWidget(self.history, 2)
        right.addWidget(clear)

        split = QSplitter()
        lw, rw = QWidget(), QWidget()
        lw.setLayout(left)
        rw.setLayout(right)
        split.addWidget(lw)
        split.addWidget(rw)
        split.setSizes([800, 480])
        root = QVBoxLayout()
        root.addLayout(top)
        root.addWidget(split, 1)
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

        self.worker: FeedWorker | None = None
        self._set_aspect(self.aspect.currentText())
        self.reconnect()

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
        self.conn_label.setText("连接中…")
        self.worker = FeedWorker(server)
        self.worker.frames.connect(self._on_frames)
        self.worker.results.connect(self._on_results)
        self.worker.partial.connect(self._on_partial)
        self.worker.status.connect(self._on_status)
        self.worker.start()

    def _on_status(self, ok: bool, msg: str):
        self.conn_label.setText(msg)
        self.conn_label.setStyleSheet(f"color: {'#5c5' if ok else '#e66'};")

    # --- data in ------------------------------------------------------------------------
    def _on_frames(self, clip, ts, lm, seg):
        now = time.time()
        for c, t, f, sg in zip(clip.tolist(), ts.tolist(), lm, seg):
            self.clip_t0.setdefault(c, t)
            self.clip_wall.setdefault(c, now)
            self.queue.append((c, t, f, sg, now))
        while len(self.queue) > MAX_QUEUE:
            self.queue.popleft()

    def _on_results(self, results: list, initial: bool):
        if initial:   # results from before we connected: history list only
            for r in results:
                self._add_history(r)
            return
        now = time.time()
        for r in results:
            self.pending.append((now, r))

    def _on_partial(self, partial: dict):
        self.partial = partial

    # --- playback -----------------------------------------------------------------------
    def _lag(self, clip: int, t: float, arrived: float, now: float) -> float:
        """How far behind its natural schedule a frame is. The schedule is the clip's own
        timing from when its first frame arrived, but never before the frame itself
        arrived: a whole uploaded sign replays at 1x, a live stream stays near real time."""
        target = max(arrived, self.clip_wall[clip] + (t - self.clip_t0[clip]))
        return now - target

    def _tick(self):
        now = time.time()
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
        label = r.get("label") or "（没有检测到手）"
        low = bool(r.get("low_confidence", True))
        self.word.setText(label + ("?" if low and r.get("word") else ""))
        self.word.setStyleSheet(f"font-size: 40px; font-weight: bold; color: {'#888' if low else '#eee'};")
        self.detail.setText(f"{r.get('prob', 0):.0%} · {r.get('device', '?')} · {r.get('kind', '')}"
                            f" · {r.get('start_s', 0):.1f}–{r.get('end_s', 0):.1f}s"
                            + (" · 置信度低，可能不在词表里" if low and r.get("word") else ""))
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
            return f"新的一段：{STREAM_REASONS.get(r.get('reason'), r.get('reason', ''))}", C_REST
        return DROP_REASONS.get(r.get("why"), "这一段不算手势，忽略"), C_DIM

    def _add_history(self, r: dict):
        stamp = time.strftime("%H:%M:%S", time.localtime(r.get("server_time", time.time())))
        if r.get("kind") == "event":
            text, color = self._event_text(r)
            item = QListWidgetItem(f"{stamp}  {r.get('device', '?'):<8} —— {text} ——")
            item.setForeground(color if r.get("event") == "stream_start" else QColor(110, 110, 110))
            self.history.insertItem(0, item)
            return
        label = r.get("label") or "（没有检测到手）"
        low = bool(r.get("low_confidence", True))
        item = QListWidgetItem(f"{stamp}  {r.get('device', '?'):<8} {label}  {r.get('prob', 0):.0%}")
        if low:
            item.setForeground(QColor(130, 130, 130))
        self.history.insertItem(0, item)
        while self.history.count() > 200:
            self.history.takeItem(self.history.count() - 1)

    # --- options ------------------------------------------------------------------------
    def _set_aspect(self, text: str):
        a, b = (float(v) for v in text.split(":"))
        for w in (self.view, self.left_hand, self.right_hand):
            w.aspect = a / b
            w.update()

    def _set_show_seg(self, on: bool):
        self.view.show_seg = on
        self.view.update()

    def _set_mirror(self, on: bool):
        for w in (self.view, self.left_hand, self.right_hand):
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
    app.setStyle("Fusion")
    app.setPalette(dark_palette())
    win = MainWindow(sys.argv[1] if len(sys.argv) > 1 else None)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
