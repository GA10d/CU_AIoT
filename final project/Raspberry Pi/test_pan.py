"""Manually jog one unloaded pan servo on BCM18 (physical pin 12)."""

from time import sleep

from gpiozero import Servo


def main():
    # Servo values -1..1 span 1..2 ms.  Use only 1.4..1.6 ms near neutral.
    with Servo(18, initial_value=None, min_pulse_width=0.001,
               max_pulse_width=0.002, frame_width=0.020) as pan:
        for label, value in (("center", 0), ("side A", -0.2),
                             ("center", 0), ("side B", 0.2), ("center", 0)):
            command = input(f"Enter: {label} | q: quit > ").strip().lower()
            if command:
                return
            pan.value = value
            sleep(0.45)
            pan.detach()


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        pass
