#!/usr/bin/env python3
"""Report accepted Bluetooth presses and their origin; no alarm/bypass state.

The production adapter de-duplicates reconnect and keypress reports for one
physical press. "reconnect" is an inferred press, not a received key event.
Run with the door-alert service stopped if both would grab the same device.
"""
import argparse
import logging
import queue
from datetime import datetime

import pathlib
import sys

# The program lives in ../src; run this from the install folder, e.g.
#   cd /opt/door_alert && python3 hw_test/bt_button_test.py
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))

from bt_button import BtButton


def main():
    ap = argparse.ArgumentParser(description="Bluetooth button event diagnostic")
    selector = ap.add_mutually_exclusive_group(required=True)
    selector.add_argument("--uniq", help="Input device uniq (typically Bluetooth MAC)")
    selector.add_argument("--name", help="Exact input device name when uniq is unavailable")
    ap.add_argument("--debounce", type=float, default=3.0, help="seconds (default 3)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if args.debounce < 0:
        ap.error("--debounce must not be negative")

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s")
    events = queue.Queue()
    bt = BtButton(events.put, uniq=args.uniq, name=args.name,
                  debounce_s=args.debounce)
    bt.start()
    presses = 0
    link = None
    print("Listening for Bluetooth presses (Ctrl-C to quit)", flush=True)
    try:
        while True:
            try:
                reason = events.get(timeout=0.25)
            except queue.Empty:
                reason = None
            now = datetime.now().strftime("%H:%M:%S")
            if reason is not None:
                presses += 1
                print(f"{now} PRESS #{presses} reason={reason}", flush=True)
            if bt.connected != link:
                link = bt.connected
                print(f"{now} link={'connected' if link else 'disconnected'}", flush=True)
    except KeyboardInterrupt:
        print(f"\nDetected {presses} accepted presses")
    finally:
        bt.stop()


if __name__ == "__main__":
    main()
