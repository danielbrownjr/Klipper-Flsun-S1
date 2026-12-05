# Contributing to SWUF

SWUF follows the [Klipper contribution guide](docs/CONTRIBUTING.md) for code style, review expectations and upstream contributions. Keep SWUF-specific documentation in [docs/SWUF](docs/SWUF) and preserve upstream authorship and the [GNU GPL v3 license](COPYING).

1. Identify the exact source revision and target a focused change. For SWUF integrations, target `shockwave/stable` unless the relevant PR specifies a different base.
2. State the observed behavior, expected behavior, affected source and configuration, and verification limits in the PR. Include the source revision and sanitized evidence.
3. Use the documented [inert host tests](test/README.md) where applicable. Changes affecting hardware behavior require separately scoped qualification. Keep private printer logs, configuration and operational details out of the PR.

Changes intended for upstream Klipper follow its own contribution and contact process. Do not direct SWUF-specific defects to upstream Klipper or Guilouz; a dedicated SWUF reporting channel has not yet been established. See [Validation](docs/SWUF/Validation.md) for the SWUF evidence categories.
