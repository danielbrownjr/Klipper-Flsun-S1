# SWUF compatibility

SWUF targets the FLSUN S1 and S1 Pro through the [Guilouz FLSUN S1 Open Source Edition](https://guilouz.github.io/FLSUN-S1-Open-Source-Edition/home.html). The public source descends from [Guilouz's FLSUN Klipper fork](https://github.com/Guilouz/Klipper-Flsun-S1). The target list describes development scope. The documented on-device result is limited to one S1 Pro.

| Profile | Evidence |
| --- | --- |
| S1 Pro on OSE | One supervised cold startup on an SD-booted ARMv7 environment with Linux `6.1.99flsun`, 32-bit CPython 3.13.5 and the existing MCU firmware, Moonraker and KlipperScreen. |
| FLSUN S1 | Included in project scope. On-device acceptance is unreported. |
| Other models and hardware revisions | Compatibility and acceptance are unestablished. |

The observed Klipper environment used Jinja2 2.11.3, MarkupSafe 1.1.1, greenlet 3.1.1, CFFI 1.17.1, pyserial 3.4 and pycparser 2.22. The isolated native ARM fixture used the same library versions on a separate hardware and kernel profile.

For the exact commit, tree and evidence limits, see [Validation](Validation.md). The public [FLSUN config templates](../../config/FLSUN%20S1) show the matched host configuration. They do not include a printer's local calibration, saved state and overrides. Upstream installation references describe their respective upstream projects. SWUF provides no general deployment or printing recommendation.
