"""Input adapters: event generation only, no alarm policy.

Three physical inputs, one class each. Each turns its hardware into events on
the queue; what an event means is decided by the groups' policies.

  InsideButton   momentary pushbutton by the door (GPIO 26)  -> ("button", "gpio")
                 bypass while armed; pressed again, re-arm
  OutsideButton  optional Bluetooth button(s) outside        -> ("outside_button", src, name)
                 one per [outside_button.NAME] section;
                 disarm or top up a bypass only, never re-arm
  ArmSwitch      optional ARMED/AUTO switch (GPIO 12)         -> ("switch", armed)
                 at ARMED, arm groups even inside their DND window
"""
import logging
log = logging.getLogger("door_alert")

# BCM numbers. Each input connects its pin to ground (internal pull-up).
INSIDE_BUTTON_PIN = 26          # momentary bypass button
ARM_SWITCH_PIN = 12             # ARMED/AUTO switch: closed (to ground) = ARMED
INSIDE_BUTTON_BOUNCE_S = 0.05


class InsideButton:
    """The momentary bypass pushbutton inside, by the door. A press is an edge,
    so it's taken from gpiozero's callback (on its own thread) and put on the
    queue as ("button", "gpio", None)."""

    def __init__(self, events, pin=INSIDE_BUTTON_PIN, button_class=None):
        if button_class is None:
            from gpiozero import Button as button_class
        self.button = button_class(pin, pull_up=True, bounce_time=INSIDE_BUTTON_BOUNCE_S)
        self.button.when_pressed = lambda: events.put(("button", "gpio", None))

    def close(self):
        self.button.close()


class ArmSwitch:
    """The ARMED/AUTO toggle switch. ARMED connects the GPIO to ground
    (internal pull-up), so ARMED reads as pressed.

    Polled from the main loop rather than edge callbacks: a toggle is a level,
    and polling can't miss the final edge of a bouncy contact. A change is
    posted as ("switch", armed, None) after two equal readings in a row; the
    first reading is posted at once, so the state is known at startup."""

    def __init__(self, events, pin=ARM_SWITCH_PIN, button_class=None):
        if button_class is None:
            from gpiozero import Button as button_class
        self.events = events
        self.button = button_class(pin, pull_up=True)
        self.posted = None
        self.candidate = None

    def poll(self):
        v = bool(self.button.is_pressed)
        if self.posted is None or (v != self.posted and v == self.candidate):
            self.posted = v
            log.info("ARMED/AUTO switch: %s", "ARMED" if v else "AUTO")
            self.events.put(("switch", v, None))
        self.candidate = v

    def close(self):
        self.button.close()


class OutsideButton:
    """One Bluetooth button outside (bt_button.py), from an [outside_button.NAME]
    section.

    BtButton runs in its own thread and reports one press per physical press,
    whether the button was awake (key-down) or asleep (the reconnect is the
    press). Each press only posts ("outside_button", source, name) to the
    event queue; the groups that list the name decide what it means.

    evdev/pyudev are imported only when a button is configured, so a system
    without them runs fine with none. If it can't start, or its thread dies,
    the health check reports it by name.
    """

    def __init__(self, events, spec):
        self.name = spec["name"]
        self.bt = None
        self.error = None
        try:
            from bt_button import BtButton
            self.bt = BtButton(lambda src: events.put(("outside_button", src, self.name)),
                               uniq=spec["uniq"] or None, name=spec["device_name"] or None,
                               debounce_s=spec["debounce_s"])
            self.bt.start()
            log.info("outside button %s: watching for %s", self.name,
                     spec["uniq"] or spec["device_name"])
        except Exception as e:  # missing module, no permission, no udev ...
            self.bt = None
            self.error = f"outside button {self.name} unavailable: {e}"
            log.error("%s", self.error)

    def problem(self):
        """None if fine; otherwise a short reason for the health check."""
        if self.error:
            return self.error
        if self.bt is not None and not self.bt._thread.is_alive():
            return f"outside button {self.name} thread stopped"
        return None

    def close(self):
        if self.bt is not None:
            self.bt.stop()

