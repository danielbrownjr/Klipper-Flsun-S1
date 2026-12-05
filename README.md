# Shockwave Unified Firmware (SWUF)

**Move fast. (Don't) break things.**

SWUF is an independent Klipper fork focused on reliability and safety-related firmware behavior for FLSUN S1 and S1 Pro printers running Guilouz's Open Source Edition. It builds on Klipper and the Open Source Edition work of Guilouz and other contributors. SWUF is not affiliated with, endorsed by or certified by FLSUN.

## Development status

[shockwave/stable](https://github.com/thetechbenders/swuf/tree/shockwave/stable) contains the accepted development source baseline. On December 5, 2026, one S1 Pro passed a supervised cold startup using [commit `211be039600c`](https://github.com/thetechbenders/swuf/commit/211be039600c0cb7209012456d953ffc177f65b8) and its matched printer configuration. Klipper reported Ready, Moonraker connected, and the operator confirmed KlipperScreen Ready. The existing mesh and calibration data were retained.

Drybox heating and heated printing remain on hold for the observed machine. The milestone covers startup only, and SWUF has no public release or general installation recommendation.

- [Architecture](docs/SWUF/Architecture.md) describes the host, MCU and configuration boundaries.
- [Compatibility](docs/SWUF/Compatibility.md) records the intended models and the observed test profile.
- [Validation](docs/SWUF/Validation.md) lists exact revisions, test instructions and evidence.
- [Roadmap](docs/SWUF/Roadmap.md) tracks remaining qualification and held work.
- [Changelog](CHANGELOG.md) summarizes the development baseline.
- [Contributing](CONTRIBUTING.md) explains how to prepare a focused change.

## Upstream Klipper

[![Klipper](docs/img/klipper-logo-small.png)](https://www.klipper3d.org/)

Klipper is a 3d-Printer firmware. It combines the power of a general
purpose computer with one or more micro-controllers. See the
[features document](https://www.klipper3d.org/Features.html) for more
information on why you should use Klipper.

The [Klipper installation guide](https://www.klipper3d.org/Installation.html) covers upstream Klipper. For the status of this fork, see [SWUF compatibility](docs/SWUF/Compatibility.md).

Klipper is Free Software. See the [license](COPYING) or read the
[documentation](https://www.klipper3d.org/Overview.html). We depend on
the generous support from our
[sponsors](https://www.klipper3d.org/Sponsors.html).

## FLSUN Open Source Edition

See the [FLSUN S1 Open Source Edition wiki](https://guilouz.github.io/FLSUN-S1-Open-Source-Edition/home.html) for upstream OSE documentation and installation material.

<a href="https://guilouz.github.io/FLSUN-S1-Open-Source-Edition/home.html" target="_blank"><img width="350" src="https://github.com/Guilouz/FLSUN-S1-Open-Source-Edition/blob/main/docs/assets/images/open-source-edition.png?raw=true" alt="FLSUN S1 Open Source Edition"></a>

## FLSUN S1 primary blower cooldown

For SW-016, take Klipper host source and
[the FLSUN macro configuration](config/FLSUN%20S1/Configurations/macros.cfg) from the same
qualified commit. The host source provides the cooldown commands used by those
macros. End and cancel request S128 for 60 seconds. Normal job start cancels any
old cooldown and requests primary blower off. Power-loss recovery cancels old
cooldown without clearing the primary demand restored earlier in the recovery
sequence. The chamber fan uses its own command path.

Before any separately authorized deployment, record the installed source commit
and back up the active configuration and its includes. Stage the matched source
and configuration together before Klipper loads either. Use the same rule for
rollback. Restore the prior source commit and its corresponding configuration
as a pair, including the prior macros and delayed G-code if present. Verify the
source commit, active configuration bytes and include paths before loading them.

The new macros require both `_FLSUN_FAN_COOLDOWN` and
`_FLSUN_CANCEL_FAN_COOLDOWN`. An older host lacks these commands and can interrupt
start, end or cancel macro execution. Older macros on the new host still use
the delayed-zero path. `WAIT_COOLING` was removed from the new configuration.
Check external macros, slicer start/end G-code and UI hooks for
`UPDATE_DELAYED_GCODE ID=WAIT_COOLING`, then adapt any callers before switching
the matched pair.

Host unit results cover command ordering and ownership. Device qualification
and deployment require separate acceptance.
