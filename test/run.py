#!/usr/bin/env python3
"""Run the offline code tests.

    python3 test/run.py              every test in this directory (seconds)
    python3 test/run.py -v           verbose

The tests are black box: events and clocks in, observable effects out, with
fakes only at the edges (YoLink HTTP, the MQTT broker, LEDs, notification
channels). See harness.py.

Only this directory is searched. The on-site checks in ../hw_test use real
hardware, the live YoLink account and the real siren, and are never run here.
Exit status is nonzero if anything fails.
"""
import argparse
import logging
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--log", action="store_true", help="show the program's log output")
    args = ap.parse_args()
    if not args.log:
        logging.getLogger("door_alert").addHandler(logging.NullHandler())
        logging.getLogger("door_alert").propagate = False

    sys.path.insert(0, str(HERE))
    suite = unittest.defaultTestLoader.discover(str(HERE), pattern="test_*.py",
                                                top_level_dir=str(HERE))
    result = unittest.TextTestRunner(verbosity=2 if args.verbose else 1).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
