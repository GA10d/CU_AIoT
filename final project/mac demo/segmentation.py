"""Automatic sign segmentation and frame-rate normalisation.

Segmentation relies on the rest pose: between signs the signer lowers the hands. The
activity signal is the height of the higher wrist relative to the body (pose landmarks,
0 = hip level, 1 = shoulder level); a sign is a stretch where it stays raised. Hysteresis
thresholds plus minimum-duration / gap-merging rules make it robust to jitter.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from asl_pipeline import LEFT_HAND, POSE, RIGHT_HAND

TARGET_FPS = 30.0   # both models were trained on ~30 fps phone video

# MediaPipe pose indices
L_SHOULDER, R_SHOULDER, L_WRIST, R_WRIST, L_HIP, R_HIP = 11, 12, 15, 16, 23, 24


@dataclass
class SegmentParams:
    enter: float = 0.35      # start a sign when the wrist rises above this height
    exit: float = 0.25       # end it when the wrist drops below this height
    min_dur: float = 0.35    # seconds; shorter blips are ignored
    merge_gap: float = 0.25  # seconds; closer segments are merged into one
    pad: float = 0.12        # seconds of context added on both sides


def wrist_height(lm: np.ndarray) -> np.ndarray:
    """(T, 543, 3) -> (T,) height of the higher wrist: 0 = hips, 1 = shoulders.
    Falls back to "is any hand detected" (0/1) where the pose is missing."""
    pose = lm[:, POSE]
    with np.errstate(invalid="ignore"), _quiet():
        shoulder = np.nanmean(pose[:, [L_SHOULDER, R_SHOULDER], 1], axis=1)
        hip = np.nanmean(pose[:, [L_HIP, R_HIP], 1], axis=1)
        wrist = np.nanmin(pose[:, [L_WRIST, R_WRIST], 1], axis=1)   # image y grows downward
        height = (hip - wrist) / (hip - shoulder)
    hand = (np.isfinite(lm[:, LEFT_HAND, 0]).any(1) | np.isfinite(lm[:, RIGHT_HAND, 0]).any(1))
    return np.where(np.isfinite(height), height, hand.astype(float))


def segment_signs(lm: np.ndarray, ts: np.ndarray,
                  params: SegmentParams | None = None) -> list[tuple[int, int]]:
    """(T, 543, 3) landmarks + (T,) timestamps in seconds -> [(first, last)] frame indices."""
    p = params or SegmentParams()
    h = _smooth(wrist_height(lm), ts, 0.1)
    raw, start, active = [], 0, False
    for i, v in enumerate(h):
        if not active and v > p.enter:
            active, start = True, i
        elif active and v < p.exit:
            active = False
            raw.append([start, i - 1])
    if active:
        raw.append([start, len(h) - 1])

    merged: list[list[int]] = []
    for s, e in raw:
        if merged and ts[s] - ts[merged[-1][1]] < p.merge_gap:
            merged[-1][1] = e
        else:
            merged.append([s, e])
    out = []
    for s, e in merged:
        if ts[e] - ts[s] < p.min_dur:
            continue
        s = int(np.searchsorted(ts, ts[s] - p.pad))
        e = int(np.searchsorted(ts, ts[e] + p.pad, side="right") - 1)
        out.append((s, min(e, len(ts) - 1)))
    return out


class OnlineSegmenter:
    """Causal version of segment_signs for live use (camera, or a video while it plays).

    Feed frames one at a time with push(); it returns a finished segment (landmarks and
    timestamps) once the hands have been lowered for long enough, otherwise None.
    """

    def __init__(self, params: SegmentParams | None = None, smooth_s: float = 0.1):
        self.p = params or SegmentParams()
        self.smooth_s = smooth_s
        self.reset()

    def reset(self):
        self._hist: list[tuple[float, np.ndarray, float]] = []   # recent (t, points, height)
        self._seg: list[tuple[float, np.ndarray]] = []
        self.active = False
        self._exit_t: float | None = None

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

    def push(self, points: np.ndarray, t: float):
        p = self.p
        h = float(wrist_height(points[None])[0])
        self._hist.append((t, points, h))
        while self._hist and t - self._hist[0][0] > max(p.pad, self.smooth_s) + 0.05:
            self._hist.pop(0)
        recent = [x[2] for x in self._hist if t - x[0] <= self.smooth_s]
        hs = float(np.mean(recent))

        if not self.active:
            if hs > p.enter:   # start, with `pad` seconds of pre-roll
                self.active, self._exit_t = True, None
                self._seg = [(tt, f) for tt, f, _ in self._hist if t - tt <= p.pad]
            return None

        self._seg.append((t, points))
        if hs > p.enter:
            self._exit_t = None                      # (still) signing; cancels a pending end
        elif hs < p.exit and self._exit_t is None:
            self._exit_t = t
        if self._exit_t is not None and t - self._exit_t >= max(p.merge_gap, p.pad):
            seg = [(tt, f) for tt, f in self._seg if tt <= self._exit_t + p.pad]
            self.active, self._seg, self._exit_t = False, [], None
            if seg and seg[-1][0] - seg[0][0] >= p.min_dur + p.pad:
                return np.stack([f for _, f in seg]), np.array([tt for tt, _ in seg])
        return None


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


def _smooth(x: np.ndarray, ts: np.ndarray, window_s: float) -> np.ndarray:
    if len(x) < 3:
        return x
    fps = (len(ts) - 1) / max(ts[-1] - ts[0], 1e-6)
    k = max(1, int(round(window_s * fps)))
    return np.convolve(np.pad(x, (k // 2, k - 1 - k // 2), mode="edge"), np.ones(k) / k, "valid")


class _quiet:
    """Silence numpy's 'Mean of empty slice' warnings for all-NaN rows."""
    def __enter__(self):
        import warnings
        self._w = warnings.catch_warnings()
        self._w.__enter__()
        warnings.simplefilter("ignore", RuntimeWarning)

    def __exit__(self, *exc):
        self._w.__exit__(*exc)
