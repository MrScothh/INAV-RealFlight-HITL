"""The flight loop, the same for every simulator: the simulator's state becomes INAV's sensors, INAV's outputs go back
to the simulator's model."""
import csv
import os
import socket
import struct
import subprocess
import sys
import time

from . import cli
from . import osd as osdmod
from . import faults as faultmod
from . import msp
from . import plans as planmod
from . import simframe as sf
from .sensors import SensorModel
from .site import restore_site, set_site
from .sitl import Sitl

ARMING_FLAGS = {2: "ARMED", 3: "WAS_EVER_ARMED", 4: "SIMULATOR_MODE_HITL", 5: "SIMULATOR_MODE_SITL", 6: "GEOZONE",
                7: "FAILSAFE_SYSTEM", 8: "NOT_LEVEL", 9: "SENSORS_CALIBRATING", 10: "SYSTEM_OVERLOADED",
                11: "NAVIGATION_UNSAFE", 12: "COMPASS_NOT_CALIBRATED", 13: "ACCELEROMETER_NOT_CALIBRATED",
                14: "ARM_SWITCH", 15: "HARDWARE_FAILURE", 16: "BOXFAILSAFE", 18: "RC_LINK", 19: "THROTTLE", 20: "CLI",
                21: "CMS_MENU", 22: "OSD_MENU", 23: "ROLLPITCH_NOT_CENTERED", 24: "SERVO_AUTOTRIM", 25: "OOM",
                26: "INVALID_SETTING", 27: "PWM_OUTPUT_ERROR", 28: "NO_PREARM", 29: "DSHOT_BEEPER", 30: "LANDING_DETECTED"}

LOG_COLUMNS = (["t", "physics_t", "phase", "armed", "lat", "lon", "alt_asl", "agl", "airspeed", "groundspeed",
                "roll", "pitch", "yaw", "ax", "ay", "az", "gx", "gy", "gz", "pressure", "baro_low_m", "new_gps",
                "range_cm", "faults", "out_roll", "out_pitch", "out_yaw", "out_throttle", "rc_throttle",
                "inav_roll", "inav_pitch", "inav_yaw"] + ["debug%d" % i for i in range(8)] + ["sim_channels"])


class Console:
    def __init__(self, quiet=False):
        self.t0 = time.monotonic()
        self.quiet = quiet

    def __call__(self, text):
        print("%7.1f %s" % (time.monotonic() - self.t0, text), flush=True)


def wait_boot(link, log, up_s=4.0, wait_s=20.0):
    """Wait until INAV has been up for up_s: its gyro calibrates for 2 s after boot, and in HITL INAV skips its gyro
    update, calibration included, so HITL entered before then leaves it calibrating for good (never armable)."""
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        d = link.request(msp.MSP2_INAV_MISC2, b"", 0.5)
        if d and len(d) >= 4 and struct.unpack_from("<I", d)[0] >= up_s:
            return True
        time.sleep(0.2)
    log("WARNING: INAV's uptime unknown (no MSP2_INAV_MISC2 answer)")
    return False


ARM_TIMEOUT_S = 60.0
FEATURE_GPS = 1 << 7


def connect(o, log):
    """The INAV to fly: a SITL started here, a SITL already running, or a flight controller. Returns (link, sitl)."""
    sitl = None
    if o.sitl:
        sitl = Sitl(o.sitl, o.sitl_dir, o.sitl_port, log, o.sitl_wsl)
        sitl.start()
        target = sitl.target
    else:
        target = o.tcp or o.port
    configs = list(o.config or [])
    if not o.port:
        here = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "configs")
        if configs:
            configs.append(os.path.join(here, "sitl.txt"))
        if getattr(o, "osd", None):
            # a flight controller has its own OSD; a SITL needs one configured to have a screen to send
            configs.append(os.path.join(here, "osd_sitl.txt"))
    if configs:
        lines = [line for path in configs for line in cli.read_lines(path)]
        log("CLI: %d lines from %s" % (len(lines), ", ".join(configs)))
        refused = cli.apply(target, lines, o.baud, log)
        if refused and o.strict_config:
            raise SystemExit("the configuration was not taken whole")
        if sitl:
            sitl.restarted()
        else:
            time.sleep(4.0)          # the board reboots after the save
    link = None
    end = time.monotonic() + 15.0
    while link is None:
        try:
            link = msp.Link(target, o.baud)
        except OSError:
            if time.monotonic() > end:
                raise
            time.sleep(0.5)
    wait_boot(link, log)
    st = link.request(msp.MSP2_INAV_STATUS, b"", 1.0)
    if st and len(st) >= 2:
        cycle = struct.unpack_from("<H", st)[0]
        log("INAV answers, main loop %d us" % cycle)
        if sitl and cycle > 2500:
            log("WARNING: the SITL's loop runs at %.0f Hz (Windows' timer): see --sitl-wsl" % (1e6 / max(cycle, 1)))
    else:
        log("WARNING: no answer to MSP2_INAV_STATUS on %s" % target)
    return link, sitl


def is_armed(link):
    st = link.request(msp.MSP2_INAV_STATUS, b"", 0.5)
    return bool(st and len(st) >= 13 and struct.unpack_from("<I", st, 9)[0] & 4)


def leave_hitl(link, last_frame, giving_rc, log, wait_s=5.0):
    """Disarm first, then leave HITL: an armed INAV refuses the CLI and the eeprom writes that follow, and leaving
    HITL alone leaves it armed (the SIM receiver keeps the arm switch where it was)."""
    try:
        if giving_rc and last_frame is not None:
            last_frame.rc = [1500, 1500, 1000, 1500, 1000, 1000, 1000, 1000]
            last_frame.flags &= ~sf.FAILSAFE_TRIGGERED
            end = time.monotonic() + wait_s
            while time.monotonic() < end:
                link.send(msp.MSP_SIMULATOR, last_frame.encode())
                reply = sf.SimReply.decode(link.receive(msp.MSP_SIMULATOR, 0.05) or b"")
                if reply and not reply.armed:
                    break
                time.sleep(0.01)
            # pitch up closes the OSD's stats page: drawn without the simulated battery, it divides by zero cells,
            # which kills a SITL
            last_frame.rc[1] = 2000
            end = time.monotonic() + 0.5
            while time.monotonic() < end:
                link.send(msp.MSP_SIMULATOR, last_frame.encode())
                link.receive(msp.MSP_SIMULATOR, 0.05)
                time.sleep(0.01)
        link.send(msp.MSP_SIMULATOR, sf.LEAVE_HITL)
        time.sleep(0.5)
        if is_armed(link):
            log("INAV is still armed: disarm it with the radio; settings and the diff cannot be saved while armed")
            end = time.monotonic() + 30.0
            while time.monotonic() < end and is_armed(link):
                time.sleep(0.5)
    except (OSError, ConnectionError):
        pass


def run(backend, o):
    log = Console(o.quiet)
    plan = planmod.build(o.plan, o.plan_params) if o.plan else None
    schedule = faultmod.Schedule(faultmod.parse(o.fault))
    link, sitl = connect(o, log)
    sensors = SensorModel(o)
    backend.start(log)
    log("%s connected" % backend.name)
    screen = osdmod.Screen()
    overlay = osd_sock = None
    last_osd = 0.0
    if o.osd:
        font = osdmod.find_font(o.osd_font, log)
        overlay = subprocess.Popen([sys.executable, "-m", "inavsim.osd_overlay", "--port", str(o.osd_port),
                                    "--font", font, "--window", getattr(backend, "window_title", "")])
        osd_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        log("OSD over the %s window (font %s)" % (backend.name, font))
    saved_site = None
    logfile = writer = None
    if o.log:
        logfile = open(o.log, "w", newline="")
        writer = csv.writer(logfile)
        writer.writerow(LOG_COLUMNS)

    reply = None
    motor_us = 1000
    debug = [0] * 8
    servos, motors = [], []
    last_servo = last_status = 0.0
    armed = False
    armed_at = None
    t0 = time.monotonic()
    frames = missed = 0
    report = t0
    stalled_note = 0.0
    last_state = t0
    crashed = False
    plan_memo = {"climb_throttle": (o.plan_params or {}).get("climb_throttle", planmod.DEFAULTS["climb_throttle"])}
    try:
        truth = backend.wait_state(5.0)
        if truth is None:
            raise SystemExit("no state from %s" % backend.name)
        if o.site:
            saved_site = set_site(link, truth, o.site[0], bool(o.site[1]) if len(o.site) > 1 else False, log,
                                  o.site[2] if len(o.site) > 2 else 15.0)
        while True:
            now = time.monotonic()
            t = now - t0
            if o.duration and t > o.duration:
                log("duration reached")
                break
            truth = backend.wait_state(0.1)
            if truth is None:
                if getattr(backend, "failed", None):
                    log(backend.failed + ": the flight ends here")
                    break
                if now - last_state > 30:
                    log("%s's physics has not moved for 30 s: the flight ends here" % backend.name)
                    break
                if now - last_state > 3 and now - stalled_note > 10:
                    stalled_note = now
                    log("%s's physics is not moving: a menu open, a crash, or the simulator paused" % backend.name)
                continue
            last_state = now
            if truth.crashed:
                log("the model crashed")
                crashed = True
                if o.stop_on_crash or plan:
                    break

            rc, radio_lost, phase = None, False, ""
            if plan:
                rc, radio_lost, phase = planmod.sticks(plan, None if armed_at is None else t - armed_at,
                                                       t > 3 and (t - 3) % 3 > 1, truth.agl, plan_memo)
                if phase == "end":
                    log("plan finished")
                    break
            elif o.rc == "sim":
                rc = backend.rc()
            active = schedule.active(now, None if armed_at is None else t - armed_at, debug[0], log)

            frame = sensors.base_frame(truth, now)
            info = sensors.apply(frame, truth, now, active, motor_us, armed)
            frame.rc = rc
            if radio_lost or "failsafe" in active:
                frame.flags |= sf.FAILSAFE_TRIGGERED
            wanted = {msp.MSP_SIMULATOR}
            link.send(msp.MSP_SIMULATOR, frame.encode())
            need_motors, servo_hz = backend.needs()
            if need_motors:
                link.send(msp.MSP_MOTOR)
                wanted.add(msp.MSP_MOTOR)
            if servo_hz and (servo_hz >= 1000 or now - last_servo >= 1.0 / servo_hz):
                last_servo = now
                link.send(msp.MSP_SERVO)
                wanted.add(msp.MSP_SERVO)
            try:
                got = link.receive_many(wanted, 0.05)
            except (OSError, ConnectionError) as e:
                log("INAV connection lost: %s" % e)
                break
            if msp.MSP_MOTOR in got:
                motors = list(struct.unpack_from("<%dH" % (len(got[msp.MSP_MOTOR]) // 2), got[msp.MSP_MOTOR]))
            if msp.MSP_SERVO in got:
                servos = list(struct.unpack_from("<%dH" % (len(got[msp.MSP_SERVO]) // 2), got[msp.MSP_SERVO]))
            reply = sf.SimReply.decode(got.get(msp.MSP_SIMULATOR, b""))
            if reply is None:
                missed += 1
                continue
            frames += 1
            if screen.feed(got[msp.MSP_SIMULATOR][19:]) and osd_sock and now - last_osd >= 0.1:
                last_osd = now
                osd_sock.sendto(screen.pack(), ("127.0.0.1", o.osd_port))
            armed = reply.armed
            motor_us = reply.throttle_us
            debug[reply.debug_index] = reply.debug_value
            backend.set_outputs(reply, motors, servos)

            if armed and armed_at is None:
                armed_at = t
                log("armed")
            if plan and armed_at is None and t > 10 and now - last_status >= 10:
                last_status = now
                d = link.request(msp.MSP2_INAV_STATUS, b"", 0.1)
                if d and len(d) >= 13:
                    flags = struct.unpack_from("<I", d, 9)[0]
                    blockers = " ".join(ARMING_FLAGS.get(i, str(i)) for i in range(32) if flags >> i & 1)
                    if o.port and "NAVIGATION_UNSAFE" in blockers:
                        f = link.request(msp.MSP_FEATURE, b"", 0.1)
                        if f and len(f) >= 4 and not struct.unpack_from("<I", f)[0] & FEATURE_GPS:
                            blockers += (" (INAV turned its GPS feature off at boot, so it ignores the simulated GPS: "
                                         "give the GPS function to a serial port, or set gps_provider = MSP)")
                    if t > ARM_TIMEOUT_S:
                        log("INAV did not arm in %.0f s: %s" % (ARM_TIMEOUT_S, blockers))
                        break
                    log("not armed, arming flags: %s" % blockers)
            if writer:
                writer.writerow(["%.3f" % t, "%.4f" % truth.time, phase, int(armed), "%.7f" % (frame.lat / 1e7),
                                 "%.7f" % (frame.lon / 1e7), "%.2f" % truth.alt_asl,
                                 "" if truth.agl is None else "%.2f" % truth.agl,
                                 "" if truth.airspeed is None else "%.2f" % truth.airspeed, "%.2f" % truth.groundspeed,
                                 frame.roll_dd, frame.pitch_dd, frame.yaw_dd] + ["%.0f" % v for v in frame.acc_mg]
                                + ["%.1f" % v for v in frame.gyro_dps]
                                + ["%.0f" % frame.pressure_pa, "%.2f" % info["baro_low_m"], info["new_gps"],
                                   info["range_cm"], "+".join(active), reply.roll, reply.pitch, reply.yaw,
                                   reply.throttle, rc[2] if rc else ""] + list(reply.attitude_dd) + debug
                                + [" ".join("%.2f" % c for c in getattr(backend, "last_channels", []))])
            if now - report >= 10:
                log("%-14s INAV %.0f frames/s (%d missed), %s, %s m over the ground, %.1f m/s"
                    % (phase or ("armed" if armed else "disarmed"), frames / (now - report), missed, backend.stats(),
                       "?" if truth.agl is None else "%.1f" % truth.agl,
                       truth.airspeed if truth.airspeed is not None else truth.groundspeed))
                frames = missed = 0
                report = now
            if plan and armed_at is not None and not armed and t - armed_at > 5:
                log("disarmed")
                break
    except KeyboardInterrupt:
        log("stopped")
    finally:
        last = frame if "frame" in locals() else None
        leave_hitl(link, last, giving_rc=bool(plan) or o.rc == "sim", log=log)
        if saved_site:
            try:
                restore_site(link, saved_site, log)
            except OSError as e:
                log("site: could not put the board's own back (%s): set safehome 1 and its approach again" % e)
        if o.save_diff:
            # last: the save restarts the board
            try:
                with open(o.save_diff, "w", encoding="utf-8") as f:
                    f.write(cli.diff(link, "diff"))
                log("diff saved in %s (and on the board)" % o.save_diff)
            except (OSError, ConnectionError) as e:
                log("diff not read: %s" % e)
        link.close()
        backend.close()
        if overlay:
            overlay.terminate()
        if logfile:
            logfile.close()
        if sitl and not o.keep_sitl:
            sitl.stop()
    return 2 if crashed else 0
