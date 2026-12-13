"""RealFlight Link (FlightAxis, the SOAP interface of RealFlight 9.5S and Evolution on port 18083).

RealFlight answers a request after its next frame, but each connection then waits on Windows' 15.6 ms timer: one
connection gets about 100 states a second. A pool of kept-alive connections gets every physics step RealFlight makes,
one per frame (about 300 a second at 300 FPS)."""
import collections
import http.client
import math
import re
import threading
import time

from .. import geo
from ..sensors import Truth

PORT = 18083
# RealFlight's terrain is the Sierra Nevada; its (0, 0) where INAV's SITL places it
ORIGIN_LAT = 36.910610
ORIGIN_LON = -2.876605
# on the ground the accelerations come from the velocity over this long: RealFlight's own miss the touchdown's impact
# and read 0.73-0.9 g; over one state its wheels' bounce is noise of 1 g, over 40 ms as much as RealFlight's own
ACC_BASELINE_S = 0.04


class FlightAxis:
    """One kept-alive HTTP connection to RealFlight Link."""

    def __init__(self, host):
        self.host = host
        self.conn = None

    def call(self, action, body):
        envelope = ('<?xml version="1.0" encoding="utf-8"?><soap:Envelope '
                    'xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>%s</soap:Body></soap:Envelope>'
                    % body)
        for attempt in range(2):
            try:
                if self.conn is None:
                    self.conn = http.client.HTTPConnection(self.host, PORT, timeout=2)
                self.conn.request("POST", "/", envelope.encode(), {"Content-Type": "text/xml; charset=utf-8",
                                                                   "SOAPAction": action, "Connection": "Keep-Alive"})
                response = self.conn.getresponse()
                text = response.read().decode(errors="replace")
                if response.getheader("Connection", "").lower() == "close":
                    self.conn.close()
                    self.conn = None
                return response.status, text
            except (OSError, http.client.HTTPException):
                if self.conn:
                    self.conn.close()
                self.conn = None
                if attempt:
                    raise
        return 0, ""

    def simple(self, action):
        try:
            return self.call(action, "<%s><a>1</a><b>2</b></%s>" % (action, action))[0]
        except (OSError, http.client.HTTPException):
            return 0

    def exchange_text(self, channels):
        """The channels sent, RealFlight's state back as its raw reply (None on an error)."""
        items = "".join("<item>%.4f</item>" % min(max(c, 0.0), 1.0) for c in channels)
        status, text = self.call("ExchangeData", "<ExchangeData><pControlInputs><m-selectedChannels>4095"
                                                 "</m-selectedChannels><m-channelValues-0to1>%s</m-channelValues-0to1>"
                                                 "</pControlInputs></ExchangeData>" % items)
        return text if status == 200 else None

    @staticmethod
    def parse_state(text):
        state = {}
        for name, value in re.findall(r"<m-([A-Za-z0-9-]+)>([^<]*)</m-", text):
            try:
                state[name] = float(value)
            except ValueError:
                state[name] = value
        block = re.search(r"<m-channelValues-0to1[^>]*>(.*?)</m-channelValues-0to1>", text, re.S)
        state["channels"] = [float(v) for v in re.findall(r"<item>([^<]*)</item>", block.group(1))] if block else []
        return state


PHYSICS_TIME = re.compile(r"<m-currentPhysicsTime-SEC>([^<]*)<")


def is_newer(t, than):
    # a reset can start RealFlight's physics clock again from zero
    return t > than or t < than - 1.0


class Pool:
    """Several connections exchanging at once, each with the latest outputs; the newest state by physics time kept."""

    def __init__(self, host, connections):
        self.host = host
        self.connections = connections
        self.lock = threading.Condition()
        self.outputs = [0.5, 0.5, 0.0, 0.5] + [0.0] * 8   # until INAV answers: centred, throttle off, gear down
        self.state = None
        self.physics_time = -1.0
        self.replies = 0
        self.errors = 0
        self.stop = False
        self.threads = []

    def start(self):
        control = FlightAxis(self.host)
        # restore first: a connection broken earlier leaves RealFlight half-injected for about 30 s
        control.simple("RestoreOriginalControllerDevice")
        if control.simple("InjectUAVControllerInterface") != 200:
            return False
        for _ in range(self.connections):
            t = threading.Thread(target=self._worker, daemon=True)
            t.start()
            self.threads.append(t)
        return True

    def _worker(self):
        rf = FlightAxis(self.host)
        while not self.stop:
            with self.lock:
                outputs = list(self.outputs)
            try:
                text = rf.exchange_text(outputs)
                m = PHYSICS_TIME.search(text) if text else None
                t = float(m.group(1)) if m else None
            except Exception:           # whatever happens, the worker keeps the pool full
                t = None
            if t is None:
                with self.lock:
                    self.errors += 1
                time.sleep(0.05)
                continue
            with self.lock:
                self.replies += 1
                newer = is_newer(t, self.physics_time)
            if not newer:
                continue
            # most replies repeat a state already seen: the whole of one is read only when it is newer
            try:
                st = FlightAxis.parse_state(text)
            except ValueError:
                continue
            with self.lock:
                if is_newer(t, self.physics_time):
                    self.physics_time = t
                    self.state = st
                    self.lock.notify_all()

    def set_outputs(self, channels):
        with self.lock:
            self.outputs = channels

    def wait_newer(self, than, timeout):
        with self.lock:
            if not is_newer(self.physics_time, than):
                self.lock.wait(timeout)
            return self.state if is_newer(self.physics_time, than) else None

    def close(self):
        self.stop = True
        for t in self.threads:
            t.join(timeout=3)
        FlightAxis(self.host).simple("RestoreOriginalControllerDevice")


def azimuth_to_yaw(azimuth):
    """RealFlight's azimuth to INAV's heading, as INAV's SITL converts it [deg]."""
    if azimuth < 0:
        azimuth += 360.0
    return 360.0 - math.fmod(azimuth + 90.0, 360.0)


def parse_chanmap(text):
    """INAV SITL's --chanmap: M01-03 sends motor 1 to RealFlight channel 3, S01-01 servo 1 (as in smix) to channel 1."""
    out = []
    for item in text.split(","):
        item = item.strip().upper()
        m = re.fullmatch(r"([MS])(\d+)-(\d+)", item)
        if not m:
            raise SystemExit("bad --chanmap item %s (e.g. M01-03,S01-01)" % item)
        kind, index, channel = m.group(1), int(m.group(2)), int(m.group(3))
        if not 1 <= channel <= 12:
            raise SystemExit("RealFlight has channels 1-12: %s" % item)
        out.append((kind, index - 1 if kind == "M" else index, channel - 1))
    return out


class RealFlight:
    name = "RealFlight"

    @staticmethod
    def add_arguments(p):
        g = p.add_argument_group("RealFlight")
        g.add_argument("--host", default="127.0.0.1", help="the PC running RealFlight")
        g.add_argument("--connections", type=int, default=8, help="parallel RealFlight Link connections")
        g.add_argument("--reset", action="store_true", help="put the model back on its start position first")
        g.add_argument("--chanmap", help="INAV's motor and servo outputs to RealFlight channels, as INAV's SITL "
                                         "--chanmap (e.g. M01-03,S01-01,S02-02,S03-04): for multirotors and any "
                                         "model mixed by INAV. Without it: INAV's stabilised roll, pitch, throttle "
                                         "and yaw on channels 1-4")
        g.add_argument("--reverse", default="", help="RealFlight channels to reverse, e.g. 2,4")
        g.add_argument("--gear-servo", type=int, help="without --chanmap: the servo (as in smix) driving the retracts, "
                                                      "over 1750 us is up (RealFlight channel 7)")
        g.add_argument("--flaps-servo", type=int, help="without --chanmap: the servo driving the flaps, 1500 us up, "
                                                       "2000 us full (RealFlight channel 6)")
        g.add_argument("--rf-manage", choices=("auto", "off"), default="auto",
                       help="auto: when RealFlight is closed, start it with the settings INAV needs (Link on, no pause "
                            "out of focus, no start-up dialogs, the profile's model and airport) and put the user's "
                            "own back at the end; off: leave RealFlight to you")
        g.add_argument("--rf-graphics", choices=("fast", "keep"), default="fast",
                       help="fast: shadows, anti-aliasing, bloom and water effects off for this run (one physics "
                            "step per frame: more frames, more states for INAV)")
        g.add_argument("--rf-virtual-pad", choices=("auto", "on", "off"), default="auto",
                       help="a virtual game controller (vgamepad) when none is connected: RealFlight wants one")
        g.add_argument("--rf-camera", choices=("chase", "keep"), default="chase",
                       help="chase: RealFlight's chase camera where the airport has one (3D airports, not photo "
                            "fields), put back as it was at the end")
        g.add_argument("--rf-vehicle", help="the model to load (a profile gives its own)")
        g.add_argument("--rf-airport", help="the airport to load (a profile gives its own)")
        g.add_argument("--rf-ini", help="RealFlight's ini, if not in Documents")
        g.add_argument("--rf-exe", help="RealFlight64.exe, if not in a Steam library")

    def __init__(self, o):
        self.o = o
        self.pool = Pool(o.host, o.connections)
        self.chanmap = parse_chanmap(o.chanmap) if o.chanmap else None
        try:
            self.reverse = {int(c) for c in o.reverse.split(",") if c.strip()}
        except ValueError:
            raise SystemExit("--reverse takes channel numbers, e.g. 2,4")
        if any(not 1 <= c <= 12 for c in self.reverse):
            raise SystemExit("RealFlight has channels 1-12: --reverse %s" % o.reverse)
        self.physics_time = -1.0
        self.last = None
        self.rest_attitude = self.rest_since = None
        self.velocities = collections.deque()      # (physics time, velocity NED) for the accelerations on the ground
        self.last_seen = self.last_check = 0.0
        self.failed = None
        self.camera_before = None
        self.priority_before = {}
        self.pids = []
        from .rf_session import Session
        self.session = Session(o)

    def start(self, log):
        self.session.log = log
        started = self.session.start(self.o.rf_vehicle, self.o.rf_airport, getattr(self.o, "profile_data", None))
        # a model RealFlight has just loaded can start out flagged as crashed until a reset
        if (self.o.reset or started) and FlightAxis(self.o.host).simple("ResetAircraft") != 200:
            raise SystemExit("RealFlight Link does not answer: RealFlight running, out of its menus, Link enabled?")
        if not self.pool.start():
            raise SystemExit("RealFlight Link refused the controls: RealFlight running, out of its menus, "
                             "RealFlight Link enabled (Settings > Physics > Quality)?")
        st = self.pool.wait_newer(-1.0, 5.0)
        if st and st.get("currentAircraftStatus") == "CAS-CRASHED":
            self.reset(log, "the model was lying crashed")
        from .. import priority
        from .rf_session import realflight_running
        # looked up once: tasklist takes half a second, too long for the flight loop
        self.pids = realflight_running()
        self.priority_before = priority.raise_all(self.pids, log, "RealFlight")
        if self.o.rf_camera == "chase":
            self.chase_camera(log)

    def reset(self, log, why):
        log("%s: put back on its start position" % why)
        FlightAxis(self.o.host).simple("ResetAircraft")
        time.sleep(1.0)

    def chase_camera(self, log):
        from .rf_session import camera_menu, menu_command
        end = time.monotonic() + 5.0
        while True:
            cam = camera_menu()
            if cam is None:
                log("RealFlight's window not found: the camera stays as it is")
                return
            if cam["F3"][2] or time.monotonic() > end:
                break
            time.sleep(0.5)
        if not cam["F3"][2]:
            # RealFlight greys every camera type on photo fields: their view is the photo's
            log("RealFlight: a photo field, the camera stays at the pilot's position")
            return
        if cam["F3"][1]:
            return
        self.camera_before = next((k for k, v in cam.items() if v[1]), None)
        menu_command(cam["F3"][0])
        log("RealFlight: chase camera")

    def window_handle(self):
        from .rf_session import realflight_window
        return realflight_window()

    def needs(self):
        """(motor outputs every frame, servo outputs per second)"""
        if self.chanmap:
            return any(k == "M" for k, _, _ in self.chanmap), 1000 if any(k == "S" for k, _, _ in self.chanmap) else 0
        return False, 10 if (self.o.gear_servo is not None or self.o.flaps_servo is not None) else 0

    def wait_state(self, timeout):
        st = self.pool.wait_newer(self.physics_time, timeout)
        if st is None:
            now = time.monotonic()
            if self.last_seen and now - self.last_seen > 2.0 and now - self.last_check > 2.0:
                self.last_check = now
                from .rf_session import dismiss_error_dialogs
                if dismiss_error_dialogs(self.pids):
                    self.failed = "RealFlight hit an internal error (its error report declined)"
            return None
        self.last_seen = time.monotonic()
        self.physics_time = now = st.get("currentPhysicsTime-SEC", self.physics_time)
        self.last = st
        lat, lon = geo.offset(ORIGIN_LAT, ORIGIN_LON, st.get("aircraftPositionX-MTR", 0.0),
                              -st.get("aircraftPositionY-MTR", 0.0))
        u, v, w = (st.get("velocityWorldU-MPS", 0.0), st.get("velocityWorldV-MPS", 0.0),
                   st.get("velocityWorldW-MPS", 0.0))
        touching = st.get("isTouchingGround") in ("true", 1.0)
        speed = st.get("groundspeed-MPS", 0.0)
        status = st.get("currentAircraftStatus")
        attitude = roll, inclination, azimuth = (st.get("roll-DEG", 0.0), st.get("inclination-DEG", 0.0),
                                                 st.get("azimuth-DEG", 0.0))
        # at rest: on the ground, not moving, its attitude held within 0.5 deg for 0.3 s (a quad tipping over as it
        # lifts off still touches the ground)
        if (not touching or speed >= 0.3 or self.rest_attitude is None or now < self.rest_since
                or max(abs((a - b + 180.0) % 360.0 - 180.0) for a, b in zip(attitude, self.rest_attitude)) > 0.5):
            self.rest_attitude, self.rest_since = attitude, now
        resting = touching and now - self.rest_since > 0.3
        roll_dd, pitch_dd = round(roll * 10), round(-inclination * 10)
        yaw_dd = round(azimuth_to_yaw(azimuth) * 10) % 3600
        velocity = (v, -u, w)
        if self.velocities and now < self.velocities[-1][0]:
            self.velocities.clear()
        self.velocities.append((now, velocity))
        while len(self.velocities) > 2 and now - self.velocities[1][0] >= ACC_BASELINE_S:
            self.velocities.popleft()
        then, before = self.velocities[0]
        if touching and not resting and now > then:
            # the specific force of the model's own motion: what an accelerometer reads, the touchdown's impact included
            a = [(x - y) / (now - then) / geo.GRAVITY * 1000 for x, y in zip(velocity, before)]
            acc = tuple(geo.earth_to_body((a[0], a[1], 1000.0 - a[2]),
                                          geo.quaternion_from_rpy(roll_dd, pitch_dd, yaw_dd)))
        elif resting or status == "CAS-WAITINGTOLAUNCH":
            # its accelerations mean nothing before the launch, and at rest it gives a noisy 0.9 g, which keeps INAV's
            # landing detector from seeing the landing
            acc = geo.gravity_mg(roll_dd, pitch_dd, yaw_dd)
        else:
            acc = (st.get("accelerationBodyAX-MPS2", 0.0) / geo.GRAVITY * 1000,
                   -st.get("accelerationBodyAY-MPS2", 0.0) / geo.GRAVITY * 1000,
                   -st.get("accelerationBodyAZ-MPS2", 0.0) / geo.GRAVITY * 1000)
        if resting:
            # wheel jitter as rates (1 deg/s on average), which INAV's attitude estimate integrates; before the launch
            # its rates are real (a quad tipping over as it lifts off)
            gyro = (0.0, 0.0, 0.0)
        else:
            # RealFlight's yaw rate is positive nose left, which is INAV's convention (measured in a turn)
            gyro = (st.get("rollRate-DEGpSEC", 0.0), -st.get("pitchRate-DEGpSEC", 0.0), st.get("yawRate-DEGpSEC", 0.0))
        return Truth(time=now, lat=lat, lon=lon, alt_asl=st.get("altitudeASL-MTR", 0.0), agl=st.get("altitudeAGL-MTR"),
                     roll_dd=roll_dd, pitch_dd=pitch_dd, yaw_dd=yaw_dd, acc_mg=acc, gyro_dps=gyro, vel_ned=velocity,
                     groundspeed=speed, course_deg=math.degrees(math.atan2(-u, v)) % 360.0,
                     airspeed=st.get("airspeed-MPS", 0.0), vbat=st.get("batteryVoltage-VOLTS"),
                     current=st.get("batteryCurrentDraw-AMPS"),
                     # a crash, or a model lying on its side or back (RealFlight does not always call that one), seen
                     # from its first state on
                     crashed=status == "CAS-CRASHED" or (touching and speed < 0.3 and abs(roll) > 45.0))

    def rc(self):
        """RealFlight's own controller, channels 1-8, in us."""
        ch = self.last.get("channels", []) if self.last else []
        return [1000 + 1000 * c for c in ch[:8]] if len(ch) >= 8 else None

    def set_outputs(self, reply, motors, servos):
        channels = [0.0] * 12
        if self.chanmap:
            for kind, index, channel in self.chanmap:
                values = motors if kind == "M" else servos
                if index < len(values):
                    channels[channel] = min(max((values[index] - 1000) / 1000.0, 0.0), 1.0)
        else:
            # the INAV copy of a model: 1 aileron (right high), 2 elevator (nose down high), 3 throttle, 4 rudder
            # (right high; INAV's positive yaw is to the left), 6 flaps up, 7 gear down
            channels[0] = 0.5 + reply.roll / 1000.0
            channels[1] = 0.5 + reply.pitch / 1000.0
            channels[2] = (reply.throttle + 500) / 1000.0
            channels[3] = 0.5 - reply.yaw / 1000.0
            if self.o.flaps_servo is not None and len(servos) > self.o.flaps_servo:
                channels[5] = min(max((servos[self.o.flaps_servo] - 1500) / 500.0, 0.0), 1.0)
            if self.o.gear_servo is not None and len(servos) > self.o.gear_servo:
                channels[6] = 1.0 if servos[self.o.gear_servo] > 1750 else 0.0
        for c in self.reverse:
            channels[c - 1] = 1.0 - channels[c - 1]
        self.pool.set_outputs(channels)
        self.last_channels = channels

    def stats(self):
        with self.pool.lock:
            replies, errors = self.pool.replies, self.pool.errors
            self.pool.replies = self.pool.errors = 0
        return "RealFlight %d states (%d errors) since the last line" % (replies, errors)

    def close(self):
        self.pool.close()
        if not self.session.started:
            # the user's own RealFlight stays open: its priority back
            from .. import priority
            priority.restore(self.priority_before)
        if self.camera_before and not self.session.started:
            # the user's own RealFlight stays open: their camera back
            from .rf_session import camera_menu, menu_command
            cam = camera_menu()
            if cam and self.camera_before in cam:
                menu_command(cam[self.camera_before][0])
        self.session.stop()
