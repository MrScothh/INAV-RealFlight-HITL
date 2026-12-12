# Quad X (450 class, 3S) on RealFlight

ArduPilot's RealFlight model for FlightAxis, [QuadCopterX](https://github.com/ArduPilot/SITL_Models/tree/master/RealFlight/Released_Models/Multicopters/QuadCopterX):
each motor's speed controller straight on its own channel, no simulated flight controller. The tool downloads it into
`CustomVehicles` as "Quadcopter X INAV" the first time the profile is used (the model stays ArduPilot's; it is not
copied into this repository).

Motor N is on channel N in ArduPilot's order (1 front right, 2 rear left, 3 front left, 4 rear right); the profile's
`--chanmap M01-04,M02-01,M03-02,M04-03` puts INAV's quad X motors (1 rear right, 2 front right, 3 rear left, 4 front
left) there, with the same spin directions. INAV's mixer is its default; hover throttle 1360 us (36 %, as ArduPilot's
tune of this model). As it installs the model the tool makes two changes to the copy: its software radio straight
(ArduPilot's has expo 0.2 on motors 1 and 2 only, so the motors answered unevenly) and one reaction torque for every
propeller (motor 1 had none, a yaw imbalance no real quad has).

Rate PIDs: roll and pitch P 28, D 40 (INAV's defaults are P 40, D 23). The model's motors (400 W, 8 in propellers)
answer about 45 ms after the command; with that lag INAV's defaults, made for quicker 5 in quads, oscillate at
3.5-4 Hz (roll rate swinging 60-190 deg/s). More D, which leads the phase, and less P keep it damped.

```
python -m inavsim realflight --profile quadx --sitl <inav_SITL> --sitl-wsl <distro> --plan hover_rth
```

## Validation flights

INAV 10.0 SITL (maintenance-10.x c032abc836), Linux build in WSL; RealFlight Evolution started and put back by the
tool. The plan climbs in NAV POSHOLD, flies away from home for 6 s, hovers, then RTH: INAV climbs to its RTH altitude
(20 m), comes back, lands and disarms.

| Plan | Options | Result |
|---|---|---|
| `hover_rth` | `--sensor-noise --seed 1` | 15 m from home, back and landed 0.2 m from it, disarmed |
| `hover_rth` | `--sensor-noise --seed 2` | 16 m from home, back and landed 0.2 m from it, disarmed |
| `hover_rth` | `--sensor-noise --seed 3` | 16 m from home, back and landed 0.2 m from it, disarmed |

In all three the roll rate stays at 2-4 deg/s rms in every phase, the roll within 1-2 deg; INAV's own attitude
(`HITL_USE_IMU`) is at most 1.3 deg off RealFlight's at arming and 1.7 deg in flight. With RealFlight suspended for
1.5 s twice in flight (in hover and as the RTH starts), INAV's attitude stays within 4.4 deg and the flight ends the
same.
