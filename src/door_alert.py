#!/usr/bin/env python3
"""door_alert.py - night-time door alert for YoLink door sensors and a siren.

Doors are organized into monitor groups (groups.py). Each group has its own
schedule and bypass rules, and every door in it shares them. Groups come from
[group.NAME] sections; one door is a group with one sensor.

Modes, per group (one at a time):
    STANDBY  inside the group's do-not-disturb window. Nothing happens.
    ARMED    outside DND. A door-open event sounds the siren.
    BYPASS   a bypass input was pressed while armed. Door events are ignored
             until the inside button is pressed again, the bypass timer
             expires, or DND begins. The outside (Bluetooth) button only ever
             disarms: it starts a bypass or tops one up; it never re-arms.
             Early bypass: a press inside DND whose timed bypass would outlast
             DND starts it at once; only the rest is left after DND ends.

The ARMED/AUTO switch, at ARMED, makes every group that accepts manual arming
behave as if it were outside DND. Bypass works the same either way.

The DND schedule overrides everything except the switch and an early bypass.
While any group needs it (outside DND, or in pre-flight shortly before DND
ends), one shared MQTT connection to YoLink's cloud is kept up, with token
renewal (connect-before-disconnect), and each group's doors are checked over
HTTP after arming, after every (re)connect and periodically. A door already
open when its group arms sounds the siren.

LEDs: yellow = standby, red = armed, green = bypass, for the master group
      (the one group the inside button acts on);
      red/yellow alternating = a group is armed or bypassed and the link is down;
      slow yellow blink at startup = waiting for the clock to sync.
      The switch LED shows what the software reads from the switch.

Sensor health: hub and siren every health interval; each door sensor from its
MQTT reports and state checks; a sensor sweep daily at [sensor_check] time, at
each pre-flight and once after a start. Faults are pushed until fixed.

Structure (who owns what):
    policy.GroupPolicy    decides; pure: no I/O, no clocks, returns actions
    groups.py             which doors form a group, and the group's capabilities
    link_manager          the shared MQTT link: connect, renew, retry
    session               YoLink API readiness: token, home, devices, hub
    sensor_manager        current-state reconciliation
    sensor_health         per-device health records; sensor sweeps and pushes
    alarm_handler         siren calls, per-siren suppression, alarm messages
    monitoring            health checks and their publication (Kuma)
    Controller (here)     the one event loop: routes events to groups and
                          carries out the actions their policies return

Everything that happens elsewhere (button thread, paho's network thread) only
posts to one event queue. The main loop is the only code that changes state.

Usage:  python3 door_alert.py [-c config.ini]
        python3 door_alert.py --test-sensors [--notify]   sensor report, then exit
"""

import argparse
import logging
import queue
import signal
import sys
import time
from datetime import datetime

import requests
from yolink_client import YoLink
from config import ConfigError, load_config
from events import (ButtonPressed, SensorReport, SwitchChanged, LinkUp, LinkDown, Stop,
                    INSIDE_BUTTON, INSIDE, from_wire,
                    SoundSiren, Reconcile, CancelReconcile, WantLink, ReleaseLink,
                    CheckSensors)
from policy import STANDBY, ARMED, BYPASS
from groups import build_groups, master_group
from outputs import Display
from inputs import InsideButton, OutsideButton, ArmSwitch
from link_manager import LinkManager, MqttLink
from session import YoLinkSession
from sensor_manager import Reconciler
from sensor_health import DeviceHealth, SensorCheck, DailyAt, DOOR, HUB, SIREN
from alarm_handler import AlarmExecutor
from monitoring import Monitor
from notification_policy import NotificationPolicy
from notification import Outbox, Notifier, HealthNotifier, HealthPublisher, kuma_url
from runtime import sd_notify, startup_message, ntp_synced, EventQueue


# Pin numbers: inputs in inputs.py, LEDs in outputs.py.
TICK_S = 0.25
WATCHDOG_PING_S = 10

log = logging.getLogger("door_alert")


class Controller:
    """Coordinator: owns the event loop, routes events to monitor groups and
    carries out the actions their policies return. Holds no policy itself.

    Driven entirely from outside: events on the queue (step/handle), the
    clocks (`now` for the wall clock, time.monotonic), and the injected
    YoLink client, MQTT transport, display and notifier. Observed through
    those, plus status()."""

    def __init__(self, cfg, yl, display, events, notifier, outbox, now=datetime.now,
                 groups=None, transport=None, pollers=(), startup_note=None,
                 health_notifier=None):
        self.cfg, self.yl, self.display, self.events = cfg, yl, display, events
        self.outbox = outbox
        self.now = now  # wall clock, injectable for testing
        self.pollers = list(pollers)      # inputs read from the main loop (the switch)
        self.stopping = False
        self.next_wd = 0.0
        self.switch_armed = False

        self.groups = build_groups(cfg, groups)
        self.master = master_group(self.groups)
        # Each outside button's bypass time (one button, one time).
        self.outside_minutes = {b["name"]: b["bypass_minutes"]
                                for b in cfg.get("outside_buttons", [])}
        self.notification_policy = NotificationPolicy.from_config(cfg)
        self.health_publisher = (HealthPublisher(cfg, outbox, self.notification_policy)
                                 if outbox else None)
        self.session = YoLinkSession(cfg, yl, self._required_devices)
        self.links = LinkManager(cfg, events, yl, ensure=self.ensure_api,
                                 on_auth_failure=self._auth_failed, transport=transport)
        self.health = DeviceHealth(cfg, yl, now)
        for g in self.groups:
            for s in g.config.sensors:
                self.health.track(s, DOOR)
            self.health.track(g.config.siren_id, SIREN)
        self.reconciler = Reconciler(cfg, self.health.read)
        self.alarm = AlarmExecutor(yl, notifier, now)
        # Sensor-check results go to the maintainer, never the caregiver's alarm channels.
        self.sensor_check = SensorCheck(self.health, self.ensure_api, health_notifier,
                                        self._sweep_devices)
        self.daily_check = DailyAt(cfg["sensor_check_time"], now())
        self.monitor = Monitor(cfg, self.session, self.links, self.health, self.groups,
                               self.health_publisher, ensure=self.ensure_api, now=now,
                               startup_note=startup_note, mode_text=self.mode_text,
                               events=events)

    # ---- what the system looks like from outside ------------------------------

    def status(self):
        """{group name: mode}."""
        return {g.name: g.state.mode for g in self.groups}

    def mode_text(self):
        """For Kuma: "ARMED" with one group, "entry ARMED, perimeter STANDBY" with several."""
        if len(self.groups) == 1:
            return str(self.groups[0].state.mode)
        return ", ".join(f"{g.name} {g.state.mode}" for g in self.groups)

    def display_mode(self):
        """The LEDs show the master group: the one the inside button acts on.
        FAIL if any group is armed or bypassed and the link is down (the link
        is shared; not for a pre-flight in standby: Kuma reports that)."""
        if self.links.link is None and any(g.state.mode != STANDBY for g in self.groups):
            return "FAIL"
        return self.master.state.mode or STANDBY

    # ---- helpers ---------------------------------------------------------------

    def _required_devices(self):
        devs = []
        for g in self.groups:
            devs += [*g.config.sensors, g.config.siren_id]
        return list(dict.fromkeys(devs))

    def _sweep_devices(self, group_name):
        """Devices a sensor sweep reads: the hub, the siren(s), then the sensors
        of one group (pre-flight) or of every group."""
        self.health.track(self.session.hub_id, HUB)
        groups = [g for g in self.groups if group_name in (None, g.name)]
        sirens = [g.config.siren_id for g in groups]
        sensors = [s for g in groups for s in g.config.sensors]
        hub = [self.session.hub_id] if self.session.hub_id else []
        return list(dict.fromkeys(hub + sirens + sensors))

    def _group_for(self, device_id):
        return next((g for g in self.groups if device_id in g.config.sensors), None)

    def _link_needed(self):
        return any(g.policy.needs_link(g.state) for g in self.groups)

    # ---- main loop -------------------------------------------------------------

    def start(self):
        """Once, before the first step: the startup sensor check (no push; it
        feeds the health status)."""
        self.sensor_check.request(None, "startup", notify=False)

    def run(self):
        sd_notify("READY=1")
        self.start()
        while not self.stopping:
            self.step(TICK_S)
        self.teardown()

    def step(self, timeout=0):
        """One pass of the loop: handle at most one event, then tick and render."""
        try:
            ev = self.events.get(timeout=timeout) if timeout else self.events.get_nowait()
        except queue.Empty:
            ev = None
        if ev is not None:
            self.handle(ev)
        self.tick()
        self.render()
        now = time.monotonic()
        if now >= self.next_wd:
            sd_notify("WATCHDOG=1")
            self.next_wd = now + WATCHDOG_PING_S

    def tick(self):
        for p in self.pollers:
            p.poll()
        mono = time.monotonic()
        wall = self.now()
        for g in self.groups:
            self._apply(g, g.policy.schedule_step(g.state, wall, self.switch_armed), mono)
            self._apply(g, g.policy.bypass_step(g.state, mono), mono)
            self._apply(g, g.policy.preflight_step(g.state, wall), mono)
        if self._link_needed():
            self.links.service(mono)
            if self.links.link:
                for g in self.groups:
                    if self.reconciler.is_due(g.name, mono):
                        self.reconcile(mono, g)
        if self.daily_check.due(wall):
            self.sensor_check.request(None, "daily", notify=self.cfg["sensor_check_notify"])
        if self.sensor_check.busy and self.events.empty():
            self.sensor_check.step(mono)  # one HTTP call, only when nothing is waiting
        self.monitor.service(mono)

    def render(self):
        if self.display is None:
            return
        self.display.show(self.display_mode())
        self.display.show_switch(self.switch_armed)

    def handle(self, ev):
        """Single entry point: queued tuple -> typed event -> handler."""
        e = from_wire(ev)
        mono = time.monotonic()
        if isinstance(e, ButtonPressed):
            self.on_button(e, mono)
        elif isinstance(e, SwitchChanged):
            self.switch_armed = e.armed
        elif isinstance(e, SensorReport):
            self.on_report(e, mono)
        elif isinstance(e, LinkUp):
            self.on_link_up(e.gen, mono)
        elif isinstance(e, LinkDown):
            self.links.on_down(e.gen, e.why)
        elif isinstance(e, Stop):
            self.stopping = True

    # ---- carrying out policy decisions -----------------------------------------

    def _apply(self, group, actions, mono):
        for a in actions:
            if isinstance(a, SoundSiren):
                self.alarm.sound(group.config.siren_id, a.device_id, a.how, a.detail)
            elif isinstance(a, Reconcile):
                self.reconciler.request(group.name, mono)
            elif isinstance(a, CancelReconcile):
                self.reconciler.cancel(group.name)
            elif isinstance(a, WantLink):
                self.links.want(mono)
            elif isinstance(a, ReleaseLink):
                if not self._link_needed():
                    self.links.release()
            elif isinstance(a, CheckSensors):
                self.sensor_check.request(group.name, a.reason,
                                          notify=self.cfg["sensor_check_notify"])

    # ---- inputs, sensors, link ---------------------------------------------------

    def on_button(self, e, mono):
        wall = self.now()
        for g in self.groups:
            if not g.policy.bypassable_by(e.input):
                continue
            if e.kind == INSIDE:
                acts = g.policy.inside_button(g.state, e.source, wall, mono)
            else:
                acts = g.policy.outside_button(g.state, e.source, wall, mono,
                                               self.outside_minutes[e.input])
            self._apply(g, acts, mono)

    def on_report(self, r, mono):
        if r.gen not in self.links.live_gens():
            return
        g = self._group_for(r.device_id)
        if g is None:
            return
        self.health.heard(r.device_id, mono, r.battery)
        log.info("door: %s state=%s", r.event, r.state)
        self._apply(g, g.policy.door_report(g.state, r), mono)

    def reconcile(self, mono, group):
        """Check a group's doors' current state."""
        for device_id, state in self.reconciler.run(group.config, mono):
            self._apply(group, group.policy.door_observed(group.state, device_id, state), mono)

    def on_link_up(self, gen, mono):
        note = "" if any(g.state.mode != STANDBY for g in self.groups) else " (pre-flight OK)"
        if self.links.on_up(gen, note):
            # Anything could have happened while we weren't listening.
            for g in self.groups:
                self.reconciler.request(g.name, mono)

    def _auth_failed(self):
        self.session.force_new_token = True

    def teardown(self):
        self.links.teardown()

    def ensure_api(self, why):
        """API usable (token, home, devices, hub)? Also reads siren durations,
        which is never fatal: a dead siren must not stop the doors being watched."""
        if not self.session.ensure(why):
            return False
        self.health.track(self.session.hub_id, HUB)
        for siren_id in dict.fromkeys(g.config.siren_id for g in self.groups):
            self.alarm.ensure_duration(siren_id)
        return True


# ===========================================================================
# main
# ===========================================================================

def test_notify(cfg):
    """Send one test alarm through every enabled channel; report each one."""
    n = Notifier(cfg)
    if not n.enabled:
        print("no alarm channel is enabled ([notify.pushover], [notify.ntfy], [notify.sms])")
        return False
    print(f"sending a test alarm via: {n.describe()}")
    n.send("Door alert: TEST",
           f"Test message from the door alert, {datetime.now():%H:%M}. No action needed.",
           urgent=False)
    results = n.wait(60)
    for name, err in results.items():
        print(f"  {name:<9} {'OK' if err is None else 'FAILED: ' + err}")
    return all(err is None for err in results.values())


def test_health(cfg):
    """Run the health check once and push the result, marked TEST."""
    if not cfg["hb_enabled"]:
        print("[heartbeat] enabled = false: nothing to test")
        return False
    yl = YoLink(cfg["uaid"], cfg["secret"], cfg["api_url"])
    # No MQTT link in a one-off check, and none is judged: the link was never wanted.
    ctl = Controller(cfg, yl, display=None, events=queue.Queue(), notifier=None,
                     outbox=None)
    t0 = time.monotonic()
    problems = ctl.monitor.health_problems(t0)
    ping_ms = int((time.monotonic() - t0) * 1000)
    print("health:", "OK" if not problems else "; ".join(problems))
    url, t = cfg["hb_url"], cfg["hb_timeout_s"]
    try:
        if cfg["hb_mode"] == "kuma":
            msg = "TEST: " + ("; ".join(problems) if problems else "OK")
            r = requests.get(kuma_url(url, "down" if problems else "up", msg[:250], ping_ms),
                             timeout=t)
        elif problems:
            print("mode = ping: not pinging, because the check found problems")
            return False
        else:
            r = requests.get(url, timeout=t)
        r.raise_for_status()
        print(f"push: OK (HTTP {r.status_code}) {r.text.strip()[:80]}")
    except requests.RequestException as e:
        print(f"push: FAILED: {e}")
        return False
    return not problems


def test_sensors(cfg, notify, yl=None, out=print):
    """One sensor sweep now: print every device's state, push the report if asked.
    HTTP only (no MQTT, no GPIO), so it can run while the service is running.
    True if every device is healthy."""
    yl = yl or YoLink(cfg["uaid"], cfg["secret"], cfg["api_url"])
    notifier = HealthNotifier(cfg) if notify else None
    ctl = Controller(cfg, yl, display=None, events=queue.Queue(), notifier=None,
                     outbox=None)
    mono = time.monotonic()
    sweep = ctl.sensor_check.run_now(None, "on demand", notify=False, mono=mono)
    faults = ctl.sensor_check.faults(sweep, mono)
    if sweep.failure:
        lines = [f"sensor check couldn't run: {sweep.failure}"]
    else:
        lines = []
        for g in ctl.groups:
            lines.append(f"group {g.name}: {', '.join(ctl.yl.name(s) for s in g.config.sensors)}")
        lines += ["  " + ctl.health.describe(d, mono) for d in sweep.devices]
    lines.append("result: " + ("OK" if not faults else
                               f"{sum(len(f) for f in faults.values())} fault(s)"))
    for line in lines:
        out(line)
    if notifier is not None:
        if not notifier.enabled:
            out("--notify: [notify.health] has no channel turned on")
            return False
        notifier.send("Door alert: sensor report", "\n".join(lines), urgent=False)
        for name, err in notifier.wait(60).items():
            out(f"  push {name:<9} {'OK' if err is None else 'FAILED: ' + err}")
    return not faults


def main():
    ap = argparse.ArgumentParser(description="YoLink night-time door alert controller")
    ap.add_argument("-c", "--config", default="config.ini")
    ap.add_argument("--test-notify", action="store_true",
                    help="send a test alarm through every enabled [notify.*] channel and exit")
    ap.add_argument("--test-health", action="store_true",
                    help="run the health check once, push it to [heartbeat] url, and exit")
    ap.add_argument("--test-sensors", action="store_true",
                    help="check every sensor, the hub and the siren now, print the report, "
                         "and exit (nonzero on any fault)")
    ap.add_argument("--notify", action="store_true",
                    help="with --test-sensors: also push the report to [notify.health]")
    args = ap.parse_args()
    if args.notify and not args.test_sensors:
        ap.error("--notify only goes with --test-sensors")

    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        sys.exit(f"config error: {e}")

    logging.basicConfig(level=getattr(logging, cfg["log_level"], logging.INFO),
                        format="%(asctime)s %(levelname)-7s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    if args.test_notify or args.test_health or args.test_sensors:
        # No GPIO here, so these can run while the service is running.
        ok = True
        if args.test_notify:
            ok &= test_notify(cfg)
        if args.test_health:
            ok &= test_health(cfg)
        if args.test_sensors:
            ok &= test_sensors(cfg, args.notify)
        sys.exit(0 if ok else 1)
    if not cfg["hb_enabled"]:
        log.warning("[heartbeat] is off: equipment, link and pre-flight failures "
                    "are only logged, not reported anywhere")

    events = EventQueue()

    def on_signal(*_):
        events.put(("stop", None, None))
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    sw = cfg["arm_switch"]
    display = Display(switch_led=sw["enabled"])
    inside = InsideButton(events)
    outside = [OutsideButton(events, spec) for spec in cfg["outside_buttons"]]
    switch = ArmSwitch(events) if sw["enabled"] else None

    outbox = Outbox()
    notifier = Notifier(cfg)
    health_notifier = HealthNotifier(cfg)
    yl = YoLink(cfg["uaid"], cfg["secret"], cfg["api_url"])
    ctl = Controller(cfg, yl, display, events, notifier, outbox,
                     health_notifier=health_notifier,
                     pollers=[switch] if switch else [], startup_note=startup_message())
    ctl.monitor.outside = outside
    for g in ctl.groups:
        log.info("group %s: %d door(s), %s, bypass by %s%s", g.name, len(g.config.sensors),
                 g.config.schedule.describe(),
                 ", ".join(sorted(g.config.bypass_inputs)) or "nothing",
                 ", armed by the switch" if g.config.manual_arm else "")
    check_at = cfg["sensor_check_time"]
    log.info("starting: alarm notify: %s, health notify: %s, status push: %s, "
             "daily sensor check: %s",
             notifier.describe(), health_notifier.describe(),
             cfg["hb_mode"] if cfg["hb_enabled"] else "off",
             f"{check_at // 60:02d}:{check_at % 60:02d}" if check_at is not None else "off")

    try:
        if cfg["require_ntp"] and not ntp_synced():
            log.info("waiting for the clock to sync before using the schedule")
            display.show("SYNC")
            waited = 0
            while not ntp_synced():
                try:
                    if events.get(timeout=5)[0] == "stop":
                        return
                except queue.Empty:
                    pass
                waited += 5
                sd_notify("WATCHDOG=1")
                if waited % 60 == 0:
                    log.info("still waiting for clock sync (%d s)", waited)
            log.info("clock synced")
            # Started before the clock was right: the daily check's "already
            # done today" was judged on the wrong time.
            ctl.daily_check = DailyAt(check_at, ctl.now())
        if switch:
            switch.poll()     # the switch position is known before the first tick
        ctl.run()
    finally:
        ctl.teardown()
        if switch:
            switch.close()
        for b in outside:
            b.close()
        inside.close()
        display.close()
        log.info("stopped")


if __name__ == "__main__":
    main()
