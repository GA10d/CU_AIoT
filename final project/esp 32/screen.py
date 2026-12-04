"""What the 128x64 OLED shows: pages sent by the server, and an idle screen in between.

A page (see gcp assets/home.py):
    {"title": "TIME", "text": "...", "big": "YES", "clock": {"h":, "m":, "s":}, "lines": [...],
     "scale": 1 | 2, "hold": 10, "placeholder": False}
The built-in font is 8x8 pixels and ASCII only: 16 characters per line, 8 at 2x size.

"text" is laid out here, in the largest font it fits (word-wrapped, centred):
    3x    5 chars x 2 lines   "Mom!"
    2x    8 chars x 3 lines   "Turn on the light.", "Where is Mom?"
    tall  16 chars x 3 lines  1x wide, 2x high: "Yesterday I ate pizza."
    1x    16 chars x 6 lines  longer sentences
    1x  without the title bar: 7 lines
    longer still: scrolls one line every SCROLL_MS
"""
import framebuf
from time import ticks_add, ticks_diff, ticks_ms

W, H = 128, 64
TITLE_H = 10
SCROLL_MS = 1500


def wrap(text, width):
    """Word-wrap to `width` characters; words longer than a line are cut."""
    lines, cur = [], ""
    for word in str(text).split():
        while len(word) > width:
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(word[:width])
            word = word[width:]
        if not word:
            continue
        if not cur:
            cur = word
        elif len(cur) + 1 + len(word) <= width:
            cur += " " + word
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


FONTS = ((3, 3), (2, 2), (1, 2), (1, 1))     # (x scale, y scale), biggest first


def layout(text, title=True):
    """((sx, sy), lines, line pitch, show title, top y) for a sentence: the biggest font that fits."""
    top = TITLE_H + 1 if title else 0
    area = H - top
    longest = max([len(w) for w in str(text).split()] or [0])
    for sx, sy in FONTS:
        pitch = 8 * sy + (2 if sy > 1 else 1)
        rows = (area + pitch - 8 * sy) // pitch
        width = W // (8 * sx)
        lines = wrap(text, width)
        if len(lines) <= rows and (sx == 1 or longest <= width):
            used = len(lines) * pitch - (pitch - 8 * sy)
            return (sx, sy), lines, pitch, title, top + (area - used) // 2
    if title:
        return layout(text, False)
    return (1, 1), wrap(text, 16), 9, False, 0       # too long even then: scroll


class Screen:
    def __init__(self, oled):
        self.oled = oled
        self.pages = []          # pages still to show, pages[0] is on screen
        self.until = 0           # ticks_ms when pages[0] ends
        self.page_start = 0
        self.last_second = -1
        self.fit = None
        self.status = {"lamp": 0, "levels": 4, "server": "connecting", "last": "", "ip": ""}
        self._glyph = framebuf.FrameBuffer(bytearray(8), 8, 8, framebuf.MONO_VLSB)
        self.dirty = True

    # -- drawing helpers -------------------------------------------------------------------
    def big_text(self, text, x, y, scale=2, sy=None):
        """Text at `scale` x size (`sy`: a different height): each glyph pixel becomes a block."""
        g, fb = self._glyph, self.oled
        sy = sy or scale
        for ch in text:
            g.fill(0)
            g.text(ch, 0, 0, 1)
            for yy in range(8):
                for xx in range(8):
                    if g.pixel(xx, yy):
                        fb.fill_rect(x + xx * scale, y + yy * sy, scale, sy, 1)
            x += 8 * scale

    def centered(self, text, y, scale=1, sy=None):
        text = str(text)[:W // (8 * scale)]
        x = (W - len(text) * 8 * scale) // 2
        if scale == 1 and (sy or 1) == 1:
            self.oled.text(text, x, y, 1)
        else:
            self.big_text(text, x, y, scale, sy)

    def title(self, text):
        fb = self.oled
        fb.fill_rect(0, 0, W, TITLE_H - 1, 1)
        text = str(text)[:16]
        fb.text(text, (W - len(text) * 8) // 2, 1, 0)

    # -- pages -------------------------------------------------------------------------------
    def show(self, pages, then=False):
        """New pages from the server. then=True: after the page on screen now (and replace a
        placeholder page right away)."""
        now = ticks_ms()
        if then and self.pages and not self.pages[0].get("placeholder"):
            self.pages = self.pages[:1] + list(pages)
        else:
            self.pages = list(pages)
            self._start(now)
        self.dirty = True

    def _start(self, now):
        self.fit = None
        if self.pages:
            p = self.pages[0]
            self.page_start = now
            hold = float(p.get("hold", 10))
            if p.get("text"):
                self.fit = layout(p["text"], bool(p.get("title")))
                extra = len(self.fit[1]) - 7
                if extra > 0:          # scrolling: stay long enough to reach the end
                    hold = max(hold, (extra + 3) * SCROLL_MS / 1000)
            self.until = ticks_add(now, int(hold * 1000))
        self.last_second = -1

    def set_status(self, **kw):
        for k, v in kw.items():
            if self.status.get(k) != v:
                self.status[k] = v
                if not self.pages:
                    self.dirty = True

    def update(self):
        """Call often: advances pages, ticks the clock, redraws when something changed."""
        now = ticks_ms()
        if self.pages and ticks_diff(now, self.until) >= 0:
            self.pages.pop(0)
            self._start(now)
            self.dirty = True
        if self.pages and (self.pages[0].get("clock") or (self.fit and len(self.fit[1]) > 7)):
            tick = ticks_diff(now, self.page_start) // (1000 if self.pages[0].get("clock") else SCROLL_MS)
            if tick != self.last_second:
                self.last_second = tick
                self.dirty = True
        if self.dirty:
            self.dirty = False
            self.draw(now)

    def draw(self, now):
        fb = self.oled
        fb.fill(0)
        if self.pages:
            self._draw_page(self.pages[0], now)
        else:
            self._draw_idle()
        fb.show()

    def _draw_page(self, p, now):
        fb = self.oled
        if self.fit:
            (sx, sy), lines, pitch, title, y = self.fit
            if title:
                self.title(p["title"])
            if len(lines) > 7:                           # scroll, pausing at the start
                step = max(0, ticks_diff(now, self.page_start) // SCROLL_MS - 1)
                lines = lines[min(step, len(lines) - 7):][:7]
            for line in lines:
                self.centered(line, y, sx, sy)
                y += pitch
            return
        y = 0
        if p.get("title"):
            self.title(p["title"])
            y = TITLE_H + 1
        big = p.get("big")
        clock = p.get("clock")
        if clock:
            s = clock.get("h", 0) * 3600 + clock.get("m", 0) * 60 + clock.get("s", 0)
            s = (s + ticks_diff(now, self.page_start) // 1000) % 86400
            big = "%02d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60)
        if big:
            self.centered(big, y + 1, 2 if len(str(big)) <= 8 else 1)
            y += 20 if len(str(big)) <= 8 else 10
        scale = int(p.get("scale", 1))
        step = 8 * scale + (2 if scale > 1 else 0)
        for line in p.get("lines", []):
            if y + 8 * scale > H:
                break
            if scale > 1:
                self.centered(line, y, scale)
            else:
                fb.text(str(line)[:16], 0, y, 1)
            y += step

    def _draw_idle(self):
        fb, st = self.oled, self.status
        self.title("ASL HOME")
        level, levels = st["lamp"], st["levels"]
        fb.text("Light", 0, 14, 1)
        fb.text("ON" if level else "OFF", 48, 14, 1)
        # brightness bar
        fb.rect(80, 13, 48, 10, 1)
        if level:
            fb.fill_rect(82, 15, 44 * level // levels, 6, 1)
        fb.text("Sign a sentence", 0, 30, 1)
        if st.get("last"):
            fb.text(str(st["last"])[:16], 0, 40, 1)
        server = st.get("server", "")
        fb.text(("Server " + server)[:16] if server != "ok" else (st.get("ip") or "")[:16], 0, 56, 1)

    def message(self, title, lines):
        """A screen of its own, e.g. while connecting to Wi-Fi (no hold: stays until replaced)."""
        self.pages = []
        fb = self.oled
        fb.fill(0)
        self.title(title)
        for i, line in enumerate(lines[:5]):
            fb.text(str(line)[:16], 0, TITLE_H + 2 + i * 10, 1)
        fb.show()
