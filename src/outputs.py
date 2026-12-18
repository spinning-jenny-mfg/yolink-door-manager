"""GPIO LEDs and their alternating failure indication."""
import threading
from gpiozero import LED
from policy import STANDBY, ARMED, BYPASS
RED_PIN, YELLOW_PIN, GREEN_PIN = 27, 22, 23   # BCM; each LED -> 220R -> GND
SWITCH_LED_PIN = 24                          # orange: the ARMED/AUTO switch's LED
FAIL_FLASH_PERIOD_S = 1.0

class Alternator:
    """Alternate two LEDs from one thread so they are never on together."""

    def __init__(self, a, b, half_period_s):
        self.a, self.b, self.half = a, b, half_period_s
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
    """The three mode LEDs, plus the ARMED/AUTO switch's LED if fitted. The
    switch LED shows what the software reads from the switch (lit = ARMED), so
    a broken switch wire is visible: switch at ARMED, LED dark."""

    def __init__(self, switch_led=False):
        self.red, self.yellow, self.green = LED(RED_PIN), LED(YELLOW_PIN), LED(GREEN_PIN)
        self.alt = Alternator(self.red, self.yellow, FAIL_FLASH_PERIOD_S / 2)
        self.shown = None
        self.switch_led = LED(SWITCH_LED_PIN) if switch_led else None
        self.switch_shown = None

    def show_switch(self, armed):
        if self.switch_led is None or armed == self.switch_shown:
            return
        self.switch_led.on() if armed else self.switch_led.off()
        self.switch_shown = armed

    def off(self):
        self.alt.stop()
        for led in (self.red, self.yellow, self.green):
            led.off()

    def show(self, what):
        if what == self.shown:
            return
        self.off()
        if what == STANDBY:
            self.yellow.on()
        elif what == ARMED:
            self.red.on()
        elif what == BYPASS:
            self.green.on()
        elif what == "FAIL":
            self.alt.start()
        elif what == "SYNC":
            self.yellow.blink(on_time=0.2, off_time=1.8)
        self.shown = what

    def close(self):
        self.off()
        leds = [self.red, self.yellow, self.green]
        if self.switch_led is not None:
            self.switch_led.off()
            leds.append(self.switch_led)
        for led in leds:
            led.close()
