"""Black-box test harness: drive the controller only from outside.

In:  events on the queue (buttons, the switch, MQTT reports and connection
     events), the wall clock and the monotonic clock.
Out: what YoLink was asked to do (siren calls, state reads), what was pushed
     (alarm channels and Kuma), the LEDs, whether the MQTT link is up, and
     Controller.status() (each group's mode).

Fakes stand at the system's edges: the YoLink HTTP API (FakeYoLink), the MQTT
broker (FakeBroker), the LEDs (FakeDisplay), the notification channels
(FakeNotifier) and the health outbox (FakeOutbox). Everything in between is
the real code.
"""
import datetime as dt
import time
from datetime import timezone
from unittest.mock import patch

import requests

import stubs  # noqa: F401  (src/ on the path; device libraries faked)
from stubs import config
from yolink_client import YoLinkError
from runtime import EventQueue

H = lambda h, m=0: h * 60 + m


PORCH = "porch"     # the outside button's name in the suites' usual entry group

# The suites' usual entry group (the example's [group.entry] with these settings).
# A System(...) keyword with one of these names changes it for that test.
ENTRY_SETTINGS = dict(dnd_start=H(22), dnd_end=H(6), preflight_min=20, bypass_timer=True,
                      bypass_minutes=15)
PORCH_MINUTES = 10  # the porch button's bypass time; System(porch_minutes=...) changes it


def _entry(group, settings):
    from dataclasses import replace
    from events import INSIDE_BUTTON
    from policy import Schedule
    return replace(group, schedule=Schedule(settings["dnd_start"], settings["dnd_end"]),
                   preflight_min=settings["preflight_min"],
                   bypass_inputs=frozenset({INSIDE_BUTTON, PORCH}),
                   bypass_timer=settings["bypass_timer"],
                   bypass_minutes=settings["bypass_minutes"])


class FakeYoLink:
    """The YoLink cloud account as the controller sees it over HTTP."""

    def __init__(self, sensors=("sensor-1",), sirens=("siren-1",), hub="hub-1",
                 names=None):
        self.names = names or {}
        self.token = None
        self.refresh_token = None
        self.expires_in = 7200.0
        self.age_fraction = 0.1
        self.home_id = None
        self.devices = {}
        self.api_down = False        # every call raises a network error
        self.door = {s: "closed" for s in sensors}
        self.battery = {s: 4 for s in sensors}
        self.clock = dt.datetime.now  # the test's wall clock (System sets it)
        self.report_at = {}          # device -> local datetime of its last report;
                                     # absent = reported 10 min ago
        self.online = {}             # device -> bool (absent = not reported)
        self.failing = {}            # device -> YoLinkError message
        self.siren_duration_s = {s: 30 for s in sirens}
        self.siren_calls = []
        self.reads = []
        self._all = [(s, "DoorSensor") for s in sensors] + [(s, "Siren") for s in sirens]
        if hub:
            self._all.append((hub, "Hub"))
            self.online[hub] = True

    # ---- account -------------------------------------------------------------

    def _net(self):
        if self.api_down:
            raise requests.ConnectionError("network down")

    def get_token(self):
        self._net()
        self.token = "T1" if self.token is None else self.token + "'"

    def renew_token(self):
        self.get_token()
        return "client_credentials"

    def token_age_fraction(self):
        return self.age_fraction if self.token else 1.0

    def load_home(self):
        self._net()
        self.home_id = "home-1"
        self.devices = {d: {"deviceId": d, "type": t, "token": "x",
                            "name": self.name(d)} for d, t in self._all}

    def find_hub(self, hub_id=""):
        hubs = [d for d, t in self._all if t == "Hub"]
        return (hubs[0], "Hub") if hubs else (None, None)

    def name(self, device_id):
        return self.names.get(device_id, device_id.replace("-", " ").title())

    # ---- devices ---------------------------------------------------------------

    def get_state(self, device_id):
        self._net()
        self.reads.append(device_id)
        if device_id in self.failing:
            raise YoLinkError(self.failing[device_id])
        kind = self.devices[device_id]["type"]
        data = {}
        if device_id in self.online:
            data["online"] = self.online[device_id]
        if kind == "DoorSensor":
            local = self.report_at.get(device_id) or (self.clock() - dt.timedelta(minutes=10))
            stamp = local.astimezone(timezone.utc)
            data["state"] = {"state": self.door[device_id],
                             "battery": self.battery[device_id]}
            data["reportAt"] = stamp.isoformat().replace("+00:00", "Z")
        return data

    def last_report(self, device_id, hours_ago):
        """The sensor last reported this long ago, and hasn't since."""
        self.report_at[device_id] = self.clock() - dt.timedelta(hours=hours_ago)

    def siren_alarm(self, siren_id):
        self._net()
        if siren_id in self.failing:
            raise YoLinkError(self.failing[siren_id])
        self.siren_calls.append(siren_id)

    def siren_duration(self, siren_id):
        self._net()
        if siren_id in self.failing:
            raise YoLinkError(self.failing[siren_id])
        return self.siren_duration_s.get(siren_id)


class FakeBroker:
    """Stands in for MqttLink: records the connections the controller opens.
    The test decides when one comes up or drops, through the event queue."""

    def __init__(self):
        self.opened = []

    def __call__(self, gen, cfg, token, home_id, events):
        link = FakeLink(gen, token, events)
        self.opened.append(link)
        return link

    @property
    def last(self):
        return self.opened[-1] if self.opened else None


class FakeLink:
    def __init__(self, gen, token, events):
        self.gen, self.token, self.events = gen, token, events
        self.started = time.monotonic()   # the test's clock (patched)
        self.closed = False

    def close(self):
        self.closed = True


class FakeDisplay:
    def __init__(self):
        self.mode = None
        self.switch_led = None

    def show(self, what):
        self.mode = what

    def show_switch(self, on):
        self.switch_led = on


class FakeNotifier:
    def __init__(self):
        self.sent = []               # (title, message, urgent)

    def send(self, title, message, urgent=True):
        self.sent.append((title, message, urgent))


class FakeOutbox:
    def __init__(self):
        self.sent = []

    def send(self, fn, what):
        self.sent.append((fn, what))

    def urls(self):
        """Run every queued push and return the URLs it would have fetched."""
        got = []
        with patch("requests.get") as get:
            get.side_effect = lambda url, timeout: (got.append(url), _Ok())[1]
            for fn, _ in self.sent:
                fn()
        return got


class _Ok:
    def raise_for_status(self):
        pass


class System:
    """A running controller with fakes at its edges and clocks you move."""

    def __init__(self, cfg=None, groups=None, yl=None,
                 wall=dt.datetime(2026, 12, 11, 12, 0), connect=True, settle=True,
                 **cfg_changes):
        self.cfg = cfg or config()
        if cfg is None:
            # The example config: one group, "entry", with door sensor-1, set up as
            # the suites usually want it (ENTRY_SETTINGS, both kinds of button), and
            # no daily sensor check.
            settings = dict(ENTRY_SETTINGS)
            for key in ENTRY_SETTINGS:
                if key in cfg_changes:
                    settings[key] = cfg_changes.pop(key)
            self.cfg["sensor_check_time"] = None
            self.cfg["groups"] = [_entry(g, settings) for g in self.cfg["groups"]]
        if cfg is None or groups is not None:
            # A porch button for the groups that list it (a config given as
            # text defines its own buttons).
            minutes = cfg_changes.pop("porch_minutes", PORCH_MINUTES)
            self.cfg["outside_buttons"] = [{"name": PORCH, "uniq": "AA:BB", "device_name": "",
                                            "debounce_s": 3, "bypass_minutes": minutes}]
        self.cfg.update(cfg_changes)
        self.wall, self.mono = wall, 1000.0
        defined = groups or self.cfg["groups"]
        sensors = [s for g in defined for s in g.sensors]
        sirens = list(dict.fromkeys(g.siren_id for g in defined))
        self.yl = yl or FakeYoLink(sensors=sensors, sirens=sirens)
        self.yl.clock = lambda: self.wall
        self.broker, self.display = FakeBroker(), FakeDisplay()
        self.notifier, self.outbox = FakeNotifier(), FakeOutbox()
        self.health_notifier = FakeNotifier()   # the maintainer's channel
        self.events = EventQueue()
        from door_alert import Controller
        with self._clock():
            self.ctl = Controller(self.cfg, self.yl, self.display, self.events, self.notifier,
                                  self.outbox, now=lambda: self.wall, groups=groups,
                                  transport=self.broker, health_notifier=self.health_notifier)
        self.ctl.start()
        self.step()
        if connect:
            self.link_up()
        if settle:
            self.settle()         # the startup sensor check
            self.yl.reads.clear()

    # ---- clocks ----------------------------------------------------------------

    def _clock(self):
        return patch("time.monotonic", side_effect=lambda: self.mono)

    def step(self, seconds=0, wall=None):
        """Advance both clocks (or jump the wall clock to `wall`), then let the
        controller run until its queue is empty."""
        self.mono += seconds
        self.wall = wall if wall is not None else self.wall + dt.timedelta(seconds=seconds)
        with self._clock():
            self.ctl.step()
            while not self.events.empty():
                self.ctl.step()

    def at(self, wall):
        """Jump the wall clock (and the monotonic clock by the same amount)."""
        self.step(max(0.0, (wall - self.wall).total_seconds()), wall)

    def settle(self, steps=50):
        """Let queued slow work (sensor sweeps, one call per step) finish."""
        for _ in range(steps):
            if not self.ctl.sensor_check.busy:
                return
            self.step()

    # ---- inputs ------------------------------------------------------------------

    def put(self, *ev):
        with self._clock():
            self.events.put(ev)
        self.step()

    def press(self, source="gpio"):
        self.put("button", source, None)

    def press_outside(self, source="keypress", button=PORCH):
        self.put("outside_button", source, button)

    def switch(self, armed):
        self.put("switch", armed, None)

    def report(self, device="sensor-1", state="open", event="DoorSensor.Alert", gen=None,
               battery=None):
        data = {"state": state}
        if battery is not None:
            data["battery"] = battery
        gen = self.broker.last.gen if gen is None else gen
        self.put("report", gen, {"deviceId": device, "event": event, "data": data})

    def link_up(self):
        """The connection the controller is waiting for comes up."""
        if self.broker.last is not None and not self.broker.last.closed:
            self.put("mqtt_up", self.broker.last.gen, None)

    def link_lost(self, why="disconnected: 7"):
        self.put("mqtt_down", self.broker.last.gen, why)

    # ---- outputs -----------------------------------------------------------------

    def mode(self, group="entry"):
        return self.ctl.status()[group]

    @property
    def link_open(self):
        """True while an MQTT connection is open (up or connecting)."""
        return any(not l.closed for l in self.broker.opened)

    def sirens(self):
        return len(self.yl.siren_calls)

    def alarms(self):
        """Messages sent on the alarm channels."""
        return [m for _, m, _ in self.notifier.sent]

    def pushes(self, title_part=""):
        """Messages on the maintainer's health channel (sensor check)."""
        return [(t, m, u) for t, m, u in self.health_notifier.sent if title_part in t]
