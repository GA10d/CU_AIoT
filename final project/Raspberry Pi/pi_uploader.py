"""Camera -> MediaPipe Holistic keypoints -> live upload to the ASL cloud server (/stream).

Runs on Windows, macOS and Raspberry Pi OS 64-bit. The server splits the stream into
signs (lower your hands between signs) and sends back one word per sign.

    python pi_uploader.py                              # webcam 0, server from ASL_SERVER or default
    python pi_uploader.py --server http://<VM IP>:5000
    python pi_uploader.py --no-preview                 # headless Raspberry Pi (results printed)
    python pi_uploader.py --picamera                   # Raspberry Pi Camera Module (picamera2)
    python pi_uploader.py --video clip.mp4             # replay a video file instead of a camera

Preview window keys: q / Esc = quit, m = toggle mirror.
"""

from __future__ import annotations

import argparse
import os
import platform
import socket
import sys
import time

import cv2
import numpy as np

from holistic import Holistic
from uploader import StreamUploader

DEFAULT_SERVER = os.environ.get("ASL_SERVER", "http://104.196.110.57:5000")

HAND = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10),
        (10, 11), (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (0, 17),
        (17, 18), (18, 19), (19, 20)]
POSE_UPPER = [(11, 12), (11, 13), (13, 15), (12, 14), (14, 16), (11, 23), (12, 24), (23, 24)]


# --------------------------------------------------------------------------------------
# Frame sources: all return (ok, bgr_frame, timestamp_seconds)
# --------------------------------------------------------------------------------------

class CameraSource:
    def __init__(self, index: int, width: int, height: int, fps: int):
        backend = cv2.CAP_DSHOW if platform.system() == "Windows" else cv2.CAP_ANY  # DSHOW opens much faster
        self.cap = cv2.VideoCapture(index, backend)
        if not self.cap.isOpened():
            raise SystemExit(f"cannot open camera {index} (wrong --camera index, or no permission?)")
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        self.cap.set(cv2.CAP_PROP_FPS, fps)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)   # keep latency low if processing is slow

    def read(self):
        ok, bgr = self.cap.read()
        return ok, bgr, time.monotonic()

    def release(self):
        self.cap.release()


class PiCameraSource:
    """Raspberry Pi Camera Module via picamera2 (sudo apt install python3-picamera2)."""

    def __init__(self, width: int, height: int, fps: int):
        from picamera2 import Picamera2
        self.cam = Picamera2()
        config = self.cam.create_video_configuration(
            main={"size": (width, height), "format": "RGB888"},   # RGB888 = BGR byte order
            controls={"FrameRate": fps})
        self.cam.configure(config)
        self.cam.start()

    def read(self):
        return True, self.cam.capture_array(), time.monotonic()

    def release(self):
        self.cam.stop()


class VideoSource:
    """A video file, played at its real speed (so the server sees realistic timing)."""

    def __init__(self, path: str, max_side: int = 1280):
        self.cap = cv2.VideoCapture(path)
        if not self.cap.isOpened():
            raise SystemExit(f"cannot open video {path}")
        self.max_side = max_side
        self.start = None

    def read(self):
        ok, bgr = self.cap.read()
        if not ok:
            return False, None, 0.0
        t = self.cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
        if self.start is None:
            self.start = time.monotonic() - t
        delay = self.start + t - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        h, w = bgr.shape[:2]
        s = self.max_side / max(h, w)
        if s < 1:
            bgr = cv2.resize(bgr, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
        return True, bgr, self.start + t

    def release(self):
        self.cap.release()


# --------------------------------------------------------------------------------------
# Preview
# --------------------------------------------------------------------------------------

def draw(bgr: np.ndarray, pts: np.ndarray, mirror: bool) -> np.ndarray:
    img = bgr.copy()
    h, w = img.shape[:2]

    def xy(p):
        return int(p[0] * w), int(p[1] * h)

    def lines(block, conns, color, thick):
        for a, b in conns:
            if np.isfinite(block[a, :2]).all() and np.isfinite(block[b, :2]).all():
                cv2.line(img, xy(block[a]), xy(block[b]), color, thick, cv2.LINE_AA)

    lines(pts[489:522], POSE_UPPER, (220, 220, 220), 2)
    for block, color in ((pts[468:489], (60, 150, 255)), (pts[522:543], (255, 190, 70))):
        if np.isfinite(block[0]).all():
            lines(block, HAND, color, 2)
            for p in block:
                cv2.circle(img, xy(p), 3, color, -1, cv2.LINE_AA)
    return cv2.flip(img, 1) if mirror else img


def put_text(img, text, org, scale=0.6, color=(255, 255, 255), thick=1):
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thick + 3, cv2.LINE_AA)
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, color, thick, cv2.LINE_AA)


# --------------------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--server", default=DEFAULT_SERVER, help=f"default: {DEFAULT_SERVER}")
    ap.add_argument("--device", default=socket.gethostname(), help="name shown on the server/monitor")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--camera", type=int, default=0, help="OpenCV camera index")
    src.add_argument("--picamera", action="store_true", help="Raspberry Pi Camera Module (picamera2)")
    src.add_argument("--video", help="video file instead of a camera")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--fps", type=int, default=30, help="requested camera frame rate")
    ap.add_argument("--chunk", type=int, default=5, help="frames per upload")
    ap.add_argument("--no-preview", action="store_true", help="no window (headless Pi)")
    ap.add_argument("--save", help="also save all keypoints + timestamps to this .npz")
    args = ap.parse_args()

    if args.video:
        source = VideoSource(args.video)
    elif args.picamera:
        source = PiCameraSource(args.width, args.height, args.fps)
    else:
        source = CameraSource(args.camera, args.width, args.height, args.fps)

    def on_result(r):
        flag = "  (low confidence)" if r.get("low_confidence") else ""
        print(f"[{r.get('start_s', 0):6.1f}-{r.get('end_s', 0):6.1f}s] "
              f"{r.get('label') or r.get('error')}  {r.get('prob', 0):.0%}{flag}", flush=True)

    print(f"server {args.server}  device {args.device!r}")
    holistic = Holistic()
    up = StreamUploader(args.server, args.device, chunk=args.chunk, on_result=on_result)
    up.start()

    mirror = True
    saved_pts, saved_ts = [], []
    fps, last_t, last_report = 0.0, None, time.monotonic()
    last_word, last_word_t = "", 0.0
    try:
        while True:
            ok, bgr, t = source.read()
            if not ok:
                if args.video:
                    break
                time.sleep(0.01)
                continue
            pts = holistic.process(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB), int(t * 1000))
            up.put(pts, t)
            if args.save:
                saved_pts.append(pts)
                saved_ts.append(t)

            now = time.monotonic()
            if last_t is not None:
                fps = 0.9 * fps + 0.1 / max(now - last_t, 1e-3) if fps else 1 / max(now - last_t, 1e-3)
            last_t = now
            if up.results and up.results[-1].get("label") and up.results[-1] is not last_word:
                last_word, last_word_t = up.results[-1], now

            status = (f"{fps:4.1f} fps | " + (f"server ok {up.rtt_ms:.0f} ms" if up.connected
                      else f"server: {up.error or 'connecting...'}"))
            if args.no_preview:
                if now - last_report > 5:
                    print(status + (f" | dropped {up.dropped}" if up.dropped else ""), flush=True)
                    if fps < 15:
                        print("  warning: below 15 fps; the model expects ~30 fps", flush=True)
                    last_report = now
                continue

            img = draw(bgr, pts, mirror)
            put_text(img, status, (10, 25), color=(120, 255, 120) if up.connected else (80, 80, 255))
            hands = np.isfinite(pts[468:489, 0]).any() or np.isfinite(pts[522:543, 0]).any()
            put_text(img, "hands: yes" if hands else "hands: none", (10, 50))
            if up.active and up.partial:
                put_text(img, f"{up.partial['label']}?", (10, img.shape[0] - 60), 1.2, (180, 180, 180), 2)
            if last_word and now - last_word_t < 4:
                low = last_word.get("low_confidence")
                put_text(img, f"{last_word['label']}{'?' if low else ''} {last_word['prob']:.0%}",
                         (10, img.shape[0] - 20), 1.2, (160, 160, 160) if low else (255, 255, 255), 2)
            cv2.imshow("ASL uploader (q to quit)", img)
            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27):
                break
            if key == ord("m"):
                mirror = not mirror
    except KeyboardInterrupt:
        pass
    finally:
        source.release()
        cv2.destroyAllWindows()
        up.close()
        holistic.close()
        if args.save and saved_pts:
            np.savez_compressed(args.save, landmarks=np.stack(saved_pts).astype(np.float16),
                                timestamps=np.array(saved_ts))
            print(f"saved {len(saved_pts)} frames -> {args.save}")
        words = [r["label"] for r in up.results if r.get("label") and not r.get("low_confidence")]
        print(f"sent {up.sent} frames; recognised: {' '.join(words) or '(nothing)'}")


if __name__ == "__main__":
    sys.exit(main())
