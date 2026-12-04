"""Set the absolute angle of the YB-SG90 pan servo on BCM18 (physical pin 12)."""

from math import ceil
from time import sleep

from gpiozero import AngularServo


def main():
    # Nominal YB-SG90 mapping. The bracket may have narrower mechanical limits.
    with AngularServo(18, initial_angle=None, min_angle=0, max_angle=180,
                      min_pulse_width=0.0005, max_pulse_width=0.0025) as servo:
        previous = None
        print("Pan angle in degrees (90 = center). Try 90, 80, 100. q = quit.")
        while True:
            command = input("Target angle [0-180] > ").strip()
            if command.lower() == "q":
                return
            try:
                target = float(command)
                if not 0 <= target <= 180:
                    raise ValueError
            except ValueError:
                print("Enter a number from 0 to 180, or q.")
                continue

            if previous is None:
                # The actual starting angle cannot be read from a three-wire servo.
                servo.angle = target
                sleep(0.45)
            else:
                # One update per 20 ms PWM cycle, nominally 10 degrees/second.
                steps = ceil(abs(target - previous) / 0.2)
                for step in range(1, steps + 1):
                    servo.angle = previous + (target - previous) * (step / steps)
                    sleep(0.02)
            previous = target
            print(f"Holding target: {target:g} degrees")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        pass
