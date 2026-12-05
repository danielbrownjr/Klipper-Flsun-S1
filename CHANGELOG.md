# SWUF changelog

This log summarizes SWUF development changes using the [accepted source baseline](https://github.com/thetechbenders/swuf/commit/211be039600c0cb7209012456d953ffc177f65b8). Upstream provenance is in the retained Git history and the [Klipper documentation](docs/Overview.md).

## Development baseline `211be03` (2026-12-05)

### Temperature waits and heater control

- Bounded temperature waits across supported heater and sensor paths. Changes cover target admission, temperature sample provenance, and cleanup for macros that own heater targets. See the [temperature wait implementation](klippy/extras/temperature_wait.py) and [SW-015 integration](https://github.com/thetechbenders/swuf/pull/14).
- Hardened bed and heater commands against invalid targets and retained checks for the two-zone bed. Routed FLSUN cancel and power-loss handling through heater-off sequencing before its continuation. See [heater shutdown](klippy/extras/flsun_thermal_shutdown.py) and [bed shutdown tests](test/unit/test_flsun_bed_shutdown.py).

### User-visible behavior changes

- Nonzero `M109` and `SET_HEATER_TEMPERATURE WAIT=1` use `[heaters] heater_wait_timeout`; `TEMPERATURE_WAIT` uses `[heaters] sensor_wait_timeout`. Both default to 900 seconds, with finite positive settings up to 3600 seconds. A failed heater wait clears its target only while it still owns that target; `TEMPERATURE_WAIT` observes temperature and does not set or clear heater targets.
- Temperature waits require finite readings with a known origin no more than seven seconds old. Polled userspace `temperature_host` files cannot establish measurement time; cached BMP388/BME680 reports without a new valid temperature conversion cannot satisfy a wait. Combined sensors require valid origins for every constituent. Ordinary sensor reporting and control callbacks remain active.
- FLSUN `M190` retains its separate `[heater_bed] m190_wait_timeout` (900 seconds by default, finite positive values up to 3600 seconds). These are host-command deadlines, not independent physical cutoff guarantees.

See [heater configuration](docs/Config_Reference.md#heaters) and [G-code commands](docs/G-Codes.md#temperature_wait) for the detailed contract.

## Fan behavior and logging

- Moved primary blower cooldown scheduling into the Klipper host. Matched macros fence stale cooldown at print start and preserve the fan demand restored during power-loss recovery. See the [compatibility and rollback guidance](README.md#flsun-s1-primary-blower-cooldown).
- Added bounded Klipper log rotation and retention for managed logs. See the [logging implementation](klippy/queuelogger.py) and [logging tests](test/unit/test_queuelogger.py).

## Validation milestone

One S1 Pro completed a supervised cold startup on the accepted baseline and its paired configuration. Details and limits are in [Validation](docs/SWUF/Validation.md). Persistence changes in [PR #4](https://github.com/thetechbenders/swuf/pull/4) and [PR #6](https://github.com/thetechbenders/swuf/pull/6) remain held. [PR #8](https://github.com/thetechbenders/swuf/pull/8) is separate research.
