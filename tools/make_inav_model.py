"""Makes an INAV copy of a RealFlight model (.rfvehicle in Documents/RealFlight Evolution/Vehicles/CustomVehicles),
as INAV's RealFlight page asks: the servos straight on the receiver channels, no simulated flight controller or
mixers in between, no expo and no low rates. The original file is not touched.

    python tools/make_inav_model.py "E-flite T-28 Trojan 120cm (4S) (Manual).rfvehicle" [--name "... INAV"]

Servos are found by their names: aileron -> channel 1, elevator -> 2, throttle -> 3, rudder -> 4 (flaps and retracts
keep their channels); a steerable wheel follows the rudder servo. Check the result in RealFlight's aircraft editor.
"""
import argparse
import os
import re
import sys

CHANNELS = (("aileron", 1), ("elevator", 2), ("throttle", 3), ("rudder", 4))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model", help="the .rfvehicle file to copy")
    ap.add_argument("--name", help="name of the copy (default: the model's name with INAV)")
    args = ap.parse_args()
    src = args.model
    name = args.name or re.sub(r"\s*\((Manual|SAFE|AS3X)[^)]*\)\s*$", "", os.path.splitext(os.path.basename(src))[0]) + " INAV"
    dst = os.path.join(os.path.dirname(os.path.abspath(src)), name + ".rfvehicle")
    if os.path.exists(dst):
        sys.exit("%s exists already" % dst)
    s = open(src, "rb").read().decode("latin-1")

    rudder_id = None
    for block in re.finditer(r"SUBGROUP\[#(\d+)\](.*?)ENDGROUP\[#\1\]", s, re.S):
        body = block.group(2)
        servo = re.search(r"UserNameTSTRING=STRING:([^\r\n]*)", body)
        if "Type=STRING:PhysicalServo" not in body or not servo:
            continue
        for word, channel in CHANNELS:
            if word in servo.group(1).lower():
                new = re.sub(r"ConnectTo_InternalName=INT:\d+", "ConnectTo_InternalName=INT:%d" % channel, body, count=1)
                s = s.replace(block.group(0), block.group(0).replace(body, new), 1)
                print("%-20s -> receiver channel %d" % (servo.group(1), channel))
                if word == "rudder":
                    rudder_id = block.group(1)
    if rudder_id:
        steer = re.findall(r"ServoSteer=INT:(\d+)", s)
        for value in set(steer) - {"0"}:
            s = s.replace("ServoSteer=INT:%s" % value, "ServoSteer=INT:%s" % rudder_id)
            print("steering wheel       -> the rudder servo")

    radio = s[s.index("[AirplaneSoftwareRadio]"):s.index("[Main]")]
    flat = re.sub(r"^(\s*Expo=FLOAT:)[^\r\n]*", r"\g<1>0.", radio, flags=re.M)
    flat = re.sub(r"^(\s*ExpoLowRates=FLOAT:)[^\r\n]*", r"\g<1>0.", flat, flags=re.M)
    flat = re.sub(r"^(\s*LowRates=FLOAT:)(?!0\.\s)[^\r\n]*", r"\g<1>1.", flat, flags=re.M)
    s = s.replace(radio, flat)
    print("radio                -> no expo, no low rates")
    # the name RealFlight lists: the copy's own, not the original's
    s = re.sub(r"^(UserName=STRING:)[^\r\n]*", lambda m: m.group(1) + name, s, count=1, flags=re.M)
    s = s.replace("CommentTSTRING=STRING:", "CommentTSTRING=STRING:INAV HITL/SITL copy (servos straight on the receiver "
                  "channels, no flight controller, mixers, expo or low rates). ", 1)
    open(dst, "wb").write(s.encode("latin-1"))
    print("written %s" % dst)


if __name__ == "__main__":
    main()
