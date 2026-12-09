"""Smart-home side of the server: recognised signs -> sentences -> commands for the ESP32.

The ESP32 sits behind the home router, so the server cannot connect to it (lab 5 had the
computer and the ESP32 on one network). Instead the ESP32 polls GET /home/poll every ~0.5 s
and receives the commands queued since its last poll:

    {"id": 7, "type": "lamp", "action": "on" | "off" | "up" | "down"}
    {"id": 8, "type": "screen", "pages": [page, ...]}

A page is drawn on the 128x64 OLED for `hold` seconds, then the next one:
    {"title": "TIME",                 inverted bar on top (16 chars)
     "text": "Yesterday I ate pizza.",  a sentence: the ESP32 word-wraps it in the largest
                                      font that fits (3x: 5 chars x 2 lines, 2x: 8 x 3,
                                      1x: 16 x 6, then without the title, then scrolling)
     "big": "YES",                    one line at 2x size (8 chars), optional
     "clock": {"h":, "m":, "s":},     a live clock at 2x size instead of `big`, optional
     "lines": ["...", ...],           text, 16 chars per line (8 if "scale": 2)
     "scale": 1 | 2, "hold": 10}
After the last page the ESP32 goes back to its idle screen. A screen command normally
replaces what is shown; with "then": true its pages follow the page on screen now (and
replace a page marked "placeholder": true right away).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import home_info
from home_info import ascii_only, wrap
from sentence_decoder import Decision, SentenceDecoder
from sentences import SENTENCES, gloss

log = logging.getLogger("home")

SENTENCE_GAP = float(os.environ.get("SENTENCE_GAP", 2.5))   # pause (s) that ends a sentence
# ... when the signs so far only start an action sentence (LAMP -> LAMP PLEASE)
SENTENCE_PREFIX_GAP = float(os.environ.get("SENTENCE_PREFIX_GAP", 6.0))
# the Mac GUI's test / teaching clips are demonstrations, not someone at home
IGNORE_DEVICES = set(filter(None, os.environ.get("HOME_IGNORE_DEVICES", "mac-test,mac-teach").split(",")))
MAX_COMMANDS = 200
ESP_OFFLINE = 5.0       # s without a poll -> the ESP32 is shown as offline
SENTENCE_HOLD = 3.0     # s the sentence page stays before the answer page
ANSWER_HOLD = 15.0
LAMP_TITLES = {"on": "LIGHT ON", "off": "LIGHT OFF", "up": "BRIGHTER", "down": "DIMMER"}


def sentence_page(words: list[str], text: str, hold: float) -> dict:
    """The sentence as "text": the ESP32 picks the font size that fits (screen.py)."""
    return {"title": " ".join(gloss(w) for w in words), "text": ascii_only(text), "hold": hold}


class Home:
    def __init__(self, sentences: list[dict] = SENTENCES, gap: float = SENTENCE_GAP,
                 is_active=None, answer=home_info.answer_screen,
                 prefix_gap: float = SENTENCE_PREFIX_GAP):
        self.sentences = sentences
        self.gap = gap
        self.prefix_gap = prefix_gap
        self.is_active = is_active or (lambda device: False)
        self.answer = answer
        self.lock = threading.Lock()
        self.decoders: dict[str, SentenceDecoder] = {}
        self.commands: deque = deque(maxlen=MAX_COMMANDS)
        self.cmd_id = 0
        self.history: deque = deque(maxlen=50)
        self.last: dict[str, dict] = {}          # device -> last decision (for the Pi's reply)
        self.esp: dict[str, dict] = {}           # esp32 id -> {"ip", "last_seen", "lamp", ...}
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="home")
        self._ticker: threading.Thread | None = None

    # -- signs in ------------------------------------------------------------------------
    def _decoder(self, device: str) -> SentenceDecoder:
        d = self.decoders.get(device)
        if d is None:
            d = self.decoders[device] = SentenceDecoder(self.sentences, gap=self.gap,
                                                        prefix_gap=self.prefix_gap)
        return d

    def on_sign(self, device: str, result: dict):
        """A sign was recognised on a live stream (called by app.py)."""
        if device in IGNORE_DEVICES or not result.get("word"):
            return
        self._start_ticker()
        with self.lock:
            dec = self._decoder(device)
            decisions = dec.add(result, time.time())
            pending = list(dec.pending)
            preview = dec.preview() if pending else ""
            hold = dec.pause_needed() + 3 if pending else 0
        for d in decisions:
            self._decide(device, d)
        if pending:
            signed = wrap(" ".join(gloss(w) for w in pending))
            self.push({"type": "screen", "pages": [{
                "title": "SIGNING...", "lines": signed[-2:] + ["-" * 16] + wrap(ascii_only(preview))[:3],
                "hold": hold}]})

    def flush(self, device: str):
        """The device's stream ended: finish the sentence in progress."""
        with self.lock:
            d = self.decoders.get(device)
            decision = d.flush("flush") if d else None
        if decision:
            self._decide(device, decision)

    def reset(self, device: str | None = None) -> dict[str, list[str]]:
        """Throw away the sentence in progress (all devices, or one): signed wrong, start over.
        Returns the words dropped per device."""
        with self.lock:
            targets = [device] if device else list(self.decoders)
            dropped = {}
            for dev in targets:
                d = self.decoders.get(dev)
                if d is not None and d.pending:
                    dropped[dev] = list(d.pending)
                    d.signs = []
        log.info("sentence reset %s: dropped %s", device or "all", dropped)
        self.push({"type": "screen", "pages": [{"title": "RESET", "text": "Sign again.", "hold": 3}]})
        return dropped

    def tick(self):
        now = time.time()
        with self.lock:
            due = []
            for device, d in self.decoders.items():
                if d.pending:
                    active = False
                    try:
                        active = bool(self.is_active(device))
                    except Exception:  # noqa: BLE001
                        pass
                    decision = d.tick(now, active)
                    if decision:
                        due.append((device, decision))
        for device, decision in due:
            self._decide(device, decision)

    def _start_ticker(self):
        if self._ticker is None:
            def loop():
                while True:
                    time.sleep(0.2)
                    try:
                        self.tick()
                    except Exception:  # noqa: BLE001
                        log.exception("home ticker")
            self._ticker = threading.Thread(target=loop, daemon=True, name="home-ticker")
            self._ticker.start()

    def typed(self, words: list[str], device: str = "typed", ip: str | None = None) -> list[dict]:
        """Words given as text (POST /home/words): decode them as one finished sentence."""
        decoder = SentenceDecoder(self.sentences, gap=self.gap)
        return [self._decide(device, d, ip=ip) for d in decoder.decode(words)]

    # -- sentences out -------------------------------------------------------------------
    def _decide(self, device: str, d: Decision, ip: str | None = None) -> dict:
        item = {"time": time.time(), "device": device, **d.to_json()}
        if d.reason == "noise":   # only hands passing through between signs: say nothing
            log.info("noise %s: %s (dropped)", device, " ".join(d.words))
            return item
        with self.lock:
            self.history.append(item)
            self.last[device] = item
        log.info("sentence %s: %s -> %s (%s, %s)", device, " ".join(d.words), d.text, d.source, d.reason)
        if d.text is None:
            self.push({"type": "screen", "pages": [{
                "title": "?", "lines": ["Signed:"] + wrap(" ".join(gloss(w) for w in d.words))[:3]
                + ["", "Not understood"], "hold": 5}]})
            return item
        intent = d.intent or ""
        page = sentence_page(d.gloss, d.text, SENTENCE_HOLD if intent and not intent.startswith("lamp") else 8)
        if intent.startswith("lamp:"):
            action = intent.split(":", 1)[1]
            self.push({"type": "lamp", "action": action})
            page = {**page, "title": LAMP_TITLES[action]}
            self.push({"type": "screen", "pages": [page]})
        elif intent:
            self.push({"type": "screen", "pages": [
                page, {"title": "LOOKING UP...", "lines": wrap(ascii_only(d.text))[:4],
                       "hold": 10, "placeholder": True}]})
            self.pool.submit(self._answer, intent, ip or self._esp_ip())
        else:
            self.push({"type": "screen", "pages": [page]})
        return item

    def _answer(self, intent: str, ip: str | None):
        try:
            ans = self.answer(intent, ip)
        except Exception as e:  # noqa: BLE001 - network / API trouble: say so on the OLED
            log.warning("answer %s failed: %s", intent, e)
            ans = {"title": "OFFLINE", "lines": wrap(ascii_only(f"Could not get {intent.split(':')[0]}: {e}"))[:5]}
        # "then": shown after the page on screen now (the sentence) instead of cutting it short;
        # it replaces the "LOOKING UP..." placeholder
        self.push({"type": "screen", "then": True, "pages": [{"hold": ANSWER_HOLD, **ans}]})

    # -- ESP32 ---------------------------------------------------------------------------
    def push(self, cmd: dict) -> int:
        with self.lock:
            self.cmd_id += 1
            self.commands.append({"id": self.cmd_id, "time": time.time(), **cmd})
            return self.cmd_id

    def lamp(self, action: str) -> int:
        return self.push({"type": "lamp", "action": action})

    def _esp_ip(self) -> str | None:
        with self.lock:
            live = sorted(self.esp.values(), key=lambda e: e["last_seen"], reverse=True)
        return live[0]["ip"] if live else None

    def poll(self, esp_id: str, ip: str | None, after: int, state: dict) -> dict:
        now = time.time()
        with self.lock:
            self.esp[esp_id] = {"id": esp_id, "ip": ip, "last_seen": now, **state}
            if after < 0:            # (re)booted: nothing old, just where to continue from
                cmds = []
            else:
                cmds = [c for c in self.commands if c["id"] > after]
                if after > self.cmd_id:          # the server restarted: start over
                    cmds = list(self.commands)
            cmds = [{k: v for k, v in c.items() if k != "time"} for c in cmds]
            return {"seq": self.cmd_id, "commands": cmds, "server_time": now}

    def state(self) -> dict:
        now = time.time()
        with self.lock:
            esp = [{**e, "online": now - e["last_seen"] < ESP_OFFLINE,
                    "age_s": round(now - e["last_seen"], 1)} for e in self.esp.values()]
            pending = {d: dec.pending for d, dec in self.decoders.items() if dec.pending}
            preview = {d: dec.preview() for d, dec in self.decoders.items() if dec.pending}
            return {"esp32": esp, "pending": pending, "preview": preview,
                    "sentences": list(self.history)[-20:], "seq": self.cmd_id}

    def stream_info(self, device: str) -> dict:
        """Sentence state for a device's /stream reply (the Pi can show it)."""
        with self.lock:
            d = self.decoders.get(device)
            return {"pending": list(d.pending) if d else [], "last": self.last.get(device)}
