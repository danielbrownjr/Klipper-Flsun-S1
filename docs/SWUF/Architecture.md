# SWUF architecture

SWUF follows the Klipper host and microcontroller architecture inherited through the [FLSUN Klipper fork](https://github.com/Guilouz/Klipper-Flsun-S1). See the [upstream code overview](../Code_Overview.md) for the host, protocol and MCU execution model.

| Layer | Responsibility and scope |
| --- | --- |
| Klipper host | Parses configuration, dispatches commands, schedules work and evaluates sensor and heater state. SWUF changes focus on this layer and the paired FLSUN configuration. |
| Microcontrollers | Execute scheduled work and interact with attached sensors and outputs. The cold-start milestone used the existing MCU firmware. |
| Moonraker and KlipperScreen | Provide the API and local interface around Klipper. The observed cold startup used the existing installations of both. |
| Printer safeguards | Independent physical protection and an effective abort path are prerequisites for supervised operation. Host logic and status telemetry provide software evidence. |

## Temperature and shutdown paths

The [temperature-wait implementation](../../klippy/extras/temperature_wait.py) tracks deadlines and temperature sample provenance. The host checks target admission and delegates cleanup to the workflow that owns the target. FLSUN [thermal shutdown sequencing](../../klippy/extras/flsun_thermal_shutdown.py) separates clearing heater targets from later cancel and recovery work. Target clearing and telemetry are host-level operations. Physical cutoff and MCU timing have their own qualification requirements.

## Matched configuration and recovery

The FLSUN [root template](../../config/FLSUN%20S1/printer.cfg) and [macro template](../../config/FLSUN%20S1/Configurations/macros.cfg) call commands supplied by the corresponding host revision. The root and macros must agree with the host for shutdown and blower cooldown. Active machine configuration also includes local overrides, calibration, saved state and its include graph.

Keep a known-good source revision and the corresponding active configuration together in any separately approved recovery plan. See the [SW-016 compatibility guidance](../../README.md#flsun-s1-primary-blower-cooldown) and the [validation record](Validation.md).
