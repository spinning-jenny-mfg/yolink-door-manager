#!/usr/bin/env python3
"""io_test.py - exercise the door-alert controller's buttons, switch and LEDs.

Each button press advances the LEDs through the controller's four indications:

    STANDBY  yellow solid
    ARMED    red solid
    BYPASS   green solid
    FAIL     red / yellow alternating (never both lit at the same time)

Pin assignments are constants below (BCM numbering).
Run:  python3 io_test.py      Ctrl-C to quit.

The ARMED/AUTO switch's orange LED follows the switch (lit = ARMED) and each
change is printed. ARMED must connect the pin to ground: if the LED lights at
AUTO, the switch is wired the wrong way round. On a board without the switch it
just reads AUTO.

The button callback only posts to a queue, and the main loop does all LED
changes: the same single-consumer pattern the real controller will use.
"""

import queue
import signal
import sys
import threading

from gpiozero import LED, Button

# --- Hardware (BCM numbering) ----------------------------------------------
RED_PIN = 27      # red LED    -> 220R -> GND
YELLOW_PIN = 22   # yellow LED -> 220R -> GND
GREEN_PIN = 23    # green LED  -> 220R -> GND
BUTTON_PIN = 26   # button -> 1k -> GND, internal pull-up
SWITCH_PIN = 12   # ARMED/AUTO switch -> GND (closed = ARMED), internal pull-up
SWITCH_LED_PIN = 24  # orange LED -> 220R -> GND

BUTTON_BOUNCE_S = 0.05
FAIL_FLASH_PERIOD_S = 1.0  # red/yellow each lit for half of this
# ---------------------------------------------------------------------------

STATES = ["STANDBY", "ARMED", "BYPASS", "FAIL"]


class Alternator:
    """Alternate two LEDs from one thread so they are never on together.

    Each step turns the lit LED off before turning the other on, so the
    pins never source current for both LEDs at once.
    """

    def __init__(self, a, b, half_period_s):
        self.a, self.b = a, b
        self.half = half_period_s
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self.stop()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while True:
            self.b.off()
            self.a.on()
            if self._stop.wait(self.half):
                break
            self.a.off()
            self.b.on()
            if self._stop.wait(self.half):
                break
        self.a.off()
        self.b.off()

    def stop(self):
        if self._thread is not None:
            self._stop.set()
            self._thread.join()
            self._thread = None


class Display:
    def __init__(self, red, yellow, green, flash_period_s):
        self.red, self.yellow, self.green = red, yellow, green
        self.alt = Alternator(red, yellow, flash_period_s / 2)

    def off(self):
        self.alt.stop()
        for led in (self.red, self.yellow, self.green):
            led.off()

    def show(self, state):
        self.off()
        if state == "STANDBY":
            self.yellow.on()
        elif state == "ARMED":
            self.red.on()
        elif state == "BYPASS":
            self.green.on()
        elif state == "FAIL":
            self.alt.start()
        else:
            raise ValueError(f"unknown state {state!r}")


def main():
    # Treat SIGTERM (systemctl stop, kill) like Ctrl-C so LEDs get turned off.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    red, yellow, green = LED(RED_PIN), LED(YELLOW_PIN), LED(GREEN_PIN)
    button = Button(BUTTON_PIN, pull_up=True, bounce_time=BUTTON_BOUNCE_S)
    display = Display(red, yellow, green, FAIL_FLASH_PERIOD_S)
    switch = Button(SWITCH_PIN, pull_up=True)
    switch_led = LED(SWITCH_LED_PIN)

    events = queue.Queue()
    button.when_pressed = lambda: events.put("press")

    print(f"pins: red={RED_PIN} yellow={YELLOW_PIN} green={GREEN_PIN} "
          f"switch-led={SWITCH_LED_PIN} button={BUTTON_PIN} switch={SWITCH_PIN}  (BCM)")
    print("press the button to cycle states, Ctrl-C to quit")
    shown = None

    def show_switch():
        # Polled like the controller does: the switch is a level, not an edge.
        nonlocal shown
        if switch.is_pressed == shown:
            return
        shown = switch.is_pressed
        switch_led.on() if shown else switch_led.off()
        print(f"switch: {'ARMED (pin to ground, LED on)' if shown else 'AUTO (LED off)'}")

    idx = 0
    display.show(STATES[idx])
    print(f"-> {STATES[idx]}")
    try:
        while True:
            show_switch()
            try:
                ev = events.get(timeout=0.25)  # timeout keeps Ctrl-C responsive
            except queue.Empty:
                continue
            if ev == "press":
                idx = (idx + 1) % len(STATES)
                display.show(STATES[idx])
                print(f"-> {STATES[idx]}")
    except KeyboardInterrupt:
        print()
    finally:
        display.off()
        switch_led.off()
        for dev in (button, red, yellow, green, switch, switch_led):
            dev.close()
        print("LEDs off, GPIO released")


if __name__ == "__main__":
    main()
