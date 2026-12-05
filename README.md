# Shockwave Unified Firmware (SWUF)

**Move fast. (Don't) break things.**

SWUF is an independent, community-developed Klipper fork focused on reliability, maintainability and safety-related firmware improvements for the FLSUN S1/S1 Pro Open Source Edition. It builds on the work of the Klipper project, FLSUN and the Open Source Edition contributors, including Guilouz. It is not an official FLSUN release or an endorsement by FLSUN.

## Development status

The first supervised cold startup on an S1 Pro was successful on December 5, 2026, using [commit `211be039600c`](https://github.com/danielbrownjr/swuf/commit/211be039600c0cb7209012456d953ffc177f65b8) and its matched printer configuration. Klipper reported Ready, Moonraker connected, KlipperScreen was operational, and the existing mesh and calibration data were retained. No heating, motion or print qualification was performed during that window.

The [`shockwave/stable`](https://github.com/danielbrownjr/swuf/tree/shockwave/stable) branch contains the accepted source baseline. The branch name does not imply production or thermal qualification. Heated printing and drybox heating remain on hold for the tested machine; this is development firmware, not an installation recommendation for other printers.

Current development focuses on bounded temperature waits, sensor freshness, heater shutdown and command ownership, primary blower lifecycle, bounded logging, and reliable state persistence and recovery. Pending persistence work is not represented as complete. Source-only qualification and a supervised cold startup are distinct from hardware and printing acceptance.

## Upstream Klipper

[![Klipper](docs/img/klipper-logo-small.png)](https://www.klipper3d.org/)

Klipper is a 3d-Printer firmware. It combines the power of a general
purpose computer with one or more micro-controllers. See the
[features document](https://www.klipper3d.org/Features.html) for more
information on why you should use Klipper.

To begin using Klipper start by
[installing](https://www.klipper3d.org/Installation.html) it.

Klipper is Free Software. See the [license](COPYING) or read the
[documentation](https://www.klipper3d.org/Overview.html). We depend on
the generous support from our
[sponsors](https://www.klipper3d.org/Sponsors.html).

<br />

## About

This version of Klipper is compatible with FLSUN S1.

Wiki is available here:

<a href="https://guilouz.github.io/FLSUN-S1-Open-Source-Edition/home.html" target="_blank"><img width="350" src="https://github.com/Guilouz/FLSUN-S1-Open-Source-Edition/blob/main/docs/assets/images/open-source-edition.png?raw=true"></a>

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
