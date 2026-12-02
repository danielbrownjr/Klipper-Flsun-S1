# Shockwave engineering notes

Shockwave investigates failure paths on an FLSUN S1 Pro using the FLSUN S1 Open
Source Edition lineage. The [Klipper technical reference](Overview.md) covers
many other platforms.

## What we are qualifying

- Reject invalid heater targets and preserve shutdown ordering.
- Separate loss-triggered safety actions from recovery persistence.
- Prevent an expired blower cooldown from overriding a newer fan request.
- Preserve coherent configuration and recovery state.
- Reproduce failures on exact commits and verify corrections with inert outputs
  where practical.

## Qualification boundaries

**NOT DEVICE READY.** Cold deployment is NO-GO. Drybox heating and heated
printing remain on hold. Host tests cover software behavior. Physical
qualification still needs evidence for electrical isolation, independent
thermal cutoff, blower airflow and shutdown timing.

The [opt-in Phase 1 heater inhibit](Config_Reference.md#flsun_thermal_shutdown)
starts managed heaters inhibited and has no software rearm path. Its dedicated
loss handler acts on events delivered by Klipper. MCU sampling, buffering and
host debounce can miss transitions. The pending request queue across
`FAN_STOP` remains a separate issue from the cooldown repair.

## Working with the source

1. Record the exact commit and matching configuration.
2. Reproduce the fault with inert endpoints where practical.
3. Verify the repair and a negative control.
4. Record the observed results and open checks before proposing device work.

Use the [host test guide](../test/README.md) and the
[matched source and configuration requirements](../README.md#flsun-s1-primary-blower-cooldown).

## Reporting problems

Include the exact commit, configuration lineage, expected and observed behavior,
and relevant sanitized evidence. Keep hazardous fault reproduction offline.
The public fork's GitHub Issues are disabled. For general upstream Klipper
questions, use the [upstream contact channels](Contact.md).

## Credits

The work builds on Klipper and Guilouz's FLSUN S1 Open Source Edition. See
[project credits](Sponsors.md).
