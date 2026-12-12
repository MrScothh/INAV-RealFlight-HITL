"""A flight log of inavsim (--log) in figures, per phase: height, speed, attitude, oscillation, saturated outputs,
and how it ended (crash, landing, where).

    python tools/flight_report.py flight.csv [--site-m 60]

Oscillation is the RMS of the rate signal after a 0.5 s moving average is taken off: what a too-high P or D shows."""
import argparse
import csv
import math
from collections import OrderedDict


def f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return float("nan")


def detrend_rms(xs, n):
    if len(xs) < n * 2:
        return float("nan")
    out = []
    for i in range(n, len(xs) - n):
        avg = sum(xs[i - n:i + n]) / (2 * n)
        out.append((xs[i] - avg) ** 2)
    return math.sqrt(sum(out) / len(out))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log")
    ap.add_argument("--site-m", type=float, help="the --site distance, printed next to the touchdown for comparison (the "
                                                    "positions are those INAV was sent, after GPS delay and faults)")
    a = ap.parse_args()
    rows = list(csv.DictReader(open(a.log, newline="")))
    if not rows:
        raise SystemExit("empty log")
    rate = len(rows) / max(f(rows[-1]["t"]) - f(rows[0]["t"]), 1e-3)
    half = max(2, int(rate * 0.25))
    phases = OrderedDict()
    for r in rows:
        phases.setdefault(r["phase"] or ("armed" if r["armed"] == "1" else "disarmed"), []).append(r)
    print("%d frames, %.0f per second" % (len(rows), rate))
    print("%-14s %6s %6s %6s %6s %6s %7s %7s %7s %6s %6s" % ("phase", "s", "agl", "agl", "speed", "speed", "osc p", "osc q",
                                                           "osc r", "sat %", "thr"))
    print("%-14s %6s %6s %6s %6s %6s %7s %7s %7s %6s %6s" % ("", "", "min", "max", "min", "max", "deg/s", "deg/s",
                                                           "deg/s", "", "avg"))
    for name, rs in phases.items():
        agl = [f(r["agl"]) for r in rs if r["agl"]]
        spd = [f(r["airspeed"] or r["groundspeed"]) for r in rs]
        sat = sum(1 for r in rs if max(abs(f(r["out_roll"])), abs(f(r["out_pitch"])), abs(f(r["out_yaw"]))) >= 495)
        osc = [detrend_rms([f(r[k]) for r in rs], half) for k in ("gx", "gy", "gz")]
        print("%-14s %6.1f %6.1f %6.1f %6.1f %6.1f %7.1f %7.1f %7.1f %6.1f %6.0f" % (
            name[:14], f(rs[-1]["t"]) - f(rs[0]["t"]), min(agl or [0]), max(agl or [0]), min(spd), max(spd),
            osc[0], osc[1], osc[2], 100.0 * sat / len(rs), sum(f(r["out_throttle"]) for r in rs) / len(rs) + 1500))

    # the end: the last airborne moment and the first contact after it
    armed = [r for r in rows if r["armed"] == "1"]
    if armed:
        airborne = [i for i, r in enumerate(rows) if r["agl"] and f(r["agl"]) > 2.0]
        if airborne:
            last_air = airborne[-1]
            touch = next((i for i in range(last_air, len(rows)) if f(rows[i]["agl"]) < 0.4), None)
            if touch is not None:
                r = rows[touch]
                dt = f(rows[touch]["t"]) - f(rows[last_air]["t"])
                sink = (f(rows[last_air]["agl"]) - f(r["agl"])) / dt if dt > 0 else float("nan")
                lat0, lon0 = f(rows[0]["lat"]), f(rows[0]["lon"])
                dn = (f(r["lat"]) - lat0) * 111194.9
                de = (f(r["lon"]) - lon0) * 111194.9 * math.cos(math.radians(lat0))
                print("touchdown at %.1f s: %.1f m/s, sink from 2 m %.2f m/s, %.0f m north %.0f m east of the start"
                      % (f(r["t"]), f(r["airspeed"] or r["groundspeed"]), sink, dn, de))
                if a.site_m:
                    print("  (the site was %.0f m ahead of the start)" % a.site_m)
        print("armed %.1f s; last row: phase %s, armed %s" % (f(armed[-1]["t"]) - f(armed[0]["t"]), rows[-1]["phase"],
                                                             rows[-1]["armed"]))


if __name__ == "__main__":
    main()
