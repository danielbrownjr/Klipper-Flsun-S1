# Shockwave host unit tests

Use an isolated host Python environment. The known x86_64 CPython 3.13.18
fixture uses pyserial 3.5, greenlet 3.3.2, cffi 2.0.0, pycparser 3.0,
Jinja2 3.1.6 and its compatible MarkupSafe 3.0.3. This dependency set
covers the host unit suite. It does not establish target compatibility
or a full Klipper runtime environment.

From the repository root, run with the environment's interpreter:

```sh
timeout 90s python -B -W error::ResourceWarning test/run_unit.py
timeout 90s python -B -W error::ResourceWarning test/run_unit.py --reverse
```

The runner binds the Klippy namespace before adding the directory used
by legacy imports. Leave PYTHONPATH unset. It reports skips and exits
nonzero for discovery errors, an empty suite, failures, errors or skips.
The suite uses inert fixtures and does not qualify printer hardware.
