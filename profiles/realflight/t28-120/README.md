# T-28 Trojan 1.2 m (4S) on RealFlight

RealFlight Evolution's stock **E-flite T-28 Trojan 120cm (4S)**, copied for INAV with `tools/make_inav_model.py`:
servos straight on channels 1 aileron, 2 elevator, 3 throttle, 4 rudder (the nose wheel follows it), 6 flaps,
7 retracts; no Spektrum controller, no expo, no low rates. The profile makes the copy when it is missing and loads it.

INAV's own mixer drives all six channels (`--chanmap M01-03,S01-01,S02-02,S03-04,S04-07,S05-06`). Channel 7 of the
radio moves gear and flaps together: 1000 gear up and flaps up, 1500 gear down with half flaps, 2000 full flaps. The
scripted flights take off and come back with the gear down and half flaps, and climb and cruise clean.

```
python -m inavsim realflight --profile t28-120 --sitl <inav_SITL> --sitl-wsl <distro> --plan takeoff_rth
```

## How it was tuned

INAV 10.0 SITL (maintenance-10.x c032abc836), Linux build in WSL, main loop 0.5 ms; RealFlight Evolution.

| Step | Result |
|---|---|
| Take-off | full throttle (1850 us), rotation at 2.5 s with the pitch stick at 1300 in ANGLE: airborne at about 23 m/s. Lower pitch rates (10) left the elevator too weak in ANGLE and the model ran off the runway |
| AUTO TUNE | to be filled |
| Cruise | `nav_fw_cruise_thr = 1450`: RTH and the landing circuit at 16-22 m/s |
| Landing | INAV 10's own landing at safehome 1 (RTH), placed by `--site` from where the model starts. At RealFlight Ranch the circuit has to fly at 20 m to clear the trees around the field (at 8 m it hit them on the base turn), with a 200 m final (`nav_fw_land_approach_length = 20000`, 6 degrees). It touches down about 20 m past the landing point at 15-16 m/s and rolls about 70 m; an obstacle stands 91 m past the start, so the landing point is 30 m before it (`--site -30,0,20`) |

## Validation flights

Every flight: RealFlight started and put back by the tool, take-off, RTH, INAV's landing at the site, landing
detected and INAV disarmed on its own.

| Plan | Options | Touchdown (landing point 30 m before the start) | Result |
|---|---|---|---|
| `takeoff_rth` | `--sensor-noise --seed 1` | 10 m past the point, 2 m off the centre line, 15.8 m/s, sink 1.3 m/s | intact, disarmed |
| `takeoff_rth` | `--sensor-noise --seed 2` | 1 m past the point, on the centre line, 16.0 m/s, sink 1.2 m/s | intact, disarmed |
| `takeoff_rth` | `--sensor-noise --seed 3` | 8 m past the point, 1 m off, 15.8 m/s, sink 1.3 m/s | intact, disarmed |
| `takeoff_failsafe` | `--sensor-noise` | the radio lost 25 s after arming: INAV's failsafe RTH and landing, 10 m past the point, 15.9 m/s, sink 1.3 m/s | intact, disarmed |
| `takeoff_rth` | `--sensor-noise --fault gps_lost@20+15 --mag-current --baro-error 0.027` | GPS lost for 15 s in the climb; the barometer reading low makes it float: 42 m past the point, 14.2 m/s, sink 2.0 m/s | intact, disarmed |

The flights above drove channels 1-4 only, with the gear down and the flaps up. With INAV's mixer on all six channels
the gear retracts in the climb and the flaps come down to half for the landing, which lands about 1 m/s slower (the log's
`sim_channels`: flaps 0.5 and gear 0 on the ground and in the RTH, flaps 0 and gear 1 in the climb):

| Plan | Options | Touchdown (landing point 30 m before the start) | Result |
|---|---|---|---|
| `takeoff_rth` | `--sensor-noise --seed 1` | 10 m past the point, 2 m off the centre line, 14.5 m/s, sink from 2 m 1.05 m/s | intact, disarmed |
| `takeoff_rth` | `--sensor-noise --seed 2` | 8 m past the point, 3 m off, 14.8 m/s, sink 1.08 m/s | intact, disarmed |
| `takeoff_rth` | `--sensor-noise --seed 3` | 7 m past the point, 3 m off, 14.8 m/s, sink 1.09 m/s | intact, disarmed |

Flown again with INAV estimating its own attitude from the simulated sensors (`HITL_USE_IMU`, the default since), all
six channels: INAV's attitude within 0.5 deg of RealFlight's at arming, its roll within 3.7 deg for the whole flight.

| Plan | Options | Touchdown (landing point 30 m before the start) | Result |
|---|---|---|---|
| `takeoff_rth` | `--sensor-noise --seed 7` | 8 m past the point, 3 m off the centre line, 14.4 m/s, sink from 2 m 0.99 m/s | intact, disarmed |
| `takeoff_rth` | `--sensor-noise --seed 8` | 7 m past the point, 1 m off, 14.6 m/s, sink 1.04 m/s | intact, disarmed |
| `takeoff_rth` | `--sensor-noise --seed 9` | 10 m past the point, on the centre line, 14.3 m/s, sink 1.02 m/s | intact, disarmed |
