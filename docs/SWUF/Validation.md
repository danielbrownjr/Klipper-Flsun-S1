# SWUF validation

The accepted source baseline is [`211be039600c0cb7209012456d953ffc177f65b8`](https://github.com/thetechbenders/swuf/commit/211be039600c0cb7209012456d953ffc177f65b8), tree `2058983f7f799ed90ec8bd83d5cf52ea78d43b7b`. [PR #14](https://github.com/thetechbenders/swuf/pull/14) merged the qualified head `b2519e123c2c84dcc65f8de98575e6a1fe579934`, which has the same tree.

| Evidence | Observed result |
| --- | --- |
| Historical x86-64 host unit suite | 167/167 in normal order and 167/167 in reverse order, zero skips, using the isolated dependency profile in the [test README](../../test/README.md). |
| Historical native ARM unit suite | 167/167 in normal order and 167/167 in reverse order, with zero skips. The run used a separate offline ARM hard-float fixture with 4 KiB pages and CPython 3.13.5. It qualifies that source tree on the observed fixture profile. |
| Focused inert configuration review | On the isolated native ARM fixture, 13 affected template values matched the public Git source and compiled under the deployed Jinja version. Thirteen macro registrations, including the unchanged clear helper, and ten inert fixture groups passed. The fixtures covered paired startup registration, command ordering, expected error paths, cooldown and ownership cleanup. |
| S1 Pro cold startup | On December 5, 2026, the exact source and paired active configuration passed one supervised cold startup. Klipper reached Ready, Moonraker connected and the operator confirmed KlipperScreen Ready. The paired configuration, existing mesh and saved state were verified. The operator reported no unintended heating or movement with independent safeguards in place. Physical observations are operator-attested. |

## Reproducing the public unit tests

These commands reproduce the public host-suite workflow, not the native ARM or on-device qualification. Use the exact commit above in a local checkout and follow the x86-64 dependency profile and isolation guidance in the [test README](../../test/README.md). The native ARM library profile is listed in [Compatibility](Compatibility.md). From the repository root, leave `PYTHONPATH` unset and run with the isolated environment's interpreter.

```sh
git rev-parse HEAD 'HEAD^{tree}'
timeout 90s python -B -W error::ResourceWarning test/run_unit.py
timeout 90s python -B -W error::ResourceWarning test/run_unit.py --reverse
```

The runner exercises public source using inert fixtures. Relevant coverage includes [temperature waits](../../test/unit/test_sw015_temperature_wait.py), [SW-015 regressions](../../test/unit/test_sw015_review_regressions.py), [bed shutdown](../../test/unit/test_flsun_bed_shutdown.py) and [blower cooldown](../../test/unit/test_shockwave_cpap_cooldown.py). The exact deployed-state fixture inputs and the machine observations are outside the public unit suite.

Heated printing and drybox heating remain on hold. Full target metadata and production recovery, independent cutoff timing, thermal acceptance and power-loss behavior remain outstanding. Hosted CI was unavailable for this source-only integration. SWUF has no public release. See [Roadmap](Roadmap.md) for the remaining gates.
