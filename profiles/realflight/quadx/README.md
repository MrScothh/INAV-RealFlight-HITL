# Quad X (450 class, 3S) on RealFlight

ArduPilot's RealFlight model for FlightAxis, [QuadCopterX](https://github.com/ArduPilot/SITL_Models/tree/master/RealFlight/Released_Models/Multicopters/QuadCopterX):
each motor's speed controller straight on its own channel, no simulated flight controller. The tool downloads it into
`CustomVehicles` as "Quadcopter X INAV" the first time the profile is used (the model stays ArduPilot's; it is not
copied into this repository).

Motor N is on channel N in ArduPilot's order (1 front right, 2 rear left, 3 front left, 4 rear right); the profile's
`--chanmap M01-04,M02-01,M03-02,M04-03` puts INAV's quad X motors (1 rear right, 2 front right, 3 rear left, 4 front
left) there, with the same spin directions. INAV's mixer and PIDs are its defaults; hover throttle 1360 us (36 %, as
ArduPilot's tune of this model).

```
python -m inavsim realflight --profile quadx --sitl <inav_SITL> --sitl-wsl <distro> --plan hover_rth
```

## Validation flights

INAV 10.0 SITL (maintenance-10.x c032abc836), Linux build in WSL; RealFlight Evolution started and put back by the
tool. The plan climbs in NAV POSHOLD, flies away from home for 6 s, hovers, then RTH: INAV climbs to its RTH altitude
(20 m), comes back, lands and disarms.

| Plan | Options | Result |
|---|---|---|
| `hover_rth` | `--sensor-noise --seed 1` | 21 m from home, back and landed 0.0 m from it, disarmed |
| `hover_rth` | `--sensor-noise --seed 2` | 21 m from home, back and landed 0.1 m from it, disarmed |
| `hover_rth` | `--sensor-noise --seed 3` | 20 m from home, back and landed 0.1 m from it, disarmed |
