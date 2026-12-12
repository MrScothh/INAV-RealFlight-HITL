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


def documents_folder():
    """The user's Documents, where Windows keeps it (OneDrive moves it)."""
    if os.name == "nt":
        from ctypes import wintypes
        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:      # CSIDL_PERSONAL
            return buf.value
    return os.path.join(os.path.expanduser("~"), "Documents")


def steam_folders():
    """Steam's own folder and its other libraries."""
    roots = []
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                roots.append(os.path.normpath(winreg.QueryValueEx(k, "SteamPath")[0]))
        except OSError:
            pass
    roots += [r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"]
    out = []
    for root in roots:
        out.append(root)
        vdf = os.path.join(root, "steamapps", "libraryfolders.vdf")
        if os.path.isfile(vdf):
            with open(vdf, encoding="utf-8", errors="replace") as f:
                text = f.read()
            for path in re.findall(r'"path"\s+"([^"]+)"', text):
                out.append(path.replace("\\\\", "\\"))
    return list(dict.fromkeys(out))


def default_ini():
    docs = documents_folder()
    for name in ("RealFlight Evolution", "RealFlight 9.5"):
        for ini in ("RealFlight64.ini", "RealFlight.ini"):
            p = os.path.join(docs, name, ini)
            if os.path.isfile(p):
                return p
    return None


def default_exe():
    for root in steam_folders():
        for name in ("RealFlight Evolution", "RealFlight 9.5"):
            p = os.path.join(root, "steamapps", "common", name, "RealFlight64.exe")
            if os.path.isfile(p):
                return p
    for p in (r"C:\Program Files\RealFlight Evolution\RealFlight64.exe",
              r"C:\Program Files (x86)\RealFlight Evolution\RealFlight64.exe"):
        if os.path.isfile(p):
            return p
    return None


def flatten_radio(model):
    """A model's text with its software radio straight: no expo, no low rates. The injected channels go through that
    radio, and a curve on some outputs only (the quad's motors 1 and 2) makes the motors answer unevenly."""
    if "[AirplaneSoftwareRadio]" not in model or "[Main]" not in model:
        return model
    radio = model[model.index("[AirplaneSoftwareRadio]"):model.index("[Main]")]
    flat = re.sub(r"^(\s*Expo=FLOAT:)[^\r\n]*", r"\g<1>0.", radio, flags=re.M)
    flat = re.sub(r"^(\s*ExpoLowRates=FLOAT:)[^\r\n]*", r"\g<1>0.", flat, flags=re.M)
    flat = re.sub(r"^(\s*LowRates=FLOAT:)(?!0\.\s)[^\r\n]*", r"\g<1>1.", flat, flags=re.M)
    return model.replace(radio, flat)


def even_propellers(model):
    """A multirotor's propellers of one kind with one reaction torque: ArduPilot's Quadcopter X has motor 1 at
    BackTorqueFactor 0 and the others at 1, a yaw imbalance no real quad has."""
    factors = re.findall(r"^\s*BackTorqueFactor=FLOAT:([0-9.]+)", model, re.M)
    if len(factors) < 3:
        return model
    common = max(set(factors), key=factors.count)
    return re.sub(r"^(\s*BackTorqueFactor=FLOAT:)[0-9.]+", lambda m: m.group(1) + common, model, flags=re.M)


class Ini:
    """RealFlight's ini as lines, changed one key at a time with everything else, bytes included, kept."""

    def __init__(self, path):
        self.path = path
        with open(path, "rb") as f:
            raw = f.read()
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
        # whole or not at all: a file cut halfway would lose every setting of RealFlight
        tmp = self.path + ".inavsim"
        with open(tmp, "wb") as f:
            f.write(self.nl.join(self.lines).encode("latin-1"))
        os.replace(tmp, self.path)


def realflight_running():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq RealFlight64.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True).stdout
    pids = [int(m) for m in re.findall(r'"RealFlight64\.exe","(\d+)"', out)]
    return pids


_U32 = None


def user32():
    """user32 with the signatures this module uses: window handles are pointers, too big for a plain int on 64 bit."""
    global _U32
    if _U32 is None:
        from ctypes import wintypes as w
        u = ctypes.WinDLL("user32")
        u.EnumProc = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        for name, res, args in (
                ("EnumWindows", w.BOOL, [u.EnumProc, w.LPARAM]),
                ("EnumChildWindows", w.BOOL, [w.HWND, u.EnumProc, w.LPARAM]),
                ("GetWindowThreadProcessId", w.DWORD, [w.HWND, ctypes.POINTER(w.DWORD)]),
                ("IsWindowVisible", w.BOOL, [w.HWND]),
                ("GetClassNameW", ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
                ("GetDlgCtrlID", ctypes.c_int, [w.HWND]),
                ("PostMessageW", w.BOOL, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
                ("SendMessageW", w.LPARAM, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
                ("GetMenu", w.HMENU, [w.HWND]),
                ("GetSubMenu", w.HMENU, [w.HMENU, ctypes.c_int]),
                ("GetMenuItemCount", ctypes.c_int, [w.HMENU]),
                ("GetMenuItemID", w.UINT, [w.HMENU, ctypes.c_int]),
                ("GetMenuStringW", ctypes.c_int, [w.HMENU, w.UINT, w.LPWSTR, ctypes.c_int, w.UINT]),
                ("GetMenuState", w.UINT, [w.HMENU, w.UINT, w.UINT])):
            fn = getattr(u, name)
            fn.restype, fn.argtypes = res, args
        _U32 = u
    return _U32


def windows_of(pids, cls=None):
    """The visible top-level windows of these processes (of one window class, if given)."""
    from ctypes import wintypes
    u = user32()
    pids, found = set(pids), []

    def visit(hwnd, _):
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and u.IsWindowVisible(hwnd):
            if cls is None or class_name(hwnd) == cls:
                found.append(hwnd)
        return True
    u.EnumWindows(u.EnumProc(visit), 0)
    return found


def class_name(hwnd):
    buf = ctypes.create_unicode_buffer(64)
    user32().GetClassNameW(hwnd, buf, 64)
    return buf.value


def realflight_window():
    """RealFlight's main window (the one with the menu bar), found by its process, whatever its title says."""
    for hwnd in windows_of(realflight_running()):
        if user32().GetMenu(hwnd):
            return hwnd
    return None


def close_windows(pids):
    """The system close (Alt+F4) to every visible window of these processes: RealFlight ignores taskkill's WM_CLOSE."""
    for hwnd in windows_of(pids):
        user32().PostMessageW(hwnd, 0x0112, 0xF060, 0)      # WM_SYSCOMMAND, SC_CLOSE


def dismiss_error_dialogs(pids):
    """RealFlight's crash handler asks whether to send an error report, and holds the simulation (and its closing)
    until answered: answer No, so nothing leaves the PC. Recognised by its Yes and No buttons, whatever the language.
    True if there was one."""
    u = user32()
    found = False
    for dialog in windows_of(pids, "#32770"):
        buttons = {}

        def child(c, _):
            buttons[u.GetDlgCtrlID(c)] = c
            return True
        u.EnumChildWindows(dialog, u.EnumProc(child), 0)
        if 6 in buttons and 7 in buttons:                       # IDYES, IDNO
            u.PostMessageW(buttons[7], 0x00F5, 0, 0)          # BM_CLICK
            found = True
    return found


def camera_menu(hwnd=None):
    """RealFlight's View > Camera Type items as {F key: (command, checked, enabled)}, "F1" the fixed position and "F3"
    the chase camera; None without a RealFlight window. RealFlight updates the ticks and the greying only when the
    menu opens, so it is told the menu is opening first."""
    u = user32()
    hwnd = hwnd or realflight_window()
    bar = u.GetMenu(hwnd) if hwnd else None
    if not bar:
        return None

    def items(menu):
        out = {}
        for i in range(u.GetMenuItemCount(menu)):
            buf = ctypes.create_unicode_buffer(128)
            u.GetMenuStringW(menu, i, buf, 128, 0x400)          # MF_BYPOSITION
            key = buf.value.rpartition("\t")[2]
            if re.fullmatch(r"F[1-4]", key):
                out[key] = u.GetMenuItemID(menu, i)
        return out

    def find(menu, depth):
        for i in range(u.GetMenuItemCount(menu)):
            sub = u.GetSubMenu(menu, i)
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
    u.SendMessageW(hwnd, 0x0117, popup, 0)                       # WM_INITMENUPOPUP
    out = {}
    for key, cid in ids.items():
        state = u.GetMenuState(bar, cid, 0)                       # MF_BYCOMMAND
        out[key] = (cid, bool(state & 0x8), not state & 0x3)      # MF_CHECKED; MF_GRAYED | MF_DISABLED
    return out


def menu_command(command, hwnd=None):
    """A menu command posted to RealFlight's window, as a click on the item would: no keyboard focus needed."""
    hwnd = hwnd or realflight_window()
    return bool(hwnd) and bool(user32().PostMessageW(hwnd, 0x0111, command, 0))     # WM_COMMAND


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
            r = subprocess.run([sys.executable, tool, src, "--name", profile["model"]], capture_output=True, text=True)
            if r.returncode:
                raise SystemExit("could not make \"%s\": %s" % (profile["model"], (r.stderr or r.stdout).strip()))
            self.log("RealFlight: made \"%s\" from \"%s\"" % (profile["model"], profile["make_from"]))
        elif profile.get("download"):
            self.log("RealFlight: downloading \"%s\" from %s" % (profile["model"], profile["download"]))
            with urllib.request.urlopen(profile["download"], timeout=60) as r:
                data = r.read()
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                written = set()
                for name in z.namelist():
                    ext = os.path.splitext(name)[1].lower()
                    if ext in (".rfvehicle", ".jpg", ".png") and ext not in written:
                        # the model and one picture of each kind, named after it
                        written.add(ext)
                        base = profile["model"] + ext
                        with open(os.path.join(self.vehicles_dir(), base), "wb") as f:
                            body = z.read(name)
                            if name.lower().endswith(".rfvehicle"):
                                body = re.sub(rb"^(UserName=STRING:)[^\r\n]*", lambda m: m.group(1) +
                                              profile["model"].encode("latin-1"), body, count=1, flags=re.M)
                                body = even_propellers(flatten_radio(body.decode("latin-1"))).encode("latin-1")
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
            if self._virtual_pad():
                # RealFlight will add a section for it, to drop at the end (and only then: not a user's controller)
                before["virtual_pad"] = True
                with open(self.backup, "w", encoding="utf-8") as f:
                    json.dump(before, f, indent=1)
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
            return False
        self.pad = vgamepad.VX360Gamepad()
        self.pad.left_joystick_float(0.0, -1.0)      # throttle at idle on RealFlight's gamepad map
        self.pad.update()
        self.log("RealFlight: a virtual game controller for this run")
        return True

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
        if before.get("virtual_pad"):
            # the controller RealFlight met for the first time in this run: the virtual one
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
