# SHOCKWAVE

**Klipper for the FLSUN S1 family**

*Built to perform. Reworked to fail predictably.*

> Everything is broken. Good. Now we know where to start.

Shockwave is Daniel Brown's independent engineering fork of the FLSUN S1 Open Source Edition (OSE). The objective is a reliable, understandable printer, not another speed record. We investigate failure paths, make bounded repairs, and test the exact source before considering deployment.

## Start here

| Resource | Purpose |
| --- | --- |
| [Shockwave engineering notes](docs/Shockwave.md) | Project scope, safety boundaries and verification |
| [Documentation index](docs/Overview.md) | Inherited Klipper technical reference |
| [Host test guide](test/README.md) | Reproducible offline regression tests |
| [FLSUN OSE wiki](https://guilouz.github.io/FLSUN-S1-Open-Source-Edition/home.html) | Upstream device-specific background |
| [Issue tracker](https://github.com/danielbrownjr/Klipper-Flsun-S1/issues) | Fork-specific reports |

## Current status

**Experimental source; not device ready.** Host test results are not electrical qualification. Do not install or activate this candidate on a printer as a ready-to-use release. Cold deployment is not approved; heated operation remains on hold in the Shockwave qualification program.

## Engineering principles

- Safety precedes recovery. A failed print is preferable to an uncontrolled machine.
- A command is not confirmation. Requested outputs and physical outcomes are different evidence.
- Test failure paths as deliberately as normal paths.
- Keep source and configuration together. Make rollback reproducible.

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

## Provenance and license

Shockwave builds on [Klipper](https://github.com/Klipper3d/klipper), the FLSUN adaptations, and [Guilouz's FLSUN S1 Open Source Edition](https://github.com/Guilouz/FLSUN-S1-Open-Source-Edition). Their contributions remain part of the project's history. See [credits](docs/Sponsors.md) and the [GNU GPL license](COPYING). This independent fork is not an official FLSUN or upstream Klipper release.
