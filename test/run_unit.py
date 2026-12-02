#!/usr/bin/env python3
"""Run Shockwave's host-only unit suite in discovery or reverse order."""

import argparse
from pathlib import Path
import sys
import unittest


def cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reverse', action='store_true', help='reverse discovery order')
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    # Bind the namespace before exposing klippy/klippy.py and legacy imports.
    import klippy
    sys.path.insert(1, str(root / 'klippy'))

    loader = unittest.TestLoader()
    suite = loader.discover(str(root / 'test' / 'unit'))
    if loader.errors:
        for error in loader.errors:
            print(error, file=sys.stderr)
        return 1
    ordered = list(cases(suite))
    if not ordered:
        print('No unit tests discovered', file=sys.stderr)
        return 1
    if args.reverse:
        ordered.reverse()
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(ordered))
    print(f'Skipped: {len(result.skipped)}')
    return 0 if result.wasSuccessful() and not result.skipped else 1


if __name__ == '__main__':
    sys.exit(main())
