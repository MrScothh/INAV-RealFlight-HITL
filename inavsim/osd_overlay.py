"""INAV's OSD drawn over the simulator's window: a transparent, click-through window that follows the simulator's
window and draws the screen inavsim sends it (UDP on localhost) with an INAV analogue OSD font, the grid centred and
as tall as the window, as INAV's X-Plane plugin draws it.

    python -m inavsim.osd_overlay --port 5990 --font <INAV analogue font, .mcm> [--window "RealFlight Evolution"]

Started by inavsim with --osd; it closes when inavsim stops sending for 5 s."""
import argparse
import ctypes
import os
import socket
import sys
import time

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

try:
    from .osd import BLINK, GLYPH_H, GLYPH_W, Screen, read_mcm
except ImportError:                      # run as a file
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from inavsim.osd import BLINK, GLYPH_H, GLYPH_W, Screen, read_mcm

COLOURS = (QColor(0, 0, 0).rgba(), QColor(255, 255, 255).rgba(), QColor(0, 0, 0, 0).rgba())


def glyph_image(pixels):
    img = QImage(GLYPH_W, GLYPH_H, QImage.Format_ARGB32)
    for i, v in enumerate(pixels):
        img.setPixel(i % GLYPH_W, i // GLYPH_W, COLOURS[v])
    return img


def window_rect(title):
    """The client area of the first visible top-level window with this title, in physical screen pixels."""
    if os.name != "nt":
        return None
    user32 = ctypes.WinDLL("user32")
    hwnd = user32.FindWindowW(None, title)
    if not hwnd or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        return None

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
    r = RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    p = POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(p))
    return p.x, p.y, r.right - r.left, r.bottom - r.top


class Overlay(QWidget):
    def __init__(self, port, font, title):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("INAV OSD")
        self.title = title
        self.glyphs = [glyph_image(g) for g in read_mcm(font)]
        self.scaled = {}                 # character -> pixmap at the current cell size
        self.cell = None
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", port))
        self.sock.setblocking(False)
        self.rows = self.cols = 0
        self.chars = []
        self.last_data = time.monotonic()
        self.blink_on = True
        self.setGeometry(100, 100, 960, 540)
        t = QTimer(self)
        t.timeout.connect(self.tick)
        t.start(50)
        b = QTimer(self)
        b.timeout.connect(self.toggle_blink)
        b.start(250)

    def toggle_blink(self):
        self.blink_on = not self.blink_on
        self.update()

    def tick(self):
        while True:
            try:
                data, _ = self.sock.recvfrom(8192)
            except (BlockingIOError, OSError):
                break
            self.rows, self.cols, self.chars = Screen.unpack(data)
            self.last_data = time.monotonic()
            self.update()
        if time.monotonic() - self.last_data > 5.0:
            QApplication.quit()
            return
        rect = window_rect(self.title)
        if rect:
            # the target's rectangle is in physical pixels; Qt places windows in logical ones
            ratio = (QGuiApplication.screenAt(self.geometry().center()) or QGuiApplication.primaryScreen()).devicePixelRatio()
            x, y, w, h = (round(v / ratio) for v in rect)
            if self.geometry() != QRect(x, y, w, h):
                self.setGeometry(x, y, w, h)
            if not self.isVisible():
                self.show()

    def glyph(self, c, w, h):
        if self.cell != (w, h):
            self.cell, self.scaled = (w, h), {}
        pm = self.scaled.get(c)
        if pm is None:
            # blocky to a whole multiple first, then smoothed to the cell: sharp edges without jagged steps
            k = max(1, h // GLYPH_H)
            img = self.glyphs[c].scaled(GLYPH_W * k, GLYPH_H * k, Qt.IgnoreAspectRatio, Qt.FastTransformation)
            pm = self.scaled[c] = QPixmap.fromImage(img.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation))
        return pm

    def paintEvent(self, _):
        if not self.rows or not self.cols:
            return
        p = QPainter(self)
        # the grid as large as fits, with the font's 2:3 cells, centred
        scale = min(self.width() / (self.cols * GLYPH_W), self.height() / (self.rows * GLYPH_H))
        cw, ch = int(GLYPH_W * scale), int(GLYPH_H * scale)
        ox = (self.width() - cw * self.cols) // 2
        oy = (self.height() - ch * self.rows) // 2
        for i, v in enumerate(self.chars):
            c = v & 0x1FF
            if c in (0, 32) or c >= len(self.glyphs) or (v & BLINK and not self.blink_on):
                continue
            r, col = divmod(i, self.cols)
            p.drawPixmap(ox + col * cw, oy + r * ch, self.glyph(c, cw, ch))
        p.end()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=5990)
    ap.add_argument("--font", required=True, help="INAV analogue OSD font (.mcm)")
    ap.add_argument("--window", default="RealFlight Evolution", help="title of the window to draw over")
    o = ap.parse_args()
    app = QApplication(sys.argv)
    w = Overlay(o.port, o.font, o.window)
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
