"""ASL smart home on an Adafruit ESP32 Feather V2 (MicroPython).

Hardware
    lamp      LED on GPIO25 (A1) through a resistor, driven by PWM (brightness levels)
    display   128x64 I2C OLED on the STEMMA QT port: SDA GPIO22, SCL GPIO20
              (the port is powered through GPIO2 = NEOPIXEL_I2C_POWER, switched on below)

The ESP32 cannot be reached from the cloud (it is behind the home router), so it polls the
ASL server: GET <SERVER>/home/poll?esp=<id>&after=<last command id>&lamp=<level> every
POLL_MS and runs the commands it gets back (lamp on/off/brighter/dimmer, OLED pages).
The server finds the sentence in the signs, looks up time / place / weather, and decides.
"""
import framebuf
import gc
import json
import time

import network
from machine import PWM, Pin, SoftI2C, reset
from time import sleep_ms, ticks_add, ticks_diff, ticks_ms

import config
from oled import OLED
from screen import Screen

try:
    import urequests as requests
except ImportError:
    import requests

# brightness of each lamp level, 0 = off (roughly even steps for the eye)
LEVELS = (0, 6000, 16000, 34000, 65535)
FADE_STEP = 3000            # duty change per loop (~20 ms): about a 0.4 s fade

SERVER = config.SERVER.rstrip("/")
ESP_ID = getattr(config, "ESP_ID", "esp32")
TOKEN = getattr(config, "TOKEN", "")
POLL_MS = getattr(config, "POLL_MS", 500)
LED_PIN = getattr(config, "LED_PIN", 25)


class Lamp:
    def __init__(self, pin):
        self.pwm = PWM(Pin(pin), freq=1000, duty_u16=0)
        self.level = 0
        self.last_on = len(LEVELS) - 1      # level that "on" goes back to
        self.duty = 0

    def act(self, action):
        top = len(LEVELS) - 1
        if action == "on":
            self.level = self.level or self.last_on
        elif action == "off":
            self.level = 0
        elif action == "up":
            self.level = min(top, self.level + 1) if self.level else 2
        elif action == "down":
            self.level = max(0, self.level - 1)
        if self.level:
            self.last_on = self.level
        print("lamp", action, "-> level", self.level)

    def update(self):
        target = LEVELS[self.level]
        if self.duty != target:
            step = FADE_STEP if target > self.duty else -FADE_STEP
            self.duty = target if abs(target - self.duty) <= FADE_STEP else self.duty + step
            self.pwm.duty_u16(self.duty)


def make_display():
    Pin(2, Pin.OUT).value(1)                 # power the STEMMA QT / I2C port
    sleep_ms(50)
    i2c = SoftI2C(sda=Pin(22), scl=Pin(20), freq=400000)   # same pins as lab 5
    found = i2c.scan()
    print("I2C devices:", [hex(a) for a in found])
    addr = getattr(config, "OLED_ADDR", None) or (0x3D if 0x3D in found and 0x3C not in found else 0x3C)
    try:
        return OLED(i2c, 128, 64, addr=addr, driver=getattr(config, "OLED_DRIVER", "ssd1306"))
    except OSError as e:
        # no display answering: keep going (the lamp still works), draw into RAM only
        print("OLED not found at", hex(addr), e, "- check the STEMMA QT cable")
        return NoDisplay()


class NoDisplay(framebuf.FrameBuffer):
    def __init__(self):
        super().__init__(bytearray(128 * 64 // 8), 128, 64, framebuf.MONO_VLSB)

    def show(self):
        pass


def connect_wifi(wlan, screen, timeout_s=20):
    if wlan.isconnected():
        return True
    screen.message("WI-FI", ["Connecting to", config.WIFI_SSID[:16]])
    wlan.active(True)
    try:
        wlan.disconnect()          # a previous attempt may still be "connecting"
    except OSError:
        pass
    try:
        wlan.connect(config.WIFI_SSID, config.WIFI_PASSWORD)
    except OSError as e:
        print("wifi connect:", e)
    deadline = ticks_add(ticks_ms(), timeout_s * 1000)
    while not wlan.isconnected() and ticks_diff(deadline, ticks_ms()) > 0:
        sleep_ms(200)
    if wlan.isconnected():
        print("Wi-Fi:", wlan.ifconfig())
        return True
    status = wlan.status()
    why = {getattr(network, "STAT_NO_AP_FOUND", 201): "Network not found",
           getattr(network, "STAT_WRONG_PASSWORD", 202): "Wrong password"}.get(status, "Not connected")
    print("Wi-Fi failed:", why, status)
    screen.message("WI-FI", [why, config.WIFI_SSID[:16], "", "Retrying..."])
    return False


def poll(seq, lamp):
    url = "%s/home/poll?esp=%s&after=%d&lamp=%d" % (SERVER, ESP_ID, seq, lamp.level)
    if TOKEN:
        url += "&token=" + TOKEN
    try:
        r = requests.get(url, timeout=5)
    except TypeError:                         # older urequests without timeout
        r = requests.get(url)
    try:
        if r.status_code != 200:
            raise OSError("HTTP %d" % r.status_code)
        return json.loads(r.content)
    finally:
        r.close()


def run_command(cmd, lamp, screen):
    kind = cmd.get("type")
    if kind == "lamp":
        lamp.act(cmd.get("action"))
        screen.set_status(lamp=lamp.level)
    elif kind == "screen":
        screen.show(cmd.get("pages", []), then=cmd.get("then", False))
        for page in cmd.get("pages", []):
            if page.get("title") and page.get("title") not in ("SIGNING...", "LOOKING UP...", "?"):
                screen.set_status(last=(page.get("text") or " ".join(page.get("lines", [])))[:16])
                break


def main():
    oled = make_display()
    screen = Screen(oled)
    screen.status["levels"] = len(LEVELS) - 1
    lamp = Lamp(LED_PIN)
    wlan = network.WLAN(network.STA_IF)
    while not connect_wifi(wlan, screen):
        sleep_ms(3000)
    screen.set_status(ip=wlan.ifconfig()[0], server="connecting")
    screen.dirty = True

    seq = -1                     # -1: "I just started", the server answers with its latest id
    next_poll = ticks_ms()
    failures = 0
    while True:
        now = ticks_ms()
        if ticks_diff(now, next_poll) >= 0:
            if not wlan.isconnected():
                screen.set_status(server="no Wi-Fi")
                connect_wifi(wlan, screen)
                screen.dirty = True
            try:
                reply = poll(seq, lamp)
                for cmd in reply.get("commands", []):
                    run_command(cmd, lamp, screen)
                seq = reply.get("seq", seq)
                failures = 0
                screen.set_status(server="ok")
                next_poll = ticks_add(ticks_ms(), POLL_MS)
            except Exception as e:  # noqa: BLE001 - keep running whatever the network does
                failures += 1
                print("poll failed:", e)
                screen.set_status(server="offline")
                next_poll = ticks_add(ticks_ms(), min(POLL_MS * (2 ** failures), 10000))
            gc.collect()
        lamp.update()
        screen.update()
        sleep_ms(20)


try:
    main()
except KeyboardInterrupt:
    print("stopped")
except Exception as e:  # noqa: BLE001 - show the error and restart instead of hanging
    import sys
    sys.print_exception(e)
    time.sleep(10)
    reset()
