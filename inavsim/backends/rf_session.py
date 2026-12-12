"""RealFlight started with the settings INAV needs, and the user's own settings put back afterwards.

RealFlight keeps its settings in RealFlight64.ini and writes the whole file when it exits, so the file is changed only
while RealFlight is closed: the values that differ are saved to inavsim-restore.json next to the ini, the new ones
written, RealFlight started; at the end RealFlight is closed, and once it has written its file the saved values go
back, line by line (RealFlight also keeps its flight statistics there, which a whole-file restore would lose). A run
that stops halfway leaves the json, and the next run, or python -m inavsim realflight-restore, puts the values back.

A RealFlight already running is used as it is and left alone."""
import ctypes
import io
import json
import urllib.request
import zipfile
import os
import re
import subprocess
import sys
import time

from .realflight import FlightAxis

SIM = {
    ("Main", "RealFlightLinkEnabled"): "BOOL:Yes",
    ("Main", "PauseSimWhenFocusLost"): "BOOL:No",      # the simulation must run with the terminal in front
    ("Main", "PauseSimWhileInMenus"): "BOOL:No",
    ("Main", "OpenWelcome"): "BOOL:No",                # dialogs at start-up hold the simulation
    ("Main", "OpenNewUserWelcome"): "BOOL:No",
    ("Main", "OpenMenuNotificationOnStartUp"): "BOOL:No",
    ("Main", "DisplayRadioReminderOnExit"): "BOOL:No",  # and one at exit holds the closing
    ("Gadgets", "FlightModesGadget"): "BOOL:No",       # RealFlight's own stabiliser modes, under INAV's OSD
}
# RealFlight runs one physics step per rendered frame: a lighter picture is more states for INAV
FAST_GRAPHICS = {
    ("DirectX", "LockToMonitorFrequency"): "BOOL:No",
    ("DirectX", "CurrentMultiSample"): "INT:0",
    ("DirectX", "ShadowQuality4"): "INT:0",
    ("DirectX", "ShadowMapQuality4"): "INT:0",
    ("DirectX", "SoftShadowsEnabled"): "BOOL:No",
    ("DirectX", "BloomEnabled"): "BOOL:No",
    ("DirectX", "GlowEnabled"): "BOOL:No",
    ("DirectX", "WaterQuality"): "INT:0",
    ("DirectX", "WaterShadows"): "INT:0",
    ("DirectX", "SmokeQuality"): "INT:0",
}
CONTROLLER_SECTION = "Control|HIDController|"


def default_ini():
    docs = os.path.join(os.path.expanduser("~"), "Documents")
    for name in ("RealFlight Evolution", "RealFlight 9.5"):
        for ini in ("RealFlight64.ini", "RealFlight.ini"):
            p = os.path.join(docs, name, ini)
            if os.path.isfile(p):
                return p
    return None


def default_exe():
    candidates = []
    for root in (r"C:\Program Files (x86)\Steam\steamapps\common", r"C:\Program Files\Steam\steamapps\common"):
        candidates.append(root)
    # other Steam libraries are listed in the main one's libraryfolders.vdf
    vdf = r"C:\Program Files (x86)\Steam\steamapps\libraryfolders.vdf"
    if os.path.isfile(vdf):
        for path in re.findall(r'"path"\s+"([^"]+)"', open(vdf, encoding="utf-8", errors="replace").read()):
            candidates.append(os.path.join(path.replace("\\\\", "\\"), "steamapps", "common"))
    for root in candidates:
        for name in ("RealFlight Evolution", "RealFlight 9.5"):
            p = os.path.join(root, name, "RealFlight64.exe")
            if os.path.isfile(p):
                return p
    for p in (r"C:\Program Files\RealFlight Evolution\RealFlight64.exe",
              r"C:\Program Files (x86)\RealFlight Evolution\RealFlight64.exe"):
        if os.path.isfile(p):
            return p
    return None


class Ini:
    """RealFlight's ini as lines, changed one key at a time with everything else, bytes included, kept."""

    def __init__(self, path):
        self.path = path
        raw = open(path, "rb").read()
        self.text = raw.decode("latin-1")
        self.nl = "\r\n" if "\r\n" in self.text else "\n"
        self.lines = self.text.split(self.nl)

    def sections(self):
        return [line[1:-1] for line in self.lines if line.startswith("[") and line.endswith("]")]

    def _find(self, section, key):
        sec = None
        for i, line in enumerate(self.lines):
            if line.startswith("[") and line.endswith("]"):
                sec = line[1:-1]
            elif sec == section and line.split("=", 1)[0] == key:
                return i
        return None

    def get(self, section, key):
        i = self._find(section, key)
        return None if i is None else self.lines[i].split("=", 1)[1]

    def set(self, section, key, value):
        i = self._find(section, key)
        if i is not None:
            self.lines[i] = "%s=%s" % (key, value)
            return
        # a key RealFlight has not written yet: at the top of its section, or in a new section at the end
        for j, line in enumerate(self.lines):
            if line == "[%s]" % section:
                self.lines.insert(j + 1, "%s=%s" % (key, value))
                return
        self.lines += ["", "[%s]" % section, "%s=%s" % (key, value)]

    def delete(self, section, key):
        i = self._find(section, key)
        if i is not None:
            del self.lines[i]

    def drop_section(self, section):
        out, skip = [], False
        for line in self.lines:
            if line.startswith("[") and line.endswith("]"):
                skip = line[1:-1] == section
            if not skip:
                out.append(line)
        while len(out) > 1 and out[-1] == "" and out[-2] == "":
            out.pop()
        self.lines = out

    def save(self):
        with open(self.path, "wb") as f:
            f.write(self.nl.join(self.lines).encode("latin-1"))


def realflight_running():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq RealFlight64.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True).stdout
    pids = [int(m) for m in re.findall(r'"RealFlight64\.exe","(\d+)"', out)]
    return pids


def close_windows(pids):
    """The system close (Alt+F4) to every visible window of these processes: RealFlight ignores taskkill's WM_CLOSE."""
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    pids = set(pids)
    found = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True
    user32.EnumWindows(proc(visit), 0)
    for hwnd in found:
        user32.PostMessageW(hwnd, 0x0112, 0xF060, 0)      # WM_SYSCOMMAND, SC_CLOSE


def dismiss_error_dialogs(pids):
    """RealFlight's crash handler asks whether to send an error report, and holds the simulation (and its closing)
    until answered: answer No, so nothing leaves the PC. True if there was one."""
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    pids = set(pids)
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    dialogs, found = [], []

    def text(h):
        n = user32.GetWindowTextLengthW(h)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(h, buf, n + 1)
        return buf.value

    def visit(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        cls = ctypes.create_unicode_buffer(16)
        user32.GetClassNameW(hwnd, cls, 16)
        if pid.value in pids and cls.value == "#32770" and user32.IsWindowVisible(hwnd):
            dialogs.append(hwnd)
        return True
    user32.EnumWindows(proc(visit), 0)
    for d in dialogs:
        children = []
        user32.EnumChildWindows(d, proc(lambda c, _: children.append(c) or True), 0)
        if not any("error report" in text(c) for c in children):
            continue
        for c in children:
            if text(c) == "&No":
                user32.PostMessageW(c, 0x00F5, 0, 0)           # BM_CLICK
                found.append(d)
    return bool(found)


def camera_menu(title="RealFlight Evolution"):
    """RealFlight's View > Camera Type items as {F key: (command, checked, enabled)}, "F1" the fixed position and "F3"
    the chase camera; None without a RealFlight window. RealFlight updates the ticks and the greying only when the
    menu opens, so it is told the menu is opening first."""
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowW.restype = wintypes.HWND
    user32.GetMenu.restype = wintypes.HMENU
    user32.GetMenu.argtypes = [wintypes.HWND]
    user32.GetSubMenu.restype = wintypes.HMENU
    user32.GetSubMenu.argtypes = [wintypes.HMENU, ctypes.c_int]
    user32.GetMenuItemCount.argtypes = [wintypes.HMENU]
    user32.GetMenuItemID.argtypes = [wintypes.HMENU, ctypes.c_int]
    user32.GetMenuItemID.restype = wintypes.UINT
    user32.GetMenuStringW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.LPWSTR, ctypes.c_int, wintypes.UINT]
    user32.GetMenuState.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
    user32.GetMenuState.restype = wintypes.UINT
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    hwnd = user32.FindWindowW(None, title)
    bar = user32.GetMenu(hwnd) if hwnd else None
    if not bar:
        return None

    def items(menu):
        out = {}
        for i in range(user32.GetMenuItemCount(menu)):
            buf = ctypes.create_unicode_buffer(128)
            user32.GetMenuStringW(menu, i, buf, 128, 0x400)          # MF_BYPOSITION
            key = buf.value.rpartition("\t")[2]
            if re.fullmatch(r"F[1-4]", key):
                out[key] = user32.GetMenuItemID(menu, i)
        return out

    def find(menu, depth):
        for i in range(user32.GetMenuItemCount(menu)):
            sub = user32.GetSubMenu(menu, i)
            if not sub:
                continue
            got = items(sub)
            if "F1" in got and "F3" in got:
                return sub, got
            if depth < 2:
                r = find(sub, depth + 1)
                if r:
                    return r
        return None
    found = find(bar, 0)
    if not found:
        return None
    popup, ids = found
    user32.SendMessageW(hwnd, 0x0117, popup, 0)                       # WM_INITMENUPOPUP
    out = {}
    for key, cid in ids.items():
        state = user32.GetMenuState(bar, cid, 0)                       # MF_BYCOMMAND
        out[key] = (cid, bool(state & 0x8), not state & 0x3)           # MF_CHECKED; MF_GRAYED | MF_DISABLED
    return out


def menu_command(command, title="RealFlight Evolution"):
    """A menu command posted to RealFlight's window, as a click on the item would: no keyboard focus needed."""
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowW.restype = wintypes.HWND
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    hwnd = user32.FindWindowW(None, title)
    return bool(hwnd) and bool(user32.PostMessageW(hwnd, 0x0111, command, 0))     # WM_COMMAND


def joysticks():
    """How many game controllers Windows sees (winmm), the virtual one included."""
    try:
        winmm = ctypes.WinDLL("winmm")
    except OSError:
        return 0

    class JOYINFOEX(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint32) for n in ("dwSize", "dwFlags", "dwXpos", "dwYpos", "dwZpos", "dwRpos",
                                                   "dwUpos", "dwVpos", "dwButtons", "dwButtonNumber", "dwPOV",
                                                   "dwReserved1", "dwReserved2")]
    count = 0
    for i in range(winmm.joyGetNumDevs()):
        info = JOYINFOEX()
        info.dwSize = ctypes.sizeof(JOYINFOEX)
        info.dwFlags = 0xFF
        if winmm.joyGetPosEx(i, ctypes.byref(info)) == 0:
            count += 1
    return count


class Session:
    def __init__(self, o, log=print):
        self.o = o
        self.log = log
        self.ini_path = o.rf_ini or default_ini()
        self.exe = o.rf_exe or default_exe()
        self.backup = os.path.join(os.path.dirname(self.ini_path), "inavsim-restore.json") if self.ini_path else None
        self.started = False
        self.pad = None

    def restore_leftover(self):
        if self.backup and os.path.isfile(self.backup):
            if realflight_running():
                raise SystemExit("an earlier run left RealFlight's settings to put back (%s), but RealFlight is "
                                 "running: close it and run again" % self.backup)
            self.restore()

    def vehicles_dir(self):
        return os.path.join(os.path.dirname(self.ini_path), "Vehicles", "CustomVehicles")

    def ensure_vehicle(self, profile):
        """The profile's model in CustomVehicles: made from the user's copy of the stock model (make_from), or
        downloaded (download: an .RFX archive). New files only; the user's own models are not touched."""
        if not profile or not profile.get("model") or not self.ini_path:
            return
        target = os.path.join(self.vehicles_dir(), profile["model"] + ".rfvehicle")
        if os.path.isfile(target):
            return
        if profile.get("make_from"):
            src = os.path.join(self.vehicles_dir(), profile["make_from"] + ".rfvehicle")
            if not os.path.isfile(src):
                raise SystemExit("the profile's model is made from \"%s\": in RealFlight, open it in the aircraft "
                                 "editor and save it (it lands in %s), then run again" % (profile["make_from"],
                                                                                          self.vehicles_dir()))
            tool = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                                "tools", "make_inav_model.py")
            subprocess.run([sys.executable, tool, src, "--name", profile["model"]], check=True, capture_output=True)
            self.log("RealFlight: made \"%s\" from \"%s\"" % (profile["model"], profile["make_from"]))
        elif profile.get("download"):
            self.log("RealFlight: downloading \"%s\" from %s" % (profile["model"], profile["download"]))
            data = urllib.request.urlopen(profile["download"], timeout=60).read()
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for name in z.namelist():
                    if name.lower().endswith((".rfvehicle", ".jpg", ".png")):
                        base = profile["model"] + os.path.splitext(name)[1]
                        with open(os.path.join(self.vehicles_dir(), base), "wb") as f:
                            body = z.read(name)
                            if name.lower().endswith(".rfvehicle"):
                                body = re.sub(rb"^(UserName=STRING:)[^\r\n]*", lambda m: m.group(1) +
                                              profile["model"].encode("latin-1"), body, count=1, flags=re.M)
                            f.write(body)
            self.log("RealFlight: \"%s\" installed in %s" % (profile["model"], self.vehicles_dir()))
        else:
            raise SystemExit("RealFlight has no model \"%s\" (%s)" % (profile["model"], target))

    def wanted(self, vehicle=None, airport=None):
        w = dict(SIM)
        if self.o.rf_graphics == "fast":
            w.update(FAST_GRAPHICS)
        if vehicle:
            w[("LiveParticipant1", "CurrentVehicle")] = "STRING:" + vehicle
        if airport:
            w[("HXSimWorld", "CurrentAirportBaseName")] = "STRING:" + airport
        return w

    def start(self, vehicle=None, airport=None, profile=None):
        """True if this session started RealFlight (and will close it and restore its settings)."""
        if os.name != "nt" or self.o.host not in ("127.0.0.1", "localhost") or self.o.rf_manage == "off":
            return False
        self.ensure_vehicle(profile)
        self.restore_leftover()
        if realflight_running():
            self.log("RealFlight is already running: used as it is (its settings are not changed)")
            return False
        if not self.ini_path or not self.exe:
            raise SystemExit("RealFlight's ini or program not found: give --rf-ini and --rf-exe, or start it yourself")
        ini = Ini(self.ini_path)
        before = {"sections": ini.sections(), "values": {}}
        changed = 0
        for (section, key), value in self.wanted(vehicle, airport).items():
            old = ini.get(section, key)
            if old != value:
                before["values"]["%s\x1f%s" % (section, key)] = old
                ini.set(section, key, value)
                changed += 1
        with open(self.backup, "w", encoding="utf-8") as f:
            json.dump(before, f, indent=1)
        ini.save()
        self.log("RealFlight: %d settings changed for this run, the user's own saved in %s" % (changed, self.backup))
        if self.o.rf_virtual_pad == "on" or (self.o.rf_virtual_pad == "auto" and joysticks() == 0):
            self._virtual_pad()
        subprocess.Popen([self.exe], cwd=os.path.dirname(self.exe))
        self.started = True
        end = time.monotonic() + 120
        while time.monotonic() < end:
            # any HTTP answer is a live link (with nothing injected yet this call answers 500)
            if FlightAxis(self.o.host).simple("RestoreOriginalControllerDevice") != 0:
                self.log("RealFlight started, RealFlight Link answers")
                time.sleep(3)         # the airport and the model finish loading after the link is up
                return True
            time.sleep(2)
        self.stop()
        raise SystemExit("RealFlight started but its Link did not answer in 120 s")

    def _virtual_pad(self):
        try:
            import vgamepad
        except ImportError:
            self.log("RealFlight wants a game controller and none is connected: connect one, or pip install "
                     "vgamepad (with the ViGEmBus driver) for a virtual one")
            return
        self.pad = vgamepad.VX360Gamepad()
        self.pad.left_joystick_float(0.0, -1.0)      # throttle at idle on RealFlight's gamepad map
        self.pad.update()
        self.log("RealFlight: a virtual game controller for this run")

    def stop(self):
        if not self.started:
            return
        end = time.monotonic() + 45
        while time.monotonic() < end and realflight_running():
            if dismiss_error_dialogs(realflight_running()):
                self.log("RealFlight had an internal error: its error report declined")
                time.sleep(2)
            close_windows(realflight_running())    # a proper exit: RealFlight saves its ini, then we restore ours
            for _ in range(10):
                if not realflight_running():
                    break
                time.sleep(1)
        for pid in realflight_running():
            self.log("RealFlight did not close: stopped")
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        time.sleep(1)
        if self.pad is not None:
            del self.pad
            self.pad = None
        self.restore()
        self.started = False

    def restore(self):
        with open(self.backup, encoding="utf-8") as f:
            before = json.load(f)
        ini = Ini(self.ini_path)
        for k, old in before["values"].items():
            section, key = k.split("\x1f")
            if old is None:
                ini.delete(section, key)
            else:
                ini.set(section, key, old)
        # controllers RealFlight met for the first time in this run (the virtual one)
        for section in ini.sections():
            if section.startswith(CONTROLLER_SECTION) and section not in before["sections"]:
                ini.drop_section(section)
        ini.save()
        os.remove(self.backup)
        self.log("RealFlight: the user's settings put back (%d)" % len(before["values"]))


def restore_command(o):
    s = Session(o)
    if not s.backup or not os.path.isfile(s.backup):
        print("nothing to put back")
        return 0
    if realflight_running():
        sys.exit("close RealFlight first: it rewrites its settings when it exits")
    s.restore()
    return 0
