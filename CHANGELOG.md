# SWUF changelog

This log summarizes SWUF development changes using the [accepted source baseline](https://github.com/danielbrownjr/swuf/commit/211be039600c0cb7209012456d953ffc177f65b8). Upstream provenance is in the retained Git history and the [Klipper documentation](docs/Overview.md).

## Temperature waits and heater control

- Bounded temperature waits across supported heater and sensor paths. Changes cover target admission, temperature sample provenance, and cleanup for macros that own heater targets. See the [temperature wait implementation](klippy/extras/temperature_wait.py) and [SW-015 integration](https://github.com/danielbrownjr/swuf/pull/14).
- Hardened bed and heater commands against invalid targets and retained checks for the two-zone bed. Routed FLSUN cancel and power-loss handling through heater-off sequencing before its continuation. See [heater shutdown](klippy/extras/flsun_thermal_shutdown.py) and [bed shutdown tests](test/unit/test_flsun_bed_shutdown.py).

## Fan behavior and logging

- Moved primary blower cooldown scheduling into the Klipper host. Matched macros fence stale cooldown at print start and preserve the fan demand restored during power-loss recovery. See the [compatibility and rollback guidance](README.md#flsun-s1-primary-blower-cooldown).
- Added bounded Klipper log rotation and retention for managed logs. See the [logging implementation](klippy/queuelogger.py) and [logging tests](test/unit/test_queuelogger.py).

## Validation milestone

One S1 Pro completed a supervised cold startup on the accepted baseline and its paired configuration. Details and limits are in [Validation](docs/SWUF/Validation.md). Persistence changes in [PR #4](https://github.com/danielbrownjr/swuf/pull/4) and [PR #6](https://github.com/danielbrownjr/swuf/pull/6) remain held. [PR #8](https://github.com/danielbrownjr/swuf/pull/8) is separate research.
