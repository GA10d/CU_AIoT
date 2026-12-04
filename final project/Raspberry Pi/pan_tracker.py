"""Single-person horizontal camera tracking on the Pi 3B."""

from pathlib import Path

import cv2


MODEL_PATH = Path(__file__).resolve().parent / "models" / "face_detection_yunet_2023mar.onnx"
INPUT_SIZE = (320, 240)


def face_detector():
    if not MODEL_PATH.is_file():
        raise RuntimeError(f"YuNet model missing: {MODEL_PATH}")
    return cv2.FaceDetectorYN.create(str(MODEL_PATH), "", INPUT_SIZE, 0.70)


class PanTracker:
    def __init__(self, reverse=False, step_deg=2):
        import pigpio

        self.detector = face_detector()
        self.pi = pigpio.pi("::1", 8888)
        if not self.pi.connected:
            raise RuntimeError("Cannot reach pigpiod on [::1]:8888")
        self.angle = 90
        self.sign = -1 if reverse else 1
        self.step_deg = step_deg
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
        small = cv2.resize(frame, INPUT_SIZE, interpolation=cv2.INTER_AREA)
        _, detections = self.detector.detect(small)
        if detections is None or len(detections) == 0:
            self.direction = 0
            self.status = "faces=0 hold"
            return
        faces = sorted(detections, key=lambda face: face[2] * face[3], reverse=True)
        x, _, width, height = faces[0][:4]
        # Prefer the foreground when another face is much smaller.
        if len(faces) > 1 and width * height < 2.25 * faces[1][2] * faces[1][3]:
            self.direction = 0
            self.status = f"faces={len(faces)} ambiguous hold"
            return
        center = (x + width / 2) / INPUT_SIZE[0]
        direction = 1 if center > 0.65 else -1 if center < 0.35 else 0
        info = f"faces={len(faces)} x={center:.2f}"
        previous, self.direction = self.direction, direction
        if direction == 0:
            self.status = f"{info} centered"
        elif direction != previous:
            self.status = f"{info} confirming"
        else:
            target = max(65, min(115, self.angle + self.step_deg * direction * self.sign))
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
