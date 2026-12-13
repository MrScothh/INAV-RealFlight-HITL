"""The RealFlight backend's own tests; tests/test_core.py is the core's, the same in the X-Plane repository."""
import unittest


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

        def feed(t, roll=0.0, pitch=0.0, azimuth=0.0, rate=1.5, status=None):
            states.append({"currentPhysicsTime-SEC": t, "isTouchingGround": "true", "groundspeed-MPS": 0.0,
                           "roll-DEG": roll, "inclination-DEG": pitch, "azimuth-DEG": azimuth, "rollRate-DEGpSEC": rate,
                           "accelerationBodyAZ-MPS2": -8.8, "currentAircraftStatus": status})
            return rf.wait_state(0.0)
        return feed

    def test_at_rest_only_while_still(self):
        # RealFlight's own status until the model is airborne
        feed = self.fed_realflight()
        rates = [feed(i / 300, status="CAS-WAITINGTOLAUNCH").gyro_dps[0] for i in range(300)]   # wheels' jitter
        self.assertEqual(rates[0], 1.5)
        self.assertEqual(set(rates[100:]), {0.0})
        for i in range(60):                     # tipping over at 30 deg/s, still on the ground
            truth = feed(1 + i / 300, pitch=-i * 0.1, rate=30.0, status="CAS-WAITINGTOLAUNCH")
            rates.append(truth.gyro_dps[0])
        self.assertEqual(set(rates[306:]), {30.0})      # within 0.5 deg: 6 states of 3.3 ms
        self.assertAlmostEqual(sum(a * a for a in truth.acc_mg) ** 0.5, 1000.0, 3)     # not RealFlight's 0.9 g

    def test_rest_across_north_and_after_a_reset(self):
        feed = self.fed_realflight()
        # still, the azimuth wavering across north
        rates = [feed(50 + i / 300, azimuth=359.9 if i % 2 else 0.1).gyro_dps[0] for i in range(300)]
        self.assertEqual(set(rates[100:]), {0.0})
        # RealFlight reset: its physics time back to 0, the rest counted again from there
        rates = [feed(i / 300).gyro_dps[0] for i in range(300)]
        self.assertEqual(rates[0], 1.5)
        self.assertEqual(set(rates[100:]), {0.0})

    def test_touchdown_felt_on_the_accelerometer(self):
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

        def feed(t, touching, down, az):
            states.append({"currentPhysicsTime-SEC": t, "isTouchingGround": touching, "velocityWorldW-MPS": down,
                           "accelerationBodyAZ-MPS2": az, "groundspeed-MPS": 0.0})
            return rf.wait_state(0.0).acc_mg[2]
        air = [feed(i / 250, "false", 0.5, -9.81) for i in range(50)]          # descending at 0.5 m/s
        self.assertAlmostEqual(air[-1], 1000.0, 0)                             # in the air: RealFlight's own
        ground = [feed(0.2 + i / 250, "true", 0.0, -8.8) for i in range(1, 30)]   # stopped by the ground
        # the 0.5 m/s stop within 40 ms is 1.3 g more, not RealFlight's 0.9 g
        self.assertGreater(max(ground[:10]), 2000.0)
        self.assertAlmostEqual(sum(ground[:10]) / 10 - 1000.0, 0.5 / 0.04 / 9.80665 * 1000, -2)
        self.assertAlmostEqual(ground[20], 1000.0, 0)                          # then 1 g, still touching

    def test_lying_on_its_side_from_the_first_state(self):
        feed = self.fed_realflight()
        self.assertTrue(feed(5.0, roll=60.0).crashed)
        self.assertFalse(self.fed_realflight()(5.0, roll=10.0).crashed)


if __name__ == "__main__":
    unittest.main()
