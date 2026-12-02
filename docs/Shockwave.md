# Shockwave engineering notes

*Make the machine understandable before making it fast.*

Shockwave is an independent rehabilitation effort for an FLSUN S1 Pro using the FLSUN S1 Open Source Edition lineage. The inherited documentation covers many Klipper platforms; it is reference material, not a qualification statement for this printer.

## Evidence, not optimism

| Area | Engineering objective |
| --- | --- |
| Thermal control | Reject invalid targets and improve shutdown ordering |
| Power-loss handling | Separate safety actions from recovery persistence |
| Cooling | Prevent stale cooldown commands from overriding current demand |
| Persistence | Preserve coherent configuration and recovery state |
| Verification | Reproduce defects, test corrections and preserve exact source identity |

These are work areas, not promises that every defect is resolved.

## Qualification boundaries

**Not device ready.** Cold deployment and heated operation remain unapproved in the current qualification program. An offline host test cannot establish electrical isolation, independent thermal cutoff behavior, actual fan airflow or physical shutdown timing.

The experimental Phase 1 heater inhibit is opt-in and permanently inhibited when enabled; it has no arming path. Its dedicated power-loss callback acts on delivered events, not all physical assertions. Sampling, buffering and deferred debounce can lose events. See [configuration reference](Config_Reference.md).

The asynchronous FAN_STOP queue limitation remains separate from the primary blower cooldown repair.

## Working with the source

1. Identify the exact commit and matching configuration.
2. Reproduce the failure with inert endpoints wherever practical.
3. Test the proposed correction and a negative control.
4. Record what was tested and what remains unverified.
5. Keep deployment and physical acceptance separate from source integration.

See the [host test guide](../test/README.md) and the [matched source/configuration requirements](../README.md#flsun-s1-primary-blower-cooldown).

## Reporting problems

Use the [fork issue tracker](https://github.com/danielbrownjr/Klipper-Flsun-S1/issues). Include the exact commit, configuration lineage, expected and observed behavior, and relevant sanitized evidence. Do not recreate a hazardous fault on an energized printer for a report. General upstream Klipper questions belong in the upstream community; see [contact](Contact.md).

## Credits

The work stands on Klipper and Guilouz's FLSUN S1 Open Source Edition. See [project credits](Sponsors.md).
