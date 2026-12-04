"""Single-person horizontal camera tracking on the Pi 3B."""

from pathlib import Path

import cv2


class PanTracker:
    def __init__(self, reverse=False):
        import pigpio

        filename = "haarcascade_frontalface_default.xml"
        directories = (getattr(getattr(cv2, "data", None), "haarcascades", ""),
                       "/usr/share/opencv4/haarcascades")
        cascade = next((Path(d) / filename for d in directories if (Path(d) / filename).is_file()), None)
        if cascade is None:
            raise RuntimeError("Face cascade missing: install opencv-data")
        self.detector = cv2.CascadeClassifier(str(cascade))
        if self.detector.empty():
            raise RuntimeError(f"Cannot load {cascade}")
        self.pi = pigpio.pi("::1", 8888)
        if not self.pi.connected:
            raise RuntimeError("Cannot reach pigpiod on [::1]:8888")
        self.angle = 90
        self.sign = -1 if reverse else 1
        self.last_check = float("-inf")
        self.direction = 0
        self.status = "waiting for first frame"
        try:
            self.set_angle(90)
        except BaseException:
            self.pi.stop()
            raise

    def set_angle(self, angle):
        pulse_us = round(1500 + (angle - 90) * 2000 / 180)
        self.pi.set_servo_pulsewidth(18, pulse_us)
        self.angle = angle

    def update(self, frame, now):
        if now - self.last_check < 0.2:
            return
        if now - self.last_check > 2:
            self.direction = 0
        self.last_check = now
        h, w = frame.shape[:2]
        small = cv2.resize(frame, (320, max(1, round(320 * h / w))), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        gray = cv2.equalizeHist(gray)
        faces = self.detector.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=5, minSize=(20, 20))
        if len(faces) != 1:
            self.direction = 0
            self.status = f"faces={len(faces)} hold"
            return
        x, _, width, _ = faces[0]
        center = (x + width / 2) / gray.shape[1]
        direction = 1 if center > 0.65 else -1 if center < 0.35 else 0
        info = f"faces=1 x={center:.2f}"
        previous, self.direction = self.direction, direction
        if direction == 0:
            self.status = f"{info} centered"
        elif direction != previous:
            self.status = f"{info} confirming"
        else:
            target = max(65, min(115, self.angle + 2 * direction * self.sign))
            if target == self.angle:
                self.status = f"{info} limit"
            else:
                self.set_angle(target)
                self.status = f"{info} moving"

    def close(self):
        try:
            self.pi.set_servo_pulsewidth(18, 0)
        finally:
            self.pi.stop()
