"""Automatic sign segmentation and frame-rate normalisation.

Segmentation relies on the rest pose: between signs the signer lowers the hands. The
activity signal is the height of the higher wrist relative to the body (pose landmarks,
0 = hip level, 1 = shoulder level); a sign is a stretch where it stays raised. Hysteresis
thresholds plus minimum-duration / gap-merging rules make it robust to jitter.

Where the hands rest depends on posture: hanging by the sides when standing (~0), in the
lap when seated (~0.1), on a desk (~0.3-0.45, right at the fixed thresholds). So the
segmenter learns the rest height: whenever both hands (wrists and fingertips) stay still for STILL_S while low
(below REST_MAX), that height becomes the rest level and the thresholds sit above it. On
the 61 test clips (60 WLASL + demo), no sign was ever held that still that low that long.
Wrists out of the frame with no hand detected also count as resting (laptop webcams often
don't see a desk).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

from landmarks import LEFT_HAND, POSE, RIGHT_HAND

TARGET_FPS = 30.0   # both models were trained on ~30 fps phone video

# MediaPipe pose indices
L_SHOULDER, R_SHOULDER, L_WRIST, R_WRIST, L_HIP, R_HIP = 11, 12, 15, 16, 23, 24
FINGERTIPS = [4, 8, 12, 16, 20]   # within each 21-point hand


@dataclass
class SegmentParams:
    enter: float = 0.35      # start a sign when the wrist rises above this height ...
    exit: float = 0.25       # ... end it when it drops below this one
    enter_above_rest: float = 0.2   # ... or this far above the learned rest height
    exit_above_rest: float = 0.1
    min_dur: float = 0.35    # seconds; shorter blips are ignored
    merge_gap: float = 0.25  # seconds; closer segments are merged into one
    pad: float = 0.12        # seconds of context added on both sides
    still_s: float = 0.8     # wrists and fingertips still this long ...
    still_tol: float = 0.15  # ... (moved less than this many shoulder widths) ...
    rest_max: float = 0.45   # ... below this height -> the hands are resting there


def wrist_height(lm: np.ndarray) -> np.ndarray:
    """(T, 543, 3) -> (T,) height of the higher wrist: 0 = hips, 1 = shoulders.
    Falls back to "is any hand detected" (0/1) where the pose is missing."""
    pose = lm[:, POSE]
    with np.errstate(invalid="ignore"), _quiet():
        shoulder = np.nanmean(pose[:, [L_SHOULDER, R_SHOULDER], 1], axis=1)
        hip = np.nanmean(pose[:, [L_HIP, R_HIP], 1], axis=1)
        wrist = np.nanmin(pose[:, [L_WRIST, R_WRIST], 1], axis=1)   # image y grows downward
        height = (hip - wrist) / (hip - shoulder)
    hand = _has_hand(lm)
    return np.where(np.isfinite(height), height, hand.astype(float))


def height_to_y(points: np.ndarray, height: float) -> float | None:
    """Image y (0-1) of a given wrist height in one frame, for drawing the thresholds."""
    pose = points[POSE]
    with _quiet():
        shoulder = float(np.nanmean(pose[[L_SHOULDER, R_SHOULDER], 1]))
        hip = float(np.nanmean(pose[[L_HIP, R_HIP], 1]))
    if not (np.isfinite(shoulder) and np.isfinite(hip)):
        return None
    return hip - height * (hip - shoulder)


def _has_hand(lm: np.ndarray) -> np.ndarray:
    return np.isfinite(lm[:, LEFT_HAND, 0]).any(1) | np.isfinite(lm[:, RIGHT_HAND, 0]).any(1)


class OnlineSegmenter:
    """Causal segmentation for live use (camera, or a video while it plays).

    Feed frames one at a time with push(); it returns a finished segment (landmarks and
    timestamps) once the hands have been lowered for long enough, otherwise None.
    info() describes the current state for display (rest / signing / ending, thresholds).
    """

    def __init__(self, params: SegmentParams | None = None, smooth_s: float = 0.1):
        self.p = params or SegmentParams()
        self.smooth_s = smooth_s
        self.rest = 0.0                       # learned rest height (kept across reset())
        self.rest_learned = False
        self.ends = 0                         # signs ended so far (kept or not)
        self.last_end: dict | None = None     # {"t", "kept", "why"} of the latest end
        self.reset()

    def reset(self):
        self._hist: deque = deque()           # recent (t, points, height, motion points)
        self._seg: list[tuple[float, np.ndarray]] = []
        self._seg_max = -np.inf
        self.active = False
        self._exit_t: float | None = None
        self._t_first: float | None = None
        self.height = float("nan")
        self.out_of_frame = False
        self.still = False

    # --- thresholds ------------------------------------------------------------------
    @property
    def enter(self) -> float:
        return max(self.p.enter, self.rest + self.p.enter_above_rest)

    @property
    def exit(self) -> float:
        return max(self.p.exit, self.rest + self.p.exit_above_rest)

    @property
    def state(self) -> str:
        if not self.active:
            return "rest"
        return "ending" if self._exit_t is not None else "signing"

    def info(self) -> dict:
        h = self.height
        return {"state": self.state, "height": None if not np.isfinite(h) else round(h, 3),
                "enter": round(self.enter, 3), "exit": round(self.exit, 3),
                "rest": round(self.rest, 3), "rest_learned": self.rest_learned,
                "still": self.still, "out_of_frame": self.out_of_frame,
                "ends": self.ends, "last_end": self.last_end}

    def current(self) -> tuple[np.ndarray, np.ndarray] | None:
        """Landmarks/timestamps of the sign in progress (for live partial results)."""
        if not self.active or not self._seg:
            return None
        return np.stack([f for _, f in self._seg]), np.array([t for t, _ in self._seg])

    def flush(self):
        """End of stream: return the sign in progress (if long enough) and reset."""
        seg = self._seg if self.active else []
        self.reset()
        if seg and seg[-1][0] - seg[0][0] >= self.p.min_dur:
            return np.stack([f for _, f in seg]), np.array([t for t, _ in seg])
        return None

    # --- per frame -------------------------------------------------------------------
    def _motion_points(self, points: np.ndarray):
        """Both wrists plus the fingertips of each detected hand, in shoulder widths.
        Fingertips matter: some signs (e.g. "book") barely move the wrists."""
        pose = points[POSE]
        sw = abs(float(pose[L_SHOULDER, 0] - pose[R_SHOULDER, 0]))
        wrists = pose[[L_WRIST, R_WRIST], :2]
        if not (np.isfinite(sw) and sw > 1e-3 and np.all(np.isfinite(wrists))):
            return None
        tips = np.concatenate([points[LEFT_HAND][FINGERTIPS, :2], points[RIGHT_HAND][FINGERTIPS, :2]])
        return np.concatenate([wrists, tips]).astype(np.float64) / sw

    def _still_since(self, t: float) -> float | None:
        """Start of the window if the hands moved < still_tol over the last still_s."""
        p = self.p
        win = [x for x in self._hist if t - x[0] <= p.still_s and x[3] is not None]
        if not win or t - win[0][0] < p.still_s * 0.8:
            return None
        w = np.stack([x[3] for x in win])
        with _quiet():
            moved = np.nanmax(np.nanmax(w, 0) - np.nanmin(w, 0))
        if not moved < p.still_tol:
            return None
        return win[0][0]

    def push(self, points: np.ndarray, t: float):
        p = self.p
        h = float(wrist_height(points[None])[0])
        if self._t_first is None:
            self._t_first = t
        pose = points[POSE]
        self.out_of_frame = bool(np.all(pose[[L_WRIST, R_WRIST], 1] > 1.0)
                                 and not _has_hand(points[None])[0])
        self._hist.append((t, points, h, self._motion_points(points)))
        keep = max(p.pad, self.smooth_s, p.still_s) + 0.05
        while self._hist and t - self._hist[0][0] > keep:
            self._hist.popleft()
        recent = [x[2] for x in self._hist if t - x[0] <= self.smooth_s and np.isfinite(x[2])]
        hs = float(np.mean(recent)) if recent else float("nan")
        self.height = hs
        if self.out_of_frame:
            hs = min(hs, self.exit - 0.01) if np.isfinite(hs) else self.exit - 0.01

        # learn the rest height: lower at once, raise only when the hands are parked
        if np.isfinite(hs) and not self.out_of_frame and hs < self.rest:
            self.rest = hs
        since = self._still_since(t)
        self.still = since is not None
        parked = since is not None and np.isfinite(hs) and hs < p.rest_max
        if parked:
            win = [x[2] for x in self._hist if x[0] >= since and np.isfinite(x[2])]
            self.rest, self.rest_learned = float(np.mean(win)), True

        if not self.active:
            # In the first still_s of a stream the rest height is unknown: a wrist at desk
            # height must not start a sign yet, only one clearly above it.
            warm = self.rest_learned or t - self._t_first >= p.still_s
            if hs > self.enter and not parked and (warm or hs > p.rest_max + 0.1):
                self.active, self._exit_t, self._seg_max = True, None, hs
                # pre-roll: from where the wrist crossed the start line, minus `pad`
                below = [tt for tt, _, hh, _ in self._hist if hh <= self.enter]
                t0 = min(below[-1] if below else t, t) - p.pad
                self._seg = [(tt, f) for tt, f, _, _ in self._hist if tt >= t0]
            return None

        self._seg.append((t, points))
        if parked and self._exit_t is None:
            self._exit_t = since                     # hands were put down `since` ago
        elif hs > self.enter:
            self._exit_t = None                      # (still) signing; cancels a pending end
            self._seg_max = max(self._seg_max, hs)
        elif hs < self.exit and self._exit_t is None:
            self._exit_t = t
        if self._exit_t is not None and t - self._exit_t >= max(p.merge_gap, p.pad):
            seg = [(tt, f) for tt, f in self._seg if tt <= self._exit_t + p.pad]
            peak, end_t = self._seg_max, self._exit_t
            self.active, self._seg, self._exit_t = False, [], None
            self.ends += 1
            # a "sign" that never rose above the (re-learned) start line was just the
            # hands moving to where they rest, e.g. onto a desk
            if peak <= self.enter:
                why = "moved_to_rest"
            elif not seg or seg[-1][0] - seg[0][0] < p.min_dur + p.pad:
                why = "too_short"
            else:
                why = "sign"
            self.last_end = {"t": round(end_t, 3), "kept": why == "sign", "why": why}
            if why == "sign":
                return np.stack([f for _, f in seg]), np.array([tt for tt, _ in seg])
        return None


def segment_signs(lm: np.ndarray, ts: np.ndarray,
                  params: SegmentParams | None = None) -> list[tuple[int, int]]:
    """(T, 543, 3) landmarks + (T,) timestamps in seconds -> [(first, last)] frame indices.
    Runs the online segmenter over the recording, so both give the same cuts."""
    seg = OnlineSegmenter(params)
    out = []

    def add(done):
        if done is not None:
            a = int(np.searchsorted(ts, done[1][0]))
            b = int(np.searchsorted(ts, done[1][-1]))
            out.append((a, min(b, len(ts) - 1)))

    for i in range(len(lm)):
        add(seg.push(lm[i], float(ts[i])))
    add(seg.flush())
    return out


def resample(lm: np.ndarray, ts: np.ndarray, fps: float = TARGET_FPS) -> np.ndarray:
    """Pick the nearest frame on a regular `fps` grid (handles variable frame rate and
    60 fps phone video). Never upsamples."""
    if len(lm) < 2:
        return lm
    src_fps = (len(ts) - 1) / max(ts[-1] - ts[0], 1e-6)
    if src_fps <= fps * 1.1:
        return lm
    grid = np.arange(ts[0], ts[-1] + 1e-9, 1.0 / fps)
    idx = np.clip(np.searchsorted(ts, grid), 0, len(ts) - 1)
    prev = np.clip(idx - 1, 0, len(ts) - 1)
    idx = np.where(np.abs(ts[prev] - grid) < np.abs(ts[idx] - grid), prev, idx)
    return lm[idx]


class _quiet:
    """Silence numpy's 'Mean of empty slice' warnings for all-NaN rows."""
    def __enter__(self):
        import warnings
        self._w = warnings.catch_warnings()
        self._w.__enter__()
        warnings.simplefilter("ignore", RuntimeWarning)

    def __exit__(self, *exc):
        self._w.__exit__(*exc)
