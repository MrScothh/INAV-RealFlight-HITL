# INAV-RealFlight-HITL

Fly INAV on a flight simulator, as **SITL** (INAV's SITL, started and configured by the tool) or **HITL** (a real
flight controller on USB), with scripted flights, sensor error models and fault injection.

For **RealFlight** Evolution, through RealFlight Link (9.5S has the same Link and should work too; not tried).
The same scripted flights, sensor models and faults for X-Plane are in [INAV-X-Plane-HITL-T28](https://github.com/MrScothh/INAV-X-Plane-HITL-T28).

```
python -m inavsim realflight --profile t28-120 --sitl inav_SITL --sitl-wsl Ubuntu \
       --plan takeoff_rth --sensor-noise --fault gps_lost@60+20 --log flight.csv
```

That one line starts INAV's SITL, loads the T-28 profile's configuration, starts RealFlight with the INAV copy of its
T-28 at RealFlight Ranch, takes off, loses the GPS for 20 s, comes home, lands on the safehome the profile places by
the runway, puts RealFlight's settings back and logs every frame.

## What it does

- **SITL or HITL, same tool.** `--sitl EXE` starts INAV's SITL (its own TCP port and eeprom, no `--sim`), `--tcp`
  joins a SITL you started, `--port COM3` flies a flight controller. In every case INAV gets the simulated sensors over
  `MSP_SIMULATOR`, the protocol of the INAV X-Plane HITL plugin, and answers with its outputs.
- **Fast link to RealFlight.** RealFlight answers each request after its next frame, and a connection then waits on
  Windows' 15.6 ms timer: one connection gets about 100 states a second. A pool of kept-alive connections gets every
  physics step, about 300 a second at 300 FPS.
- **Aircraft profiles.** A simulator model flies well with INAV only with a configuration tuned on it:
  `profiles/<simulator>/<name>/` holds that configuration, the simulator options and the numbers the scripted flights
  need, and `--profile <name>` applies them all. [docs/REALFLIGHT_MODELS.md](docs/REALFLIGHT_MODELS.md) shows how to
  make the INAV copy of a RealFlight model and tune a profile on it (AUTO TUNE included).
- **Configuration from a file.** `--config FILE` sends CLI commands and saves before the flight
  (`configs/airplane.txt`, `configs/multirotor.txt`); `--save-diff FILE` keeps INAV's diff after it.
- **Scripted flights** (`--plan`): take-offs, RTH, failsafe, hover, for aeroplanes and multirotors, flown through the
  SIM receiver; once INAV's attitude agrees with the simulator's, the tool cycles the arm switch until INAV arms and
  prints what blocks it meanwhile.
- **Sensor error models** measured on a real aeroplane: noise, compass disturbed by the motor current, barometer
  errors with airspeed and near the ground, GPS latency.
- **Faults** at a time after arming or at a navigation state: GPS lost, frozen, jumping, drifting; pitot failed or
  stuck; compass dead; barometer stuck; rangefinder blind; radio failsafe.
- **Landing site** (`--site`): safehome 1 and its fixed-wing approach placed ahead of the model, in INAV's RAM only
  (nothing written to the board's flash), the board's own put back after the flight.
- **INAV's OSD over the simulator** (`--osd`, on in the profiles): the screen INAV sends back in its `MSP_SIMULATOR`
  replies, drawn over RealFlight's window with INAV's analogue font, on the PAL grid, as the X-Plane plugin draws it.
- **CSV log** of every frame: what INAV was sent, its outputs, its attitude and its debug values.

## Requirements

- Python 3.11 or newer (on Windows older ones sleep in 15.6 ms steps, a 60 Hz loop); `pip install pyserial` for HITL,
  `pip install PySide6` for the OSD.
- RealFlight Evolution on Windows (9.5S untested); the tool turns RealFlight Link on for its runs (by hand: Settings >
  Physics > Quality > RealFlight Link enabled). `pip install vgamepad` if no game controller is connected.
- For SITL: an INAV SITL build. The INAV Configurator ships them in `resources/sitl/<windows|linux|macos>/`, or build
  one with `cmake -DSITL=ON`.
- For HITL: a flight controller with INAV; **remove the propellers**, since the motors follow INAV's outputs.

## INAV versions

The tool reads INAV's version when it connects and talks to it in the frame format it reads.

| INAV | Frame | What the simulator gives INAV |
|---|---|---|
| 9.1 and later | format 3 | everything: the sticks, the rangefinder, the current sensor and the failsafe flag travel in the frame |
| with [#12326](https://github.com/iNavFlight/inav/pull/12326) | format 3 | the same, and INAV's motor and servo outputs come back in its reply |
| 8.0 and 9.0 | format 2 | the sticks over MSP_SET_RAW_RC (the tool sets `receiver_type = MSP` for scripted flights and `--rc sim`), the radio lost by holding them back; no rangefinder or current sensor (a rangefinder INAV has then reports a hardware failure and refuses to arm) |

INAV 8's SITL takes no other TCP port than 5760.

In HITL the board's serial link sets the pace: INAV answers one MSP command per run of its serial task, 100 a second,
unless it has the HITL serial changes ([#12323](https://github.com/iNavFlight/inav/pull/12323),
[#12324](https://github.com/iNavFlight/inav/pull/12324), [#12325](https://github.com/iNavFlight/inav/pull/12325)).
Measured on a TBS Lucid H7 Wing with the quad profile: 30 frames a second on INAV 9.0.1, 50 on 10.0, 100 with the
outputs in the reply (#12326), 230 with the HITL changes. A multirotor needs the last: at 100 its attitude loop
oscillates and it tips over at take-off, and the tool says so before arming. Aeroplanes fly at the slower rates (the
T-28 profile at 33 frames a second on 10.0). A SITL has no such limit.

## INAV's SITL on Windows: use WSL

The Windows build of INAV's SITL sleeps in steps of Windows' 15.6 ms timer. Measured with the Configurator's build:
main loop 15 100 us (66 Hz), and INAV reports `SYSTEM_OVERLOADED`, which blocks arming for a while and flies badly.
The Linux build of the same version, run inside WSL, measured 501 us.

`--sitl-wsl DISTRO` runs the Linux build in that WSL distribution and reaches it on the WSL address (forwarding of
`localhost` from Windows to WSL is not always on):

```
python -m inavsim realflight --sitl <Configurator>/resources/sitl/linux/inav_SITL --sitl-wsl Ubuntu ...
```

`wsl.exe -l -v` lists the distributions. Without `--sitl-wsl` the tool warns when the SITL's loop is slow.

## RealFlight

**Started and put back for you.** When RealFlight is closed, the tool starts it itself (from its Steam library or
Program Files) with what INAV needs, and puts the user's own settings back when the flight ends:

- RealFlight Link on, no pause when RealFlight loses the focus, none of the dialogs that hold the simulation at start-up
  or at exit, the profile's model and airport;
- lighter graphics for the run (`--rf-graphics fast`: shadows, anti-aliasing, bloom and water effects off): RealFlight
  runs one physics step per frame, so more frames are more states for INAV (about 240 a second here, against 110-160);
- a virtual game controller when none is connected (`pip install vgamepad`, with the ViGEmBus driver), since
  RealFlight wants one;
- its Flight Modes panel (the stabiliser modes of RealFlight's own models) hidden, since it sits under INAV's OSD.

**Chase camera.** After the reset the tool switches RealFlight to its chase camera (`--rf-camera chase`, the default),
through RealFlight's own View menu, so RealFlight need not have the keyboard focus. Photo fields have no chase camera
(RealFlight greys every camera type there, the view is the photo's): on those the camera stays at the pilot's
position. A RealFlight you started yourself gets its camera type back at the end; `--rf-camera keep` leaves it alone.

RealFlight writes its whole settings file when it exits, so the tool changes it only while RealFlight is closed: the
values it changes are saved to `inavsim-restore.json` next to `RealFlight64.ini`, and put back line by line once
RealFlight has exited (its flight statistics, in the same file, are kept). If RealFlight hits an internal error during
a run, the tool declines the error report it offers, ends the flight and puts everything back the same way. A run
stopped halfway leaves the json; the next run, or `python -m inavsim realflight-restore`, puts the values back. A
RealFlight you started yourself is used as it is and left alone, and `--rf-manage off` never touches it.

**The model.** INAV must drive the control surfaces directly, as INAV's own RealFlight support asks. Many RealFlight
models put a simulated flight controller (AS3X/SAFE), mixers, expo and low rates between the receiver and the servos,
and those fight INAV. A profile installs its model in `CustomVehicles` when missing: it makes the INAV copy of the
stock model with `tools/make_inav_model.py`, or downloads an autopilot-ready model. By hand:

```
python tools/make_inav_model.py "%USERPROFILE%\Documents\RealFlight Evolution\Vehicles\CustomVehicles\<model>.rfvehicle"
```

[docs/REALFLIGHT_MODELS.md](docs/REALFLIGHT_MODELS.md) explains the copy and how to tune a profile on it.

**Outputs.** Without `--chanmap`, INAV's stabilised roll, pitch, throttle and yaw go to channels 1-4 (what the X-Plane
plugin does). With `--chanmap` INAV's own mixer outputs go to the channels, written as INAV's SITL writes them: `M01-03`
is motor 1 on channel 3, `S01-01` servo 1 (numbered as in `smix`) on channel 1. Multirotors need `--chanmap`.

**Flaps and gear** without `--chanmap`: `--flaps-servo N` and `--gear-servo N` read those servos from INAV.

**On the ground** RealFlight reports a noisy 0.9 g at rest, and its wheels' jitter as rates (1 deg/s on average);
the tool sends INAV a model at rest as standing still, gravity alone turned with its attitude and no rotation, as real
sensors would read it. Otherwise INAV's landing detector does not see the landing, and its attitude drifts. While the
model touches the ground and moves, RealFlight's accelerations miss the touchdown's impact and read 0.73-0.9 g on a
take-off roll: the tool sends the specific force of the model's own motion instead (its velocity over 40 ms), which in
the air matches RealFlight's accelerations to 2-9 mg.

**Stalls** RealFlight's physics can stop for a moment (0.4-1.4 s measured, with the PC in use). In HITL INAV keeps the
last rates it was sent and integrates them meanwhile: 58 deg of roll in 1.4 s on a rollout. While the physics stands
still, the tool sends INAV the last state standing still.

## Running

```
python -m inavsim realflight --sitl EXE [--sitl-wsl DISTRO] --config configs/airplane.txt --plan takeoff_rth
python -m inavsim realflight --tcp 127.0.0.1:5760            # a SITL you started without --sim
python -m inavsim realflight --port COM3                     # HITL, the radio bound to the board
python -m inavsim realflight --port COM3 --rc sim            # HITL, RealFlight's controller as the receiver
python -m inavsim plans                                      # the scripted flights
python -m inavsim faults                                     # the faults
python -m inavsim realflight --help                          # every option
```

HITL starts with the first frame and ends when the tool stops (Ctrl-C). With `--plan` or `--rc sim` the board needs
`receiver_type = SIM (SITL)`.

**HITL on a flight controller.** In HITL INAV takes every sensor from the simulator, but it does not recalibrate: it
skips the gyro, baro, accelerometer and compass updates, so a boot calibration still running when HITL starts never
ends (`SENSORS_CALIBRATING` for good). The tool lets the board finish them first, at most until it has been up for 15 s
(what is left then, like the gravity of a board that is not level, finishes on the simulator's data). What the board
needs:

- **its GPS feature alive at boot.** INAV drops the GPS feature when its provider has no serial port with the GPS
  function, or is one the build lacks (`FAKE` exists only in the SITL), and then ignores the simulated GPS too: no fix,
  `NAVIGATION_UNSAFE`, no arming. A port with the GPS function (no GPS needs to be connected) or `gps_provider = MSP`
  will do. The tool says so when it sees the feature off;
- the profile's configuration, which `--profile` applies and saves on the board as on a SITL (save the board's own
  with `diff all` first). `FAKE` GPS goes only to SITLs (`configs/sitl.txt`).

With a plan, a board that does not arm in 60 s ends the run with what blocks it.

## OSD

`--osd` (on in the profiles, `--no-osd` turns it off) draws INAV's OSD over RealFlight's window: a click-through window
that follows RealFlight's, with the PAL grid centred and as tall as the window, in INAV's analogue `bold` font (an INAV
Configurator's, or downloaded once into `~/.cache/inavsim`; `--osd-font FILE.mcm` for another). It needs PySide6.

- **SITL**: a SITL has no OSD of its own, so `--osd` adds `configs/osd_sitl.txt` to its configuration: `feature OSD`,
  an MSP DisplayPort on UART3 on the PAL grid, and a layout with home direction and distance, vario, attitude and
  ground speed. Edit that file for another layout.
- **HITL**: the board's own OSD, as configured on it, comes back in the same replies.

The battery INAV sees is the simulator's (RealFlight's voltage, and its current with `--current-sensor`). After the
flight the tool closes INAV's stats page with a pitch-up stick before leaving HITL: drawn once the simulated battery is
gone, that page divides by zero cells, which stops a SITL on a PC (a flight controller just reads 0 there).

## Scripted flights

| Plan | Flight |
|---|---|
| `takeoff_rth` | aeroplane: runway take-off, climb, RTH with INAV's landing |
| `takeoff_failsafe` | aeroplane: runway take-off, climb, then the radio lost |
| `takeoff_circuit` | aeroplane: take-off, a turn out, cruise, then RTH |
| `takeoff_cruise` | aeroplane: take-off and straight cruise |
| `autotune` | aeroplane: take-off, AUTO TUNE manoeuvres in ANGLE on each axis (FF), then RTH (`configs/autotune_airplane.txt`) |
| `hover_rth` | multirotor: climb and hover in POSHOLD, then RTH with landing |
| `hover_failsafe` | multirotor: climb and hover in POSHOLD, then the radio lost |
| `hover_land` | multirotor: climb and hover in POSHOLD, then land there with the throttle stick at the bottom |
| `hover` | multirotor: climb and hover in POSHOLD |

Channels: 1-4 AETR, 5 ARM, 6 flight mode (low ANGLE, middle NAV POSHOLD, high MANUAL), 7 gear (and flaps), 8 NAV RTH
high and AUTO TUNE in the middle; the files in `configs/` set the modes that way. A flight ends when its plan does,
when INAV disarms after landing, at `--duration`, with Ctrl-C, or when INAV is still armed 30 s after the model
stopped on the ground (exit code 1). Plans are lists in `inavsim/plans.py`.

## Sensor models

| Option | Effect |
|---|---|
| `--sensor-noise` | gyro, accelerometer, barometer and compass noise measured on a 1.2 m aeroplane, growing with the throttle |
| `--mag-current` | the compass moved by the motor current, as measured on that aeroplane |
| `--mag-rotate DEG` | the compass turned about its z axis (a crooked mount) |
| `--baro-error K` | the barometer K m low per (m/s)^2 of airspeed (a static port in the airflow; that aeroplane: 0.027) |
| `--baro-ground E,H` | the barometer E m low on the ground, 0 at H m |
| `--baro-noise SIGMA[,TAU]` | correlated barometer noise |
| `--gps-delay S` | the GPS S seconds late |
| `--no-pitot` | no airspeed sensor (INAV's virtual pitot can still run) |
| `--rangefinder` | the height over the ground as a rangefinder, up to 10 m (on by itself when INAV has a rangefinder: without readings it reports a hardware failure and refuses to arm) |
| `--range-offset CM` | the rangefinder reads CM more (one mounted high: what it reads on the ground) |
| `--range-min CM` | under CM the rangefinder sees nothing (a sensor too close to the ground) |
| `--range-noise CM` | rangefinder noise, standard deviation |
| `--current-sensor` | the simulator's battery current |
| `--no-use-imu` | INAV takes the simulator's attitude as it is, instead of estimating it from the simulated gyro and accelerometer as on a real board (the default) |

INAV estimates its own attitude by default (`HITL_USE_IMU`), so it runs the code it flies with. Taken from the
simulator, the attitude changes once per frame (every 3-4 ms) while INAV's loop runs every 0.5 ms: a staircase no real
board produces.

INAV settles its attitude ten times faster in its first 20 s, which on a real aircraft are spent on the ground after
power-up; the tool starts the simulator before INAV, so the simulated sensors arrive in that time. A plan arms only
once INAV's attitude agrees with the simulator's (3 deg in roll and pitch, 5 in heading when INAV has a compass): a
multirotor armed on a heading still off flies a growing spiral in position hold.

## Faults

`--fault NAME@WHEN[+S]`, repeatable or comma separated. `WHEN` is seconds after arming, or `state:N` for the moment
INAV's debug value 0 equals N (with `debug_mode = AUTOLAND`, a landing state). `+S` ends it after S seconds.

| Fault | Effect |
|---|---|
| `gps_lost` | no more fixes (GPS timeout) |
| `gps_frozen` | the same fix sent again and again |
| `gps_jump` | the position jumps 100 m north |
| `gps_drift` | the position drifts north at 1 m/s, the velocity stays true |
| `gps_altitude` | the GPS altitude 50 m high |
| `pitot_failure` | the airspeed sensor reports a failure |
| `pitot_stuck` | the airspeed stuck at 64 km/h |
| `mag_zero` | the compass reads zero |
| `baro_stuck` | the barometer stuck at its last reading |
| `rangefinder_failure` | the rangefinder sees nothing |
| `failsafe` | the radio link lost |

## Log

`--log flight.csv`, one row per frame: time, physics time, plan phase, armed, position, altitude, height over the
ground, airspeed, ground speed, the attitude, accelerations and rates sent, pressure, the barometer error added, new
GPS, rangefinder, the faults on, INAV's four outputs, the throttle stick, INAV's attitude and its eight debug values
(one is refreshed per frame).

## How it works

```
simulator state ──> Truth (INAV's axes and units) ──> sensor frame ──> error models, faults ──> MSP_SIMULATOR ──> INAV
simulator model <── channels (axes or --chanmap) <── INAV's outputs, motors and servos <──────────────────────────┘
```

Motor and servo outputs (`--chanmap`, gear, flaps) come in INAV's reply when the firmware has them there
([#12326](https://github.com/iNavFlight/inav/pull/12326), asked for with the `OUTPUTS` flag of format 3); otherwise the
tool asks for them with MSP_MOTOR, every frame, and MSP_SERVO, every frame for servos on `--chanmap` and ten times a
second for gear and flaps.

`inavsim/backends/` holds one module per simulator; everything else is shared: `msp.py` (the link), `simframe.py` (the
frame INAV reads, in both formats), `sensors.py` (truth to sensors, error models, faults), `plans.py`, `faults.py`,
`sitl.py`, `cli.py`, `site.py` and `runner.py` (the flight loop). `python -m unittest discover tests` runs the tests.

## Limits

- RealFlight Link can put the model back on its start position (`--reset`) but not move it: flights start where the
  model stands.
- The wind is set in RealFlight's Environment menu; RealFlight Link cannot change it.
- RealFlight's terrain sits where INAV's SITL places it (the Sierra Nevada in Spain): the compass field and the
  coordinates are those of that place.

## License

MIT, see `LICENSE`.
