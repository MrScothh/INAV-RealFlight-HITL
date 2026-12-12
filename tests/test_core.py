"""python -m unittest discover tests"""
import argparse
import struct
import unittest

from inavsim import faults, plans
from inavsim import simframe as sf
from inavsim.sensors import SensorModel, Truth


def options(**kw):
    o = dict(sensor_noise=False, use_imu=False, rangefinder=False, current_sensor=False, no_pitot=False, gps_delay=0.0,
             mag_rotate=0.0, mag_current=False, baro_error=0.0, baro_ground=None, baro_noise=None, seed=1)
    o.update(kw)
    return argparse.Namespace(**o)


def truth(**kw):
    t = dict(time=1.0, lat=45.0, lon=9.0, alt_asl=100.0, agl=5.0, roll_dd=100, pitch_dd=-50, yaw_dd=900,
             acc_mg=(10.0, -20.0, 990.0), gyro_dps=(1.5, -2.0, 3.25), vel_ned=(5.0, 1.0, -0.5), groundspeed=5.1,
             course_deg=11.0, airspeed=12.0, vbat=16.2, current=8.5)
    t.update(kw)
    return Truth(**t)


class Frame(unittest.TestCase):
    def test_roundtrip(self):
        f = SensorModel(options()).base_frame(truth(), 0.0)
        f.rc = [1500, 1500, 1000, 1500, 2000, 1000, 1000, 1000]
        g = sf.SimFrame.decode(f.encode())
        self.assertEqual((g.lat, g.lon, g.alt_cm), (f.lat, f.lon, f.alt_cm))
        self.assertEqual((g.roll_dd, g.pitch_dd, g.yaw_dd), (100, -50, 900))
        self.assertEqual(g.gyro_dps, [1.5, -2.0, 3.25])
        self.assertEqual(g.rc, f.rc)
        self.assertEqual(g.vbat_dv, 162)
        self.assertEqual(g.airspeed_cms, 1200)
        self.assertTrue(g.flags & sf.HAS_NEW_GPS_DATA and g.flags & sf.SIM_RC_INPUT)
        self.assertTrue(g.flags & sf.SIMULATE_BATTERY)          # the simulator's voltage, or INAV has no cells

    def test_plugin_format2(self):
        # the X-Plane plugin's frame: format 2, one flag byte, airspeed and the high flag byte
        flags = sf.ENABLE | sf.HAS_NEW_GPS_DATA | sf.EXT_BATTERY_VOLTAGE | sf.AIRSPEED | sf.EXTENDED_FLAGS
        p = struct.pack("<BB", 2, flags) + struct.pack("<BBiiihhhhh", 2, 12, 450000000, 90000000, 10000, 500, 900, 1, 2, 3)
        p += struct.pack("<9h", 10, 20, 30, 0, 0, 1000, 16, 32, 48) + struct.pack("<i3h", 100000, 16000, 0, 0)
        p += struct.pack("<BH", 150, 1234) + bytes([(sf.PITOT_FAILURE >> 8)])
        g = sf.SimFrame.decode(p)
        self.assertEqual(g.gps_sats, 12)
        self.assertEqual(g.gyro_dps, [1.0, 2.0, 3.0])
        self.assertEqual(g.airspeed_cms, 1234)
        self.assertTrue(g.flags & sf.PITOT_FAILURE)

    def test_plugin_battery_choice_kept(self):
        # a plugin frame without SIMULATE_BATTERY (its battery emulation off) keeps it off through the tool
        f = sf.SimFrame(flags=sf.ENABLE)
        g = sf.SimFrame.decode(sf.SimFrame.decode(f.encode()).encode())
        self.assertFalse(g.flags & sf.SIMULATE_BATTERY)

    def test_reply(self):
        p = struct.pack("<4hBi3h", 10, -20, 30, 200, 3 | 64 | 128, -7, 11, 22, 33)
        r = sf.SimReply.decode(p)
        self.assertEqual((r.roll, r.throttle_us, r.debug_index, r.debug_value), (10, 1700, 3, -7))
        self.assertTrue(r.armed and r.airplane)


class Errors(unittest.TestCase):
    def test_faults_and_rangefinder(self):
        m = SensorModel(options(rangefinder=True))
        t = truth()
        f = m.base_frame(t, 0.0)
        m.apply(f, t, 0.0, {"gps_lost": 0.0, "mag_zero": 0.0}, 1500, True)
        self.assertTrue(f.flags & sf.GPS_TIMEOUT)
        self.assertFalse(f.flags & sf.HAS_NEW_GPS_DATA)
        self.assertEqual(f.mag, [0.0, 0.0, 0.0])
        self.assertEqual(f.range_cm, 500)

    def test_gps_delay(self):
        m = SensorModel(options(gps_delay=0.3))
        first = None
        for k in range(10):
            t = truth(lat=45.0 + k * 1e-5)
            f = m.base_frame(t, k * 0.1)
            m.apply(f, t, k * 0.1, {}, 1000, False)
            if k == 0:
                first = f.lat
            if k == 3:
                self.assertEqual(f.lat, first)       # 0.3 s late: the fix of k = 0

    def test_baro_error(self):
        m = SensorModel(options(baro_error=0.03))
        t = truth(airspeed=20.0)
        f = m.base_frame(t, 0.0)
        p0 = f.pressure_pa
        info = m.apply(f, t, 0.0, {}, 1000, False)
        self.assertAlmostEqual(info["baro_low_m"], 12.0)
        self.assertGreater(f.pressure_pa, p0)       # reads low: more pressure


class Schedule(unittest.TestCase):
    def test_parse_and_timing(self):
        s = faults.Schedule(faults.parse(["gps_lost@10+5,failsafe@state:4"]))
        quiet = lambda *_: None
        self.assertEqual(s.active(0.0, None, 0, quiet), {})
        self.assertIn("gps_lost", s.active(10.0, 10.0, 0, quiet))
        self.assertNotIn("gps_lost", s.active(15.5, 15.5, 0, quiet))
        self.assertIn("failsafe", s.active(16.0, 16.0, 4, quiet))


class Plans(unittest.TestCase):
    def test_every_plan_ends(self):
        for name in plans.PLANS:
            plan = plans.build(name)
            self.assertEqual(plan[-1][1], "end", name)
            self.assertEqual([s[0] for s in plan], sorted(s[0] for s in plan), name)
            rc, lost, phase = plans.sticks(plan, 0.0, False)
            self.assertEqual(len(rc), 8)
            self.assertEqual(rc[4], 2000)             # armed: the switch stays up



class Proxy(unittest.TestCase):
    def test_splitter_keeps_frames_whole(self):
        from inavsim import msp
        a = msp.frame_v2(b"<", msp.MSP_SIMULATOR, b"\x02\x01" + bytes(60))
        b = b"$M<\x00\x65\x65"
        s = msp.Splitter()
        out = s.feed(b"junk" + a[:7]) + s.feed(a[7:] + b)
        self.assertEqual([(v, c, raw) for v, d, c, p, raw in out], [(2, msp.MSP_SIMULATOR, a), (1, 101, b)])


class Profiles(unittest.TestCase):
    def test_profile_fills_defaults_only(self):
        import argparse
        import os
        from inavsim import profile
        from inavsim.__main__ import common_arguments
        from inavsim.backends.realflight import RealFlight
        p = argparse.ArgumentParser()
        common_arguments(p)
        RealFlight.add_arguments(p)
        o = p.parse_args(["--tcp", "127.0.0.1:5760", "--profile", "t28-120", "--reverse", "2"])
        o.plan_params = {}
        profile.apply(o, "realflight", p)
        self.assertTrue(o.config[0].endswith(os.path.join("t28-120", "config.txt")))
        self.assertEqual(o.reverse, "2")              # given here: wins over the profile
        self.assertIn("rotate_pitch", o.plan_params)


def encode_osd(screen, rows, cols, y, x, budget=80):
    """INAV's mspWriteSimulatorOSD in Python: one piece of the screen from (y, x); returns (bytes, next y, next x)."""
    out = bytearray([255, rows, cols, y, x])
    high = blink = False
    count_bytes = 0
    processed = rows
    while count_bytes < budget:
        count, last, blink1 = 0, 0, False
        while True:
            c = screen[y][x] & 0x1FF or 32
            b2 = bool(screen[y][x] & 0x200)
            if count == 0:
                last, blink1 = c, b2
            elif last != c or b2 != blink1 or count == 63:
                break
            count += 1
            x += 1
            if x == cols:
                x, y, processed = 0, y + 1, processed - 1
                if y == rows:
                    y = 0
        cmd = 0
        if blink1 != blink:
            cmd |= 128
            blink = blink1
        if (last > 255) != high:
            cmd |= 64
            high = last > 255
        if count == 1 and cmd == 64:
            out += bytes([255, last & 0xFF])
            count_bytes += 2
        elif count > 2 or cmd or last in (255, 0x100, 0x1FF):
            out += bytes([0, cmd | count, last & 0xFF])
            count_bytes += 3
        elif count == 2:
            out += bytes([last & 0xFF] * 2)
            count_bytes += 2
        else:
            out += bytes([last & 0xFF])
            count_bytes += 1
        if processed <= 0:
            break
    out += bytes([0, 0])
    return bytes(out), y, x


class Osd(unittest.TestCase):
    def test_pieces_build_the_screen(self):
        import random
        from inavsim.osd import Screen
        rnd = random.Random(4)
        rows, cols = 20, 53
        screen = [[32] * cols for _ in range(rows)]
        for _ in range(300):
            r, c = rnd.randrange(rows), rnd.randrange(cols)
            screen[r][c] = rnd.choice([65, 66, 0x10A, 0x1FF, 255, 0x100]) | (0x200 if rnd.random() < 0.2 else 0)
        s = Screen()
        y = x = 0
        for _ in range(200):
            data, y, x = encode_osd(screen, rows, cols, y, x)
            self.assertTrue(s.feed(data))
        want = [((c & 0x1FF) or 32) | (c & 0x200) for row in screen for c in row]
        self.assertEqual(s.chars, want)

    def test_no_osd(self):
        from inavsim.osd import Screen
        self.assertFalse(Screen().feed(bytes([255, 0])))

    def test_mcm_font(self):
        import os
        import tempfile
        from inavsim.osd import read_mcm
        # glyph 0: first row black, white, transparent, transparent then transparent; glyph 1 all white
        glyph0 = ["00100101"] + ["01010101"] * 63
        glyph1 = ["10101010"] * 54 + ["01010101"] * 10
        fd, path = tempfile.mkstemp(suffix=".mcm")
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(["MAX7456"] + glyph0 + glyph1) + "\n")
        try:
            g = read_mcm(path)
        finally:
            os.remove(path)
        self.assertEqual(len(g), 2)
        self.assertEqual(len(g[0]), 12 * 18)
        self.assertEqual(list(g[0][:5]), [0, 1, 2, 2, 2])
        self.assertEqual(set(g[1]), {1})


class RealFlightParts(unittest.TestCase):
    def test_ini_changes_keep_everything_else(self):
        import os
        import tempfile
        from inavsim.backends.rf_session import Ini
        fd, path = tempfile.mkstemp(suffix=".ini")
        with os.fdopen(fd, "wb") as f:
            f.write(b"[Main]\r\nA=INT:1\r\nB=STRING:\xe8\r\n\r\n[Pad]\r\nX=INT:2\r\n")
        try:
            ini = Ini(path)
            ini.set("Main", "A", "INT:5")
            ini.set("Main", "C", "BOOL:No")          # new key, its section exists
            ini.set("Other", "D", "INT:7")           # new section
            ini.delete("Main", "B")
            ini.drop_section("Pad")
            ini.save()
            with open(path, "rb") as f:
                raw = f.read()
            self.assertEqual(raw, b"[Main]\r\nC=BOOL:No\r\nA=INT:5\r\n\r\n[Other]\r\nD=INT:7")
            self.assertIsNone(Ini(path).get("Main", "B"))
            self.assertFalse(os.path.exists(path + ".inavsim"))
        finally:
            os.remove(path)

    def test_chanmap_and_outputs(self):
        import argparse
        from inavsim.backends.realflight import RealFlight, parse_chanmap
        self.assertEqual(parse_chanmap("M01-03,S01-01"), [("M", 0, 2), ("S", 1, 0)])
        with self.assertRaises(SystemExit):
            parse_chanmap("M01-13")
        p = argparse.ArgumentParser()
        RealFlight.add_arguments(p)
        o = p.parse_args(["--chanmap", "M01-03,S01-01,S02-02", "--reverse", "2"])
        rf = RealFlight(o)
        rf.set_outputs(None, [1500], [1000, 1250, 2000])
        self.assertEqual(rf.pool.outputs[:3], [0.25, 0.0, 0.5])     # channel 2 reversed: 1 - 1.0
        with self.assertRaises(SystemExit):
            RealFlight(p.parse_args(["--reverse", "13"]))

    def test_at_rest_only_while_still(self):
        import argparse
        from inavsim.backends.realflight import RealFlight
        p = argparse.ArgumentParser()
        RealFlight.add_arguments(p)
        rf = RealFlight(p.parse_args([]))
        states = []

        class FakePool:
            def wait_newer(self, t, timeout):
                return states.pop(0) if states else None
        rf.pool = FakePool()

        def state(t, pitch, rate):
            # RealFlight's own status until the model is airborne
            return {"currentPhysicsTime-SEC": t, "isTouchingGround": "true", "groundspeed-MPS": 0.0,
                    "inclination-DEG": pitch, "rollRate-DEGpSEC": rate, "accelerationBodyAZ-MPS2": -8.8,
                    "currentAircraftStatus": "CAS-WAITINGTOLAUNCH"}
        rates = []
        for i in range(300):                    # 1 s still, its wheels' jitter as a roll rate
            states.append(state(i / 300, 0.0, 1.5))
            rates.append(rf.wait_state(0.0).gyro_dps[0])
        self.assertEqual(rates[0], 1.5)
        self.assertEqual(set(rates[100:]), {0.0})
        for i in range(60):                     # tipping over at 30 deg/s, still on the ground
            states.append(state(1 + i / 300, -i * 0.1, 30.0))
            truth = rf.wait_state(0.0)
            rates.append(truth.gyro_dps[0])
        self.assertEqual(set(rates[306:]), {30.0})      # within 0.5 deg: 6 states of 3.3 ms
        self.assertAlmostEqual(sum(a * a for a in truth.acc_mg) ** 0.5, 1000.0, 3)     # not RealFlight's 0.9 g

    @staticmethod
    def fed_realflight():
        """A RealFlight backend fed states from a list; state() makes one, on the ground and still by default."""
        import argparse
        from inavsim.backends.realflight import RealFlight
        p = argparse.ArgumentParser()
        RealFlight.add_arguments(p)
        rf = RealFlight(p.parse_args([]))
        states = []

        class FakePool:
            def wait_newer(self, t, timeout):
                return states.pop(0) if states else None
        rf.pool = FakePool()

        def feed(t, roll=0.0, azimuth=0.0, rate=1.5):
            states.append({"currentPhysicsTime-SEC": t, "isTouchingGround": "true", "groundspeed-MPS": 0.0,
                           "roll-DEG": roll, "azimuth-DEG": azimuth, "rollRate-DEGpSEC": rate,
                           "accelerationBodyAZ-MPS2": -8.8})
            return rf.wait_state(0.0)
        return feed

    def test_rest_across_north_and_after_a_reset(self):
        feed = self.fed_realflight()
        # still, the azimuth wavering across north
        rates = [feed(50 + i / 300, azimuth=359.9 if i % 2 else 0.1).gyro_dps[0] for i in range(300)]
        self.assertEqual(set(rates[100:]), {0.0})
        # RealFlight reset: its physics time back to 0, the rest counted again from there
        rates = [feed(i / 300).gyro_dps[0] for i in range(300)]
        self.assertEqual(rates[0], 1.5)
        self.assertEqual(set(rates[100:]), {0.0})

    def test_lying_on_its_side_from_the_first_state(self):
        feed = self.fed_realflight()
        self.assertTrue(feed(5.0, roll=60.0).crashed)
        self.assertFalse(self.fed_realflight()(5.0, roll=10.0).crashed)


class Feed(unittest.TestCase):
    def test_stall_sends_the_last_state_standing_still(self):
        from inavsim import runner
        states, timeouts, clock = [truth(time=1.0), None, None, truth(time=1.1)], [], [0.0]

        class Backend:
            def wait_state(self, timeout):
                timeouts.append(timeout)
                clock[0] += 0.004 if states[0] is not None else timeout
                return states.pop(0)
        feed = runner.StateFeed(Backend(), truth(time=0.9), 0.0)
        got = [feed.next(lambda: clock[0]) for _ in range(4)]
        self.assertEqual([stalled for _, stalled in got], [False, True, True, False])
        self.assertEqual(got[1][0].gyro_dps, (0.0, 0.0, 0.0))
        self.assertEqual((got[1][0].time, got[3][0].time), (1.0, 1.1))
        self.assertEqual(timeouts[0], runner.STALL_S)

    def test_a_slower_simulator_is_not_a_stalled_one(self):
        from inavsim import runner
        clock, due = [0.0], [0.025]

        class Backend:
            def wait_state(self, timeout):       # a state every 25 ms, slower than the first threshold of 20
                if clock[0] + timeout < due[0]:
                    clock[0] += timeout
                    return None
                clock[0] = due[0]
                due[0] += 0.025
                return truth()
        feed = runner.StateFeed(Backend(), truth(), 0.0)
        got = [feed.next(lambda: clock[0])[1] for _ in range(400)]
        self.assertTrue(any(got[:10]))
        self.assertFalse(any(got[-200:]))

    def test_no_new_fix_while_stalled(self):
        m = SensorModel(options())
        self.assertFalse(m.base_frame(truth(), 10.0, gps=False).flags & sf.HAS_NEW_GPS_DATA)
        self.assertTrue(m.base_frame(truth(), 10.0).flags & sf.HAS_NEW_GPS_DATA)


class LeaveHitl(unittest.TestCase):
    def test_disarms_closes_stats_and_leaves(self):
        from inavsim import msp, runner
        from inavsim import simframe as sf

        class FakeLink:
            def __init__(self):
                self.sent = []

            def send(self, cmd, payload=b""):
                self.sent.append((cmd, payload))

            def receive(self, cmd, wait_s):
                # INAV's reply: disarmed (attitude and the rest zero)
                return bytes(19) if cmd == msp.MSP_SIMULATOR else None

            def request(self, cmd, payload=b"", wait_s=0.5):
                self.send(cmd, payload)
                return struct.pack("<HHHHI", 0, 0, 0, 0, 0)         # MSP2_INAV_STATUS: not armed

        link = FakeLink()
        frame = sf.SimFrame(flags=sf.ENABLE)
        frame.rc = [1500] * 8
        runner.leave_hitl(link, frame, True, lambda text: None, wait_s=0.2)
        sims = [p for c, p in link.sent if c == msp.MSP_SIMULATOR]
        self.assertEqual(sims[-1], sf.LEAVE_HITL)
        self.assertTrue(any(sf.SimFrame.decode(p).rc[1] == 2000 for p in sims[:-1]))     # pitch up: stats closed
        self.assertIn(msp.MSP2_INAV_STATUS, [c for c, _ in link.sent])


class Still(unittest.TestCase):
    def test_nothing_moves(self):
        truth = Truth(time=1.0, lat=45.0, lon=9.0, alt_asl=100.0, roll_dd=300, pitch_dd=-100, yaw_dd=900,
                      acc_mg=(50.0, -400.0, 300.0), gyro_dps=(-77.0, 40.0, 3.0), vel_ned=(5.0, 0.0, 0.0))
        still = truth.still()
        self.assertEqual(still.gyro_dps, (0.0, 0.0, 0.0))
        self.assertAlmostEqual(sum(a * a for a in still.acc_mg) ** 0.5, 1000.0, 3)
        self.assertEqual((still.roll_dd, still.vel_ned, truth.gyro_dps[0]), (300, (5.0, 0.0, 0.0), -77.0))
        level = Truth(time=1.0, lat=45.0, lon=9.0, alt_asl=100.0, yaw_dd=1234, acc_mg=(0.0, 0.0, 900.0)).still()
        for a, b in zip(level.acc_mg, (0.0, 0.0, 1000.0)):
            self.assertAlmostEqual(a, b, 6)


class AttitudeCheck(unittest.TestCase):
    def check(self, sensors, mag_rotate=0.0):
        from inavsim import runner

        class FakeLink:
            def request(self, cmd, payload=b"", wait_s=0.5):
                return struct.pack("<HHHHBI", 0, 0, sensors, 0, 0, 0)          # MSP2_INAV_STATUS
        return runner.AttitudeCheck(FakeLink(), argparse.Namespace(mag_rotate=mag_rotate))

    @staticmethod
    def reply(roll, pitch, yaw):
        return sf.SimReply.decode(bytes(13) + struct.pack("<3h", roll, pitch, yaw))

    def test_arms_once_the_attitude_agrees(self):
        frame = sf.SimFrame(flags=sf.ENABLE)
        frame.roll_dd, frame.pitch_dd, frame.yaw_dd = 5, 13, 3590
        check = self.check(sensors=1 | 4)                  # accelerometer and compass
        check.feed(frame, self.reply(5, 13, 2700), 1.0, lambda text: None, "sim")
        self.assertIsNone(check.ready_at)                  # heading 89 deg off
        self.assertFalse(any(check.arm_switch(t / 10) for t in range(200)))
        self.assertIn("0/0/89 deg", check.why())
        check.feed(frame, self.reply(-10, 40, 20), 6.0, lambda text: None, "sim")      # 3 deg across north
        self.assertEqual(check.ready_at, 6.0)
        self.assertFalse(check.arm_switch(6.5))
        self.assertTrue(check.arm_switch(7.5))

    def test_heading_ignored_without_a_compass_or_turned_on_purpose(self):
        frame = sf.SimFrame(flags=sf.ENABLE)
        for check in (self.check(sensors=1), self.check(sensors=1 | 4, mag_rotate=30.0)):
            check.feed(frame, self.reply(10, -10, 900), 2.0, lambda text: None, "sim")
            self.assertEqual(check.ready_at, 2.0)
            self.assertTrue(check.arm_switch(4.5))       # never before 3 s into the flight
            self.assertFalse(check.arm_switch(2.5))


if __name__ == "__main__":
    unittest.main()
