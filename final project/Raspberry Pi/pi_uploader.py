"""Camera -> live upload to the ASL cloud server, which splits the stream into signs
(lower your hands between signs) and sends back one word per sign.

Two ways to split the work (--extract):
  cloud (default)  upload small JPEG frames; the server runs MediaPipe Holistic. The device
                   only needs OpenCV -- use this on a Raspberry Pi 4 (Holistic manages only
                   ~3-4 fps there, too slow for the model).
  local            run MediaPipe Holistic here and upload only the keypoints (needs
                   `pip install mediapipe`; a fast PC, or a Pi 5).

Runs on Windows, macOS and Raspberry Pi OS 64-bit.

    python pi_uploader.py                              # webcam 0, server from ASL_SERVER or default
    python pi_uploader.py --extract local              # keypoints extracted on this device
    python pi_uploader.py --server http://<VM IP>:5000
    python pi_uploader.py --no-preview                 # headless Raspberry Pi (results printed)
    python pi_uploader.py --picamera                   # Raspberry Pi Camera Module (picamera2)
    python pi_uploader.py --video clip.mp4             # replay a video file instead of a camera
    python pi_uploader.py --speak                      # read each finished sentence aloud (Piper TTS)
    python pi_uploader.py --speak --audio-device plughw:CARD=Device   # ... on this ALSA card
    python pi_uploader.py --speak --speak-words        # ... and every recognised word as well
    python pi_uploader.py --follow-pan                 # pan servo on BCM18 keeps the signer's face centred

The preview shows how the server splits the signs: a green start line and an orange
put-down line (the wrist must rise above the first to start a sign and drop below the
second to end it; both move up by themselves if the hands rest high, e.g. on a desk),
the state (hands down / signing / hands lowered), and when a new stream starts or a
movement is ignored. Preview window keys: q / Esc = quit, m = toggle mirror.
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

from uploader import StreamUploader

DEFAULT_SERVER = os.environ.get("ASL_SERVER", "http://34.74.231.112:5000")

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

def draw(bgr: np.ndarray, pts: np.ndarray | None, mirror: bool) -> np.ndarray:
    img = bgr.copy()
    if pts is None:
        return cv2.flip(img, 1) if mirror else img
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


SEG_LABELS = {"rest": ("HANDS DOWN - ready for the next sign", (230, 170, 110)),
              "signing": ("SIGNING", (110, 215, 100)),
              "ending": ("HANDS LOWERED - confirming...", (60, 185, 245))}
END_TEXT = {"sign": "hands down -> recognising", "too_short": "ignored: too short",
            "moved_to_rest": "ignored: hands only moved to their rest position"}
NEW_STREAM_TEXT = {"reset": "new stream (started / reconnected)", "idle": "new stream (no data for 5 s)",
                   "clock": "new stream (device clock went back)", "first": "new stream"}


def draw_segmenter(img: np.ndarray, seg: dict):
    """Server's view of the signing: start / put-down lines and the current state."""
    h, w = img.shape[:2]
    for key, color, label in (("enter_y", (110, 215, 100), "start line: wrist above = signing"),
                              ("exit_y", (60, 185, 245), "put-down line: wrist below = hands down")):
        y = seg.get(key)
        if y is None or not 0 <= y <= 1:
            continue
        y = int(y * h)
        for x in range(0, w, 16):                       # dashed
            cv2.line(img, (x, y), (min(x + 9, w), y), color, 2, cv2.LINE_AA)
        put_text(img, label, (10, y - 6), 0.45, color)
    text, color = SEG_LABELS.get(seg.get("state"), ("", (200, 200, 200)))
    if text:
        put_text(img, text, (10, 78), 0.7, color, 2)
    if seg.get("enter", 0.35) > 0.35 + 1e-3:
        put_text(img, "(hands rest high, e.g. seated at a desk: lines raised)", (10, 100), 0.45,
                 (200, 200, 200))


def put_text(img, text, org, scale=0.6, color=(255, 255, 255), thick=1):
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thick + 3, cv2.LINE_AA)
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, color, thick, cv2.LINE_AA)


# --------------------------------------------------------------------------------------

def encode_jpeg(bgr: np.ndarray, width: int, quality: int) -> bytes:
    h, w = bgr.shape[:2]
    if w > width:
        bgr = cv2.resize(bgr, (width, round(h * width / w)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError("JPEG encoding failed")
    return buf.tobytes()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--server", default=DEFAULT_SERVER, help=f"default: {DEFAULT_SERVER}")
    ap.add_argument("--device", default=socket.gethostname(), help="name shown on the server/monitor")
    ap.add_argument("--extract", choices=("cloud", "local"), default="cloud",
                    help="where MediaPipe runs: cloud = upload JPEG frames (default), "
                         "local = run it here and upload keypoints")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--camera", type=int, default=0, help="OpenCV camera index")
    src.add_argument("--picamera", action="store_true", help="Raspberry Pi Camera Module (picamera2)")
    src.add_argument("--video", help="video file instead of a camera")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--fps", type=int, default=30, help="requested camera frame rate")
    ap.add_argument("--send-fps", type=float, default=15.0,
                    help="cloud mode: frames uploaded per second (accuracy holds down to ~6)")
    ap.add_argument("--jpeg-width", type=int, default=640,
                    help="cloud mode: upload width in px (320-480 is enough if the signer fills the frame)")
    ap.add_argument("--jpeg-quality", type=int, default=70, help="cloud mode: JPEG quality 1-100")
    ap.add_argument("--chunk", type=int, default=5, help="frames per upload")
    ap.add_argument("--no-preview", action="store_true", help="no window (headless Pi)")
    ap.add_argument("--follow-pan", action="store_true", help="track one face horizontally using BCM18 on the Pi")
    ap.add_argument("--reverse-pan", action="store_true", help="reverse the pan direction for this mount")
    ap.add_argument("--pan-step", type=int, choices=range(1, 7), default=2,
                    help="degrees per tracking adjustment (default: 2)")
    ap.add_argument("--save", help="local mode: also save all keypoints + timestamps to this .npz")
    ap.add_argument("--speak", action="store_true",
                    help="read each sentence aloud as the server finishes it, i.e. the English the "
                         "server made from the signs, as on the ESP32's OLED (Piper TTS)")
    ap.add_argument("--speak-words", action="store_true",
                    help="with --speak: also read every recognised word as soon as it comes")
    ap.add_argument("--voice", default="en_US-lessac-medium",
                    help="Piper voice name (downloaded into models/ the first time) or a .onnx file")
    ap.add_argument("--audio-device",
                    help="Linux: ALSA output device, e.g. plughw:CARD=Device (list with `aplay -L`); "
                         "default: the system default output")
    ap.add_argument("--speak-rate", type=float, default=1.0, help="speaking speed, 1.2 = 20%% faster")
    args = ap.parse_args()
    if args.reverse_pan and not args.follow_pan:
        ap.error("--reverse-pan requires --follow-pan")
    if args.video and args.follow_pan:
        ap.error("--follow-pan requires a live camera")
    cloud = args.extract == "cloud"
    if cloud and args.save:
        ap.error("--save only works with --extract local")

    speaker = None
    if args.speak:
        from speaker import Speaker    # needs piper-tts
        try:
            speaker = Speaker(args.voice, args.audio_device, args.speak_rate)
        except (RuntimeError, OSError, ValueError) as e:
            raise SystemExit(f"--speak: {e}")
        speaker.start()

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
        if speaker and args.speak_words and r.get("label") and not r.get("low_confidence"):
            speaker.say(r["label"])

    def on_sentence(s):
        # e.g. YESTERDAY PIZZA -> "Yesterday I ate pizza." (template or rule-based grammar)
        gloss = " ".join(s.get("gloss") or s.get("words") or [])
        print(f"[sentence] {s.get('text') or '(not understood)'}   <- {gloss.upper()}"
              f"  ({s.get('source') or 'no match'}, {s.get('reason')})", flush=True)
        if speaker and s.get("text"):
            speaker.say(s["text"])

    print(f"server {args.server}  device {args.device!r}  extract={args.extract}")
    holistic = None
    if not cloud:
        from holistic import Holistic   # needs mediapipe
        holistic = Holistic()
    up = StreamUploader(args.server, args.device, kind="jpeg" if cloud else "keypoints",
                        chunk=args.chunk, on_result=on_result, on_sentence=on_sentence)
    up.start()

    mirror = True
    saved_pts, saved_ts = [], []
    fps, last_t, last_report, last_sent = 0.0, None, time.monotonic(), -1e9
    last_word, last_word_t = "", 0.0
    note, note_t = "", 0.0           # short message: new stream / sign ended / ignored
    kb_sum, n_sent = 0.0, 0
    tracker = None
    try:
        if args.follow_pan:
            from pan_tracker import PanTracker   # needs pigpio + the YuNet face model
            tracker = PanTracker(reverse=args.reverse_pan, step_deg=args.pan_step)
        while True:
            ok, bgr, t = source.read()
            if not ok:
                if args.video:
                    break
                time.sleep(0.01)
                continue
            pts = None
            if cloud:
                if t - last_sent < 1.0 / args.send_fps - 0.005:   # rate limit the upload
                    sent_now = False
                else:
                    jpeg = encode_jpeg(bgr, args.jpeg_width, args.jpeg_quality)
                    up.put(jpeg, t)
                    last_sent, sent_now = t, True
                    kb_sum, n_sent = kb_sum + len(jpeg) / 1024, n_sent + 1
            else:
                pts = holistic.process(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB), int(t * 1000))
                up.put(pts, t)
                sent_now = True
                if args.save:
                    saved_pts.append(pts)
                    saved_ts.append(t)

            now = time.monotonic()
            if tracker is not None:
                tracker.update(bgr, now)
            if sent_now:   # fps = frames actually processed / uploaded
                if last_t is not None:
                    inst = 1 / max(now - last_t, 1e-3)
                    fps = 0.9 * fps + 0.1 * inst if fps else inst
                last_t = now
            if up.results and up.results[-1].get("label") and up.results[-1] is not last_word:
                last_word, last_word_t = up.results[-1], now
            while up.events:
                kind, info = up.events.popleft()
                if kind == "new_stream":
                    note = NEW_STREAM_TEXT.get(info, f"new stream ({info})")
                else:
                    note = END_TEXT.get(info.get("why"), "hands down")
                note_t = now
                if args.no_preview and (kind == "new_stream" or info.get("why") != "sign"):
                    print(f"[segmenter] {note}", flush=True)

            server = (f"server ok {up.rtt_ms:.0f} ms" if up.connected
                      else f"server: {up.error or 'connecting...'}")
            if cloud:
                lr = up.last_response
                status = f"{fps:4.1f} fps sent ({kb_sum / max(n_sent, 1):.0f} KB) | {server}"
                if lr.get("extract_ms"):
                    status += f" | cloud {lr['extract_ms']:.0f} ms/frame"
                if lr.get("queued", 0) > 5:
                    status += f" | {lr['queued']} queued"
                hands = lr.get("hands", {})
                hands = any(hands.values()) if hands else None
            else:
                status = f"{fps:4.1f} fps | {server}"
                hands = bool(np.isfinite(pts[468:489, 0]).any() or np.isfinite(pts[522:543, 0]).any())

            if tracker is not None:
                status += f" | pan {tracker.angle} deg | {tracker.status}"
            if args.no_preview:
                if now - last_report > (1 if tracker is not None else 5):
                    print(status + (f" | dropped {up.dropped}" if up.dropped else ""), flush=True)
                    if fps < 6:
                        print("  warning: below 6 fps; recognition gets noticeably worse", flush=True)
                    last_report = now
                continue

            img = draw(bgr, pts, mirror)
            put_text(img, status, (10, 25), 0.5, color=(120, 255, 120) if up.connected else (80, 80, 255))
            put_text(img, {True: "hands: yes", False: "hands: none", None: "hands: ?"}[hands], (10, 50))
            if up.seg:
                draw_segmenter(img, up.seg)   # lines are horizontal: same after mirroring
            if note and now - note_t < 2.5:
                put_text(img, note, (10, 125), 0.6, (255, 255, 255), 2)
            if up.active and up.partial:
                put_text(img, f"{up.partial['label']}?", (10, img.shape[0] - 60), 1.2, (180, 180, 180), 2)
            pending = (up.sentence or {}).get("pending") or []
            done = up.sentences[-1] if up.sentences else None
            if pending:
                put_text(img, "signing: " + " ".join(pending).upper(), (10, 75), 0.6, (200, 200, 200), 2)
            elif done and done.get("text"):
                put_text(img, done["text"], (10, 75), 0.7, (120, 230, 255), 2)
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
        if tracker is not None:
            tracker.close()
        source.release()
        cv2.destroyAllWindows()
        up.close()
        if holistic is not None:
            holistic.close()
        if args.save and saved_pts:
            np.savez_compressed(args.save, landmarks=np.stack(saved_pts).astype(np.float16),
                                timestamps=np.array(saved_ts))
            print(f"saved {len(saved_pts)} frames -> {args.save}")
        words = [r["label"] for r in up.results if r.get("label") and not r.get("low_confidence")]
        print(f"sent {up.sent} frames; recognised: {' '.join(words) or '(nothing)'}")
        said = [x["text"] for x in up.sentences if x.get("text")]
        if said:
            print("sentences: " + " ".join(said))
        if speaker:
            speaker.close()        # the last sentence (finished by up.close()) is still being read


if __name__ == "__main__":
    sys.exit(main())
