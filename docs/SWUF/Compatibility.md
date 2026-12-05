# SWUF compatibility

SWUF targets the FLSUN S1 and S1 Pro through the [Guilouz FLSUN S1 Open Source Edition](https://guilouz.github.io/FLSUN-S1-Open-Source-Edition/home.html). The public source descends from [Guilouz's FLSUN Klipper fork](https://github.com/Guilouz/Klipper-Flsun-S1). The target list describes development scope. The documented on-device result is limited to one S1 Pro.

| Profile | Evidence |
| --- | --- |
| S1 Pro on OSE | One supervised cold startup on an SD-booted ARMv7 environment with Linux `6.1.99flsun`, and the existing MCU firmware, Moonraker and KlipperScreen. |
| FLSUN S1 | Included in project scope. On-device acceptance is unreported. |
| Other models and hardware revisions | Compatibility and acceptance are unestablished. |

The observed Klipper environment used Jinja2 2.11.3, MarkupSafe 1.1.1, greenlet 3.1.1, CFFI 1.17.1, pyserial 3.4 and pycparser 2.22. The isolated native ARM fixture used the same library versions on a separate hardware and kernel profile.

## User-visible behavior changes

- Nonzero `M109` and `SET_HEATER_TEMPERATURE WAIT=1` use `[heaters] heater_wait_timeout`; `TEMPERATURE_WAIT` uses `[heaters] sensor_wait_timeout`. Both default to 900 seconds, with finite positive settings up to 3600 seconds. A failed heater wait clears its target only while it still owns that target; `TEMPERATURE_WAIT` observes temperature and does not set or clear heater targets.
- Temperature waits require finite readings with a known origin no more than seven seconds old. Polled userspace `temperature_host` files cannot establish measurement time; cached BMP388/BME680 reports without a new valid temperature conversion cannot satisfy a wait. Combined sensors require valid origins for every constituent. Ordinary sensor reporting and control callbacks remain active.
- FLSUN `M190` retains its separate `[heater_bed] m190_wait_timeout` (900 seconds by default, finite positive values up to 3600 seconds). These are host-command deadlines, not independent physical cutoff guarantees.

Previously unbounded waits may now fail. Review third-party macros and slicer commands that rely on indefinite waiting or unsupported sensor provenance. See [heater configuration](../Config_Reference.md#heaters) and [G-code commands](../G-Codes.md#temperature_wait).

For the exact commit, tree and evidence limits, see [Validation](Validation.md). The public [FLSUN config templates](../../config/FLSUN%20S1) show the matched host configuration. They do not include a printer's local calibration, saved state and overrides. Upstream installation references describe their respective upstream projects. SWUF provides no general deployment or printing recommendation.
