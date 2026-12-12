"""Makes an INAV copy of a RealFlight aeroplane (.rfvehicle in Documents/RealFlight Evolution/Vehicles/CustomVehicles),
as INAV's RealFlight page asks: every servo straight on a receiver channel, no simulated flight controller or mixers
in between, no expo and no low rates. The original file is not touched. With --profile it also writes the base of an
inavsim profile: INAV's mixer driving every one of those channels, and the --chanmap that sends them to RealFlight.

    python tools/make_inav_model.py "<model> (Manual).rfvehicle" [--name "<model> INAV"] [--profile NAME]
    python tools/make_inav_model.py "<model>.rfvehicle" --report        only list the servos and their channels

Servos are recognised by their names: aileron -> channel 1, elevator -> 2, throttle -> 3, rudder -> 4; retracts and
flaps keep the channel the model's software radio gives them (on the T-28 1.2 m: 7 and 6); a steerable wheel follows
the rudder servo.
A servo the script does not recognise is listed and left as it is. Check the copy in RealFlight's aircraft editor.

In the profile, INAV's channel 7 moves gear and flaps together, as a pilot's three-position switch: 1000 gear up and
flaps up, 1500 gear down with half flaps, 2000 gear down with full flaps.
"""
import argparse
import json
import os
import re
import sys

FUNCTIONS = (("aileron", "aileron"), ("elevator", "elevator"), ("throttle", "throttle"), ("rudder", "rudder"),
             ("retract", "gear"), ("gear", "gear"), ("flap", "flaps"))
FIXED = {"aileron": 1, "elevator": 2, "throttle": 3, "rudder": 4}
SPARE = ("gear", "flaps")
PROFILES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "profiles", "realflight")


def servos(s):
    """(id, name, function, connection, block) for every servo of the model."""
    out = []
    for block in re.finditer(r"SUBGROUP\[#(\d+)\](.*?)ENDGROUP\[#\1\]", s, re.S):
        body = block.group(2)
        name = re.search(r"UserNameTSTRING=STRING:([^\r\n]*)", body)
        if "Type=STRING:PhysicalServo" not in body or not name:
            continue
        conn = re.search(r"ConnectTo_InternalName=INT:(-?\d+)", body)
        low = name.group(1).lower()
        function = next((f for word, f in FUNCTIONS if word in low), None)
        out.append((block.group(1), name.group(1), function, int(conn.group(1)) if conn else None, block))
    return out


def radio_outputs(s):
    """The model's software radio: {output: [(channel, reversed)]}. A servo connects to a radio output (1-8), and each
    output is fed by controller inputs 100+: channel 1 is input 100. RealFlight Link's channels replace those inputs, so
    a servo's channel is found through its output (the T-28 1.2 m: retracts on output 5, fed by channel 7)."""
    if "[AirplaneSoftwareRadio]" not in s or "[Main]" not in s:
        return {}
    radio = s[s.index("[AirplaneSoftwareRadio]"):s.index("[Main]")]
    outs = {}
    for m in re.finditer(r"\n\s*SUBGROUP\[#(\d+)\](.*?)\n\s*ENDGROUP\[#\1\]", radio, re.S):
        feeds = re.findall(r"InputChannel=INT:(\d+).*?SimpleReversed=BOOL:(Yes|No)", m.group(2), re.S)
        if int(m.group(1)) not in outs:
            outs[int(m.group(1))] = [(int(c) - 99, r == "Yes") for c, r in feeds]
    return outs


def channel_of(connection, outs):
    """(channel, reversed, note) a servo's connection comes from."""
    if connection is None or connection <= 0:
        return None, False, "connected to nothing"
    if connection >= 100:
        return None, False, "through component #%d (a controller or mixer)" % connection
    feeds = outs.get(connection)
    if feeds is None:
        return connection, False, ""
    if len(feeds) != 1:
        return None, False, "radio output %d mixes %d inputs" % (connection, len(feeds))
    return feeds[0][0], feeds[0][1], ""


def report(rows, outs, title):
    print(title)
    for sid, name, function, conn, _ in rows:
        ch, rev, note = channel_of(conn, outs)
        where = ("channel %d%s" % (ch, ", reversed in the radio" if rev else "")) if ch else note
        print("  %-28s %-9s %s" % (name, function or "?", where))


def profile_files(name, model, make_from, channels):
    ail, ele, thr, rud = channels["aileron"], channels["elevator"], channels["throttle"], channels["rudder"]
    rules = ["smix 0 1 0 100 0 -1", "smix 1 2 1 100 0 -1",
             # RealFlight's rudder channel is high to the right, INAV's yaw positive to the left
             "smix 2 3 2 -100 0 -1"]
    chanmap = ["M01-%02d" % thr, "S01-%02d" % ail, "S02-%02d" % ele, "S03-%02d" % rud]
    servo_lines = []
    if "gear" in channels:
        # channel 7 at 1000: up (2000 us); from 1500 on: down (1000 us)
        rules.append("smix %d 4 10 -200 0 -1" % len(rules))
        servo_lines.append("servo 4 1000 2000 1000 100")
        chanmap.append("S04-%02d" % channels["gear"])
    if "flaps" in channels:
        # channel 7 at 1000: up, 1500: half, 2000: full
        rules.append("smix %d 5 10 100 0 -1" % len(rules))
        chanmap.append("S05-%02d" % channels["flaps"])
    config = ["# %s for inavsim: INAV's mixer drives every channel of the INAV copy (see profile.json's chanmap)." % model,
              "# Modes as configs/airplane.txt; channel 7 moves gear and flaps (1000 up, 1500 down with half flaps,",
              "# 2000 down with full flaps).",
              "set receiver_type = SIM (SITL)", "feature GPS", "feature PWM_OUTPUT_ENABLE", "set gps_provider = FAKE",
              "set pitot_hardware = VIRTUAL", "set platform_type = AIRPLANE", "mmix reset",
              "mmix 0 1.000 0.000 0.000 0.000", "smix reset"] + rules + servo_lines + [
              "aux 0 0 0 1700 2100", "aux 1 1 1 900 1300", "aux 2 11 1 1300 1700", "aux 3 12 1 1700 2100",
              "aux 4 10 3 1700 2100", "set failsafe_procedure = RTH", "set nav_rth_allow_landing = ALWAYS"]
    if "flaps" in channels:
        config.insert(config.index("set platform_type = AIRPLANE") + 1, "set has_flaps = ON")
    data = {"simulator": "realflight", "model": model, "description": "", "make_from": make_from,
            "configs": ["config.txt"], "options": {"chanmap": ",".join(chanmap)},
            "plan": {"gear_up_ch7": 1000, "gear_down_ch7": 1500}}
    return "\n".join(config) + "\n", json.dumps(data, indent=2) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model", help="the .rfvehicle file to copy")
    ap.add_argument("--name", help="name of the copy (default: the model's name with INAV)")
    ap.add_argument("--profile", metavar="NAME", help="also write profiles/realflight/NAME (not over an existing one)")
    ap.add_argument("--report", action="store_true", help="only list the servos and their channels")
    args = ap.parse_args()
    src = args.model
    s = open(src, "rb").read().decode("latin-1")
    rows = servos(s)
    outs = radio_outputs(s)
    if args.report:
        report(rows, outs, "%s:" % os.path.basename(src))
        return
    base = os.path.splitext(os.path.basename(src))[0]
    name = args.name or re.sub(r"\s*\((Manual|SAFE|AS3X)[^)]*\)\s*$", "", base) + " INAV"
    dst = os.path.join(os.path.dirname(os.path.abspath(src)), name + ".rfvehicle")
    if os.path.exists(dst):
        sys.exit("%s exists already" % dst)

    report(rows, outs, "the model as it is:")
    channels, rudder_id = {}, None
    for sid, sname, function, conn, block in rows:
        if function in FIXED:
            # radio output N is fed by channel N for the first four on every model seen; checked below
            output = FIXED[function]
        elif function in SPARE:
            ch, rev, note = channel_of(conn, outs)
            if ch is None:
                print("  %s: %s, left as it is" % (sname, note))
                continue
            channels[function] = ch
            continue
        else:
            continue
        ch, rev, note = channel_of(output, outs)
        if ch != output or rev:
            sys.exit("radio output %d is not fed by channel %d alone: fix the radio in RealFlight's editor" % (output, output))
        if function in channels and channels[function] != ch:
            sys.exit("two %s servos on different channels: join them in RealFlight first" % function)
        channels[function] = ch
        body = block.group(2)
        new = re.sub(r"ConnectTo_InternalName=INT:-?\d+", "ConnectTo_InternalName=INT:%d" % output, body, count=1)
        s = s.replace(block.group(0), block.group(0).replace(body, new), 1)
        if function == "rudder":
            rudder_id = sid
    missing = [f for f in FIXED if f not in channels]
    if missing:
        sys.exit("no servo recognised for %s: rename them in RealFlight's editor (or connect them by hand)"
                 % ", ".join(missing))
    if rudder_id:
        for value in set(re.findall(r"ServoSteer=INT:(\d+)", s)) - {"0"}:
            s = s.replace("ServoSteer=INT:%s" % value, "ServoSteer=INT:%s" % rudder_id)
    if "[AirplaneSoftwareRadio]" in s and "[Main]" in s:
        radio = s[s.index("[AirplaneSoftwareRadio]"):s.index("[Main]")]
        flat = re.sub(r"^(\s*Expo=FLOAT:)[^\r\n]*", r"\g<1>0.", radio, flags=re.M)
        flat = re.sub(r"^(\s*ExpoLowRates=FLOAT:)[^\r\n]*", r"\g<1>0.", flat, flags=re.M)
        flat = re.sub(r"^(\s*LowRates=FLOAT:)(?!0\.\s)[^\r\n]*", r"\g<1>1.", flat, flags=re.M)
        s = s.replace(radio, flat)
    # the name RealFlight lists: the copy's own, not the original's
    s = re.sub(r"^(UserName=STRING:)[^\r\n]*", lambda m: m.group(1) + name, s, count=1, flags=re.M)
    s = s.replace("CommentTSTRING=STRING:", "CommentTSTRING=STRING:INAV copy (servos straight on receiver channels "
                  "%s; no flight controller, mixers, expo or low rates). " % ", ".join(
                      "%d %s" % (c, f) for f, c in sorted(channels.items(), key=lambda kv: kv[1])), 1)
    open(dst, "wb").write(s.encode("latin-1"))
    report(servos(s), radio_outputs(s), "the INAV copy, %s:" % dst)
    unknown = [n for _, n, f, _, _ in rows if f is None]
    if unknown:
        print("not recognised, left as they were: %s" % ", ".join(unknown))

    if args.profile:
        folder = os.path.join(PROFILES, args.profile)
        if os.path.exists(folder):
            sys.exit("profile %s exists already: not overwritten" % folder)
        os.makedirs(folder)
        config, data = profile_files(args.profile, name, base, channels)
        open(os.path.join(folder, "config.txt"), "w", encoding="utf-8", newline="\n").write(config)
        open(os.path.join(folder, "profile.json"), "w", encoding="utf-8", newline="\n").write(data)
        print("profile written in %s: tune it as docs/REALFLIGHT_MODELS.md explains" % folder)


if __name__ == "__main__":
    main()
