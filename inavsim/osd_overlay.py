"""INAV's OSD drawn over the simulator's window: a transparent, click-through window owned by the simulator's (so it
stays on it, and only on it), drawing the screen inavsim sends it (UDP on localhost) with an INAV analogue OSD font,
the grid centred and as tall as the window, as INAV's X-Plane plugin draws it.

    python -m inavsim.osd_overlay --port 5990 --font <INAV analogue font, .mcm> --hwnd <window> [--parent <PID>]

Started by inavsim with --osd; it closes when the parent process ends (or, without one, after 30 s with no data)."""
import argparse
import ctypes
import os
import socket
import sys
import time

from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

try:
    from .osd import BLINK, GLYPH_H, GLYPH_W, Screen, read_mcm
except ImportError:                      # run as a file
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from inavsim.osd import BLINK, GLYPH_H, GLYPH_W, Screen, read_mcm

COLOURS = (QColor(0, 0, 0).rgba(), QColor(255, 255, 255).rgba(), QColor(0, 0, 0, 0).rgba())
NO_DATA_S = 30.0


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def win32():
    """user32 and kernel32 with their signatures: window handles are pointers, too big for a plain int on 64 bit."""
    from ctypes import wintypes as w
    u, k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    for fn, res, args in ((u.IsWindow, w.BOOL, [w.HWND]), (u.IsWindowVisible, w.BOOL, [w.HWND]),
                          (u.IsIconic, w.BOOL, [w.HWND]), (u.GetClientRect, w.BOOL, [w.HWND, ctypes.POINTER(RECT)]),
                          (u.ClientToScreen, w.BOOL, [w.HWND, ctypes.POINTER(POINT)]),
                          (u.SetWindowLongPtrW, ctypes.c_ssize_t, [w.HWND, ctypes.c_int, ctypes.c_ssize_t]),
                          (k.OpenProcess, w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]),
                          (k.WaitForSingleObject, w.DWORD, [w.HANDLE, w.DWORD])):
        fn.restype, fn.argtypes = res, args
    return u, k


def glyph_image(pixels):
    img = QImage(GLYPH_W, GLYPH_H, QImage.Format_ARGB32)
    for i, v in enumerate(pixels):
        img.setPixel(i % GLYPH_W, i // GLYPH_W, COLOURS[v])
    return img


def to_logical(x, y):
    """A physical screen point in Qt's coordinates: each screen keeps its top-left, its size is divided by its scale."""
    for s in QGuiApplication.screens():
        g, r = s.geometry(), s.devicePixelRatio()
        if g.x() <= x < g.x() + g.width() * r and g.y() <= y < g.y() + g.height() * r:
            return QPoint(g.x() + round((x - g.x()) / r), g.y() + round((y - g.y()) / r)), r
    r = QGuiApplication.primaryScreen().devicePixelRatio()
    return QPoint(round(x / r), round(y / r)), r


class Overlay(QWidget):
    def __init__(self, port, font, target, parent_pid):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("INAV OSD")
        self.user32, self.kernel32 = win32()
        self.target = target
        self.parent_process = self.kernel32.OpenProcess(0x00100000, False, parent_pid) if parent_pid else None
        self.owned = False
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
        t = QTimer(self)
        t.timeout.connect(self.tick)
        t.start(50)
        b = QTimer(self)
        b.timeout.connect(self.toggle_blink)
        b.start(250)

    def toggle_blink(self):
        self.blink_on = not self.blink_on
        self.update()

    def target_rect(self):
        """The simulator window's client area in physical pixels; None when it is gone, hidden or minimised."""
        u, h = self.user32, self.target
        if not h or not u.IsWindow(h) or not u.IsWindowVisible(h) or u.IsIconic(h):
            return None
        r, p = RECT(), POINT(0, 0)
        u.GetClientRect(h, ctypes.byref(r))
        u.ClientToScreen(h, ctypes.byref(p))
        return p.x, p.y, r.right - r.left, r.bottom - r.top

    def tick(self):
        while True:
            try:
                data, _ = self.sock.recvfrom(8192)
            except (BlockingIOError, OSError):
                break
            self.rows, self.cols, self.chars = Screen.unpack(data)
            self.last_data = time.monotonic()
            self.update()
        if self.parent_process:
            if self.kernel32.WaitForSingleObject(self.parent_process, 0) == 0:     # WAIT_OBJECT_0: it has ended
                QApplication.quit()
                return
        elif time.monotonic() - self.last_data > NO_DATA_S:
            QApplication.quit()
            return
        rect = self.target_rect()
        if rect is None:
            if self.isVisible():
                self.hide()
            return
        x, y, w, h = rect
        top_left, ratio = to_logical(x, y)
        geometry = QRect(top_left.x(), top_left.y(), round(w / ratio), round(h / ratio))
        if self.geometry() != geometry:
            self.setGeometry(geometry)
        if not self.isVisible():
            self.show()
            if not self.owned:
                # owned by the simulator's window: above it, never above other applications, minimised with it
                self.user32.SetWindowLongPtrW(int(self.winId()), -8, self.target)       # GWLP_HWNDPARENT
                self.owned = True

    def glyph(self, c, w, h, dpr):
        if self.cell != (w, h, dpr):
            self.cell, self.scaled = (w, h, dpr), {}
        pm = self.scaled.get(c)
        if pm is None:
            # built at the screen's own pixels, else Qt stretches it and it blurs at 125-150 %; blocky to a whole
            # multiple first, then smoothed to the cell: sharp edges without jagged steps
            pw, ph = round(w * dpr), round(h * dpr)
            k = max(1, ph // GLYPH_H)
            img = self.glyphs[c].scaled(GLYPH_W * k, GLYPH_H * k, Qt.IgnoreAspectRatio, Qt.FastTransformation)
            pm = QPixmap.fromImage(img.scaled(pw, ph, Qt.IgnoreAspectRatio, Qt.SmoothTransformation))
            pm.setDevicePixelRatio(dpr)
            self.scaled[c] = pm
        return pm

    def paintEvent(self, _):
        if not self.rows or not self.cols:
            return
        p = QPainter(self)
        dpr = self.devicePixelRatioF()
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
            p.drawPixmap(ox + col * cw, oy + r * ch, self.glyph(c, cw, ch, dpr))
        p.end()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=5990)
    ap.add_argument("--font", required=True, help="INAV analogue OSD font (.mcm)")
    ap.add_argument("--hwnd", type=int, required=True, help="the window to draw over")
    ap.add_argument("--parent", type=int, help="quit when this process ends")
    o = ap.parse_args()
    if os.name != "nt":
        raise SystemExit("the OSD window follows a Windows window: Windows only")
    app = QApplication(sys.argv)
    overlay = Overlay(o.port, o.font, o.hwnd, o.parent)
    sys.exit(app.exec() if overlay else 1)


if __name__ == "__main__":
    main()
