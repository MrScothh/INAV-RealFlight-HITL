# RealFlight models for INAV, and their profiles

A RealFlight model flies well with INAV only after two things: a copy of the model that INAV can drive directly, and
an INAV configuration tuned on that copy. The pair, with the numbers the scripted flights need, is a **profile** in
`profiles/realflight/<name>/`. A model taken as it is flies badly or not at all: this page is how to make both.

## 1. The INAV copy of the model

Most RealFlight models put a simulated Spektrum flight controller (AS3X, SAFE), mixers, expo and dual rates between
the receiver and the servos. INAV is the flight controller here, so those layers fight it: the model wobbles, drifts
on the runway, or ignores INAV's corrections.

**Get the model into `CustomVehicles`.** Your own and imported models are already in
`Documents\RealFlight Evolution\Vehicles\CustomVehicles`. For a stock model, open it in RealFlight's aircraft editor
(Aircraft > Edit Aircraft) and save it: RealFlight writes it there.

**Make the copy:**

```
python tools/make_inav_model.py "%USERPROFILE%\Documents\RealFlight Evolution\Vehicles\CustomVehicles\<model>.rfvehicle"
```

The script leaves the original as it is and writes `<model> INAV.rfvehicle` next to it, in which:

- the servos named aileron, elevator, throttle and rudder go straight to receiver channels 1, 2, 3 and 4 (flaps and
  retracts keep theirs, usually 6 and 7), bypassing the simulated flight controller and its mixers;
- a steerable nose or tail wheel follows the rudder servo;
- the radio's expo is 0 and the low rates are off;
- the name and the comment say it is the INAV copy.

**Check it in RealFlight.** Select the copy, open Aircraft > Edit Aircraft > Electronics and see that each servo is
connected to the receiver channel above. A model with servos named differently (for example "Left Aileron Servo" is
fine, "Servo 3" is not) needs the connection set by hand there: select the servo, set *Connect To* to the channel.

**Multirotors** have no servos to move: their motors hang off a simulated multicopter controller. Use a model built
for an autopilot, with each motor's speed controller on its own channel (ArduPilot's
[RealFlight models](https://github.com/ArduPilot/SITL_Models/tree/master/RealFlight/Released_Models) are; import the
`.RFX` with Simulation > Import > RealFlight Archive), and map INAV's motors with `--chanmap`.

## 2. The profile

```
profiles/realflight/<name>/
    profile.json     the model's name in RealFlight, the configuration files, simulator options, plan numbers
    config.txt       INAV CLI commands: platform, mixer, modes, then what the tuning below found
    README.md        how the profile was tuned and the flights that validate it
```

`profile.json`:

```json
{
  "simulator": "realflight",
  "model": "E-flite T-28 Trojan 120cm (4S) INAV",
  "description": "1.2 m T-28 with retracts and flaps, 4S",
  "configs": ["config.txt"],
  "options": {"chanmap": null, "reverse": ""},
  "plan": {"takeoff_throttle": 1850, "rotate_at": 2.5, "rotate_pitch": 1300}
}
```

`options` are the defaults of any command line option for this model (`chanmap`, `reverse`, `gear_servo`,
`flaps_servo`, ...); `plan` the plan numbers (`python -m inavsim plans` lists them). Start `config.txt` from
`configs/airplane.txt` or `configs/multirotor.txt`. Then fly, every time with `--profile <name>` and RealFlight showing
the INAV copy:

**a. Take-off.** `--plan takeoff_cruise --log f.csv`, then `python tools/flight_report.py f.csv`. The rotation must lift
the model well before the end of the runway: move `rotate_at`, `rotate_pitch` and `takeoff_throttle` until it does.
Keep INAV's default rates until AUTO TUNE has run: lower rates make a weak elevator in ANGLE mode, and the model
does not rotate.

**b. AUTO TUNE.** `--config configs/autotune_airplane.txt --plan autotune --save-diff tune.txt`: the plan climbs, then
gives sharp full-stick inputs one axis at a time in ANGLE with AUTO TUNE on, comes home and lands. Copy what
`tune.txt` holds for `fw_ff_*` into `config.txt` (the rates stay as they are: the config sets
`fw_autotune_rate_adjustment = FIXED`). AUTO TUNE never touches P and I: if `flight_report.py` shows oscillation on an
axis (the `osc` columns), lower that axis' P.

**c. Cruise.** In the `takeoff_cruise` flight, the throttle that holds height at the speed you want is
`nav_fw_cruise_thr`; set `nav_fw_min_thr`, `nav_fw_max_thr` and `tpa_breakpoint` around it.

**d. Landing.** `--plan takeoff_rth --site 60` puts safehome 1 and its approach 60 m down the runway. Fly it again and
again: the report gives the touchdown's speed, sink rate and place. Size `nav_fw_loiter_radius` and
`nav_fw_land_approach_length` to the model, and adjust the `nav_fw_land_*` settings until every landing is intact.

**e. Validation.** A profile goes in only once `takeoff_rth` lands it intact several times in a row, with the
sensor models on (`--sensor-noise`). Write those flights in its README.
