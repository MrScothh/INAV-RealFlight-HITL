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


if __name__ == "__main__":
    unittest.main()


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
