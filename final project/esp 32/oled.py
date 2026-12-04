"""Minimal I2C driver for 128x64 monochrome OLEDs: SSD1306 (0.96") and SH1106 (1.3").

The object is a framebuf.FrameBuffer, so text(), fill_rect(), pixel() ... draw into RAM;
show() sends the frame to the panel. Both controllers are common on 128x64 modules and look
alike; if the picture is shifted by two pixels or garbled, switch OLED_DRIVER in config.py.
"""
import framebuf

SSD1306_INIT = (
    0xAE,              # display off
    0x20, 0x00,        # horizontal addressing mode
    0x40,              # start line 0
    0xA1,              # segment remap (column 127 -> SEG0)
    0xA8, 63,          # multiplex ratio: 64 rows
    0xC8,              # COM scan direction: remapped
    0xD3, 0x00,        # display offset 0
    0xDA, 0x12,        # COM pins: alternative, for 64 rows
    0xD5, 0x80,        # clock divide / oscillator
    0xD9, 0xF1,        # pre-charge
    0xDB, 0x30,        # VCOMH deselect
    0x81, 0xCF,        # contrast
    0xA4,              # follow RAM
    0xA6,              # normal (not inverted)
    0x8D, 0x14,        # charge pump on
    0xAF,              # display on
)

SH1106_INIT = (
    0xAE, 0xD5, 0x80, 0xA8, 63, 0xD3, 0x00, 0x40,
    0xAD, 0x8B,        # DC-DC on
    0xA1, 0xC8, 0xDA, 0x12, 0x81, 0xCF, 0xD9, 0x22, 0xDB, 0x35,
    0xA4, 0xA6, 0xAF,
)


class OLED(framebuf.FrameBuffer):
    def __init__(self, i2c, width=128, height=64, addr=0x3C, driver="ssd1306"):
        self.i2c = i2c
        self.addr = addr
        self.width = width
        self.height = height
        self.pages = height // 8
        self.driver = driver
        self.buffer = bytearray(self.pages * width)
        super().__init__(self.buffer, width, height, framebuf.MONO_VLSB)
        self._cmd_buf = bytearray(2)
        self.init_display()

    def write_cmd(self, cmd):
        self._cmd_buf[0] = 0x80
        self._cmd_buf[1] = cmd
        self.i2c.writeto(self.addr, self._cmd_buf)

    def init_display(self):
        for cmd in (SH1106_INIT if self.driver == "sh1106" else SSD1306_INIT):
            self.write_cmd(cmd)
        self.fill(0)
        self.show()

    def poweroff(self):
        self.write_cmd(0xAE)

    def poweron(self):
        self.write_cmd(0xAF)

    def contrast(self, value):
        self.write_cmd(0x81)
        self.write_cmd(value & 0xFF)

    def show(self):
        w = self.width
        if self.driver == "sh1106":
            # page addressing only; the SH1106 RAM is 132 wide, the panel starts at column 2
            for page in range(self.pages):
                self.write_cmd(0xB0 | page)
                self.write_cmd(0x02)
                self.write_cmd(0x10)
                self.i2c.writevto(self.addr, (b"\x40", memoryview(self.buffer)[page * w:(page + 1) * w]))
        else:
            for cmd in (0x21, 0, w - 1, 0x22, 0, self.pages - 1):
                self.write_cmd(cmd)
            self.i2c.writevto(self.addr, (b"\x40", self.buffer))
