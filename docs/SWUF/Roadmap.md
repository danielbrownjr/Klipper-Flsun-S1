# SWUF roadmap

The accepted development tree includes bounded temperature waits, heater-admission and cancellation changes, blower cooldown and managed log retention. One S1 Pro has passed a supervised cold startup on that exact source and matched active configuration. [Development changelog](../../CHANGELOG.md) · [Validation](Validation.md)

## Held work

Persistence work in [PR #4](https://github.com/thetechbenders/swuf/pull/4) and [PR #6](https://github.com/thetechbenders/swuf/pull/6) remains held pending applicable timing and recovery qualification. [PR #8](https://github.com/thetechbenders/swuf/pull/8) is a separate research branch.

## Qualification gates

| Gate | Status |
| --- | --- |
| G1 – Target timing and independent cutoff | Open. Actual storage latency, host/MCU queue lead and reserve, and physical de-energization margins remain outstanding. |
| G2 – Target applicability and recovery | Partial. The scoped offline rollback set was verified and the on-device cold startup was observed. Full production restore and target metadata acceptance remain open. |
| G3 – Physical power-loss behavior | Unpassed. |
| G4 – Native source qualification | Passed on the observed isolated ARM profile for the accepted tree. |
| G5 – Physical thermal qualification | Unpassed. Heated printing and drybox heating remain on hold. |
| G6 – Production recovery | Unpassed. |
| G7 – Hosted CI | Unavailable for the source-only integration. |

The G-gates above and SW/N identifiers refer to the project's internal qualification and repair records; the descriptions below summarize their public status. SW-001 (drybox sample provenance) remains open for drybox sensor measurement time, validity and stale-data handling. N2 remains open for combined-sensor cadence and freshness on target. SW-015 remains open for remaining applicable target qualification.
