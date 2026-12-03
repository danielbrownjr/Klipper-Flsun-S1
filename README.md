# SWUF: Close-to-source Klipper for FLSUN S1/S1 Pro

## Move Fast. (Don't) Break Things.

SWUF (Shockwave Unfucked) is Daniel Brown's independent Klipper fork based on the FLSUN S1
Open Source Edition. The work focuses on failure handling, bounded repairs and
reproducible evidence for the FLSUN S1 Pro under qualification.

## Start here

- [Engineering notes](docs/Shockwave.md) for the work under qualification and its safety boundaries.
- [Klipper technical reference](docs/Overview.md) for configuration, G-code and internals.
- [Host test guide](test/README.md) for offline regression checks.
- [FLSUN OSE wiki](https://guilouz.github.io/FLSUN-S1-Open-Source-Edition/home.html) for device-specific background.
- [Reporting problems](docs/Shockwave.md#reporting-problems) for the evidence to include.

## Qualification status

**Experimental source. NOT DEVICE READY.** Cold deployment is NO-GO. Drybox
heating and heated printing remain on hold. Host tests establish command
behavior on the tested source. Electrical, thermal and physical acceptance
remain open.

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

SWUF builds on [Klipper](https://github.com/Klipper3d/klipper) and
[Guilouz's FLSUN S1 Open Source Edition](https://github.com/Guilouz/FLSUN-S1-Open-Source-Edition).
See [project credits](docs/Sponsors.md) and the [GNU GPL license](COPYING).
