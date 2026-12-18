"""Sensor health: what is known about each device, and the sensor sweep.

DeviceHealth keeps, per device (door sensors, the hub, the siren), what the
last read and the last MQTT report said: online, battery, when the sensor last
reported, and any read error. It never decides anything about alarms.

Door sensors are LoRa devices that sleep; getState returns the hub's cached
copy, so `reportAt` (when the sensor last reported) is the real liveness
signal. The sensor reports at least every 4 hours.

  * At night, while the link is up, MQTT reports and the periodic state check
    (reconcile) keep it current, and silence is judged continuously.
  * Between sweeps with the link down, nothing is listening, so silence is not
    judged; the last read's findings stand until the next read, or until an
    MQTT report from that sensor clears them.

SensorCheck runs sweeps: one getState per device, chopped into one-call steps
that only run when the event queue is empty. Sweeps run daily at
[sensor_check] time, at each group's pre-flight, once after a start, and on
demand (door_alert.py --test-sensors). Pushes go to the maintainer's health
channel ([notify.health]), never to the caregiver's alarm channels:

  * only on problems;
  * a fault still present is pushed at every daily check and pre-flight, until
    it is fixed (nag until fixed);
  * the first clean check after a pushed fault pushes once that it is resolved;
  * the check failing to run is a problem.
"""
import logging
from datetime import datetime, timezone

import requests

from yolink_client import YoLinkError

log = logging.getLogger("door_alert")
DOOR, HUB, SIREN = "door sensor", "hub", "siren"
CHECK = "__check__"     # pseudo-device: the sweep itself
PUSH_TITLE = "Door alert: sensor check"


def report_age_s(stamp, now):
    """Seconds from an ISO-8601 timestamp (YoLink's reportAt, UTC) to `now`
    (a local wall-clock datetime, naive as datetime.now() gives it), or None."""
    if not stamp:
        return None
    try:
        t = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return max(0.0, (now.astimezone(timezone.utc) - t).total_seconds())


class Record:
    def __init__(self, kind):
        self.kind = kind
        self.online = None          # None = not reported
        self.battery = None         # 0-4
        self.read_report = None     # monotonic: when the last read says it reported
        self.heard = None           # monotonic: its last MQTT report
        self.silent_at_read = False # the last read found it silent
        self.error = None           # the last read failed: why
        self.unknown_state = None   # the last read's door state, if not open/closed
        self.read_ok = False        # at least one successful read
        self.pushed = False         # a fault was pushed and not yet resolved

    @property
    def last_report(self):
        known = [t for t in (self.read_report, self.heard) if t is not None]
        return max(known) if known else None


class DeviceHealth:
    def __init__(self, cfg, yl, now=datetime.now):
        self.yl = yl
        self.now = now               # wall clock, for reportAt ages
        self.silent_max_s = cfg["silent_max_min"] * 60
        self.battery_low = cfg["battery_low"]
        self.records = {}           # device_id -> Record

    def track(self, device_id, kind):
        if device_id and device_id not in self.records:
            self.records[device_id] = Record(kind)

    def name(self, device_id):
        return self.yl.name(device_id)

    # ---- observations --------------------------------------------------------

    def read(self, device_id, mono):
        """One getState call. Returns the data. A device-level error is recorded
        and re-raised; a network error is re-raised without blaming the device."""
        rec = self.records[device_id]
        try:
            data = self.yl.get_state(device_id)
        except (YoLinkError, ValueError) as e:
            rec.error = str(e)
            raise
        rec.error, rec.read_ok = None, True
        if "online" in data:
            rec.online = bool(data["online"])
        state = data.get("state") if isinstance(data.get("state"), dict) else {}
        if rec.kind == DOOR:
            door = state.get("state")
            rec.unknown_state = None if door in ("open", "closed") else str(door)
            battery = state.get("battery")
            try:
                rec.battery = int(battery) if battery is not None else rec.battery
            except (TypeError, ValueError):
                pass
            age = report_age_s(data.get("reportAt") or state.get("reportAt"), self.now())
            if age is not None:
                rec.read_report = mono - age      # the hub's word replaces the last read's
            rec.silent_at_read = self._silent(rec, mono)
        return data

    def heard(self, device_id, mono, battery=None):
        """An MQTT report from the device: it is alive."""
        rec = self.records.get(device_id)
        if rec is None:
            return
        rec.heard, rec.silent_at_read, rec.online = mono, False, True
        if battery is not None:
            rec.battery = battery

    # ---- judgement -----------------------------------------------------------

    def _silent(self, rec, mono):
        return bool(self.silent_max_s and rec.last_report is not None
                    and mono - rec.last_report > self.silent_max_s)

    def faults(self, device_id, mono, listening=False):
        """Problems with one device, worded for people (Kuma and pushes)."""
        rec, name = self.records[device_id], self.name(device_id)
        if rec.error:
            return [f"{name}: can't read its state ({rec.error[:80]})"]
        out = []
        if rec.online is False:
            out.append(f"{name} offline")
        if rec.kind == DOOR:
            if rec.unknown_state is not None:
                out.append(f"{name} state unknown ({rec.unknown_state})")
            silent = self._silent(rec, mono) if listening else rec.silent_at_read
            if silent:
                out.append(f"{name} silent {(mono - rec.last_report) / 3600:.1f} h")
            if self.battery_low and rec.battery is not None and rec.battery <= self.battery_low:
                out.append(f"{name} battery low ({rec.battery}/4)")
        return out

    def describe(self, device_id, mono):
        """One line for the full report (--test-sensors)."""
        rec, name = self.records[device_id], self.name(device_id)
        faults = self.faults(device_id, mono)
        parts = []
        if rec.kind == DOOR:
            if rec.battery is not None:
                parts.append(f"battery {rec.battery}/4")
            if rec.last_report is not None:
                parts.append(f"last report {(mono - rec.last_report) / 60:.0f} min ago")
            else:
                parts.append("last report unknown")
        elif rec.online is None and rec.read_ok:
            parts.append("answers; it has no online status")
        verdict = "FAULT: " + "; ".join(faults) if faults else "OK"
        return f"{rec.kind:<11} {name}: {verdict}" + (f" ({', '.join(parts)})" if parts else "")

    def resolved_text(self, device_id):
        rec, name = self.records[device_id], self.name(device_id)
        if device_id == CHECK:
            return "sensor check is running again"
        if rec.kind == DOOR and rec.battery is not None:
            return f"{name}: OK again, battery {rec.battery}/4"
        return f"{name}: OK again"


class DailyAt:
    """Due once a day at a wall-clock time. Starting after today's time counts
    as done for today (the startup sweep covers it, without a push)."""

    def __init__(self, minute_of_day, now):
        self.at = minute_of_day
        self.done_on = now.date() if self._past(now) else None

    def _past(self, wall):
        return self.at is not None and wall.hour * 60 + wall.minute >= self.at

    def due(self, wall):
        if self.at is None or self.done_on == wall.date() or not self._past(wall):
            return False
        self.done_on = wall.date()
        return True


class Sweep:
    def __init__(self, group, reason, notify):
        self.groups = {group}            # None = every group
        self.reason, self.notify = reason, notify
        self.devices, self.pending = [], []
        self.started = False
        self.failure = None


class SensorCheck:
    """Queues and runs sweeps, one HTTP call per step, and pushes the results."""

    def __init__(self, health, ensure, notifier, devices_for):
        self.health = health
        self.ensure = ensure             # callable(why) -> bool: API usable
        self.notifier = notifier
        self.devices_for = devices_for   # callable(group_name|None) -> device ids
        self.queue = []
        health.records.setdefault(CHECK, Record("check"))

    def request(self, group, reason, notify):
        for s in self.queue:             # merge into a sweep that hasn't started
            if not s.started:
                s.groups.add(group)
                s.notify |= notify
                if reason not in s.reason:
                    s.reason = f"{s.reason}, {reason}"
                return
        self.queue.append(Sweep(group, reason, notify))

    @property
    def busy(self):
        return bool(self.queue)

    def step(self, mono):
        """Do one unit of work (API check, or one device read). Returns the
        finished Sweep when the last step completes, else None."""
        if not self.queue:
            return None
        s = self.queue[0]
        if not s.started:
            s.started = True
            if not self.ensure(f"sensor check ({s.reason})"):
                s.failure = "YoLink API unreachable"
                return self._finish(mono)
            # The device list is worked out now: the hub is known once the API is.
            groups = [None] if None in s.groups else sorted(s.groups)
            s.devices = list(dict.fromkeys(d for g in groups for d in self.devices_for(g)))
            s.pending = list(s.devices)
            log.info("sensor check (%s): %d devices", s.reason, len(s.devices))
            return None if s.pending else self._finish(mono)
        dev = s.pending.pop(0)
        try:
            self.health.read(dev, mono)
        except requests.RequestException as e:
            s.failure = f"YoLink API unreachable: {type(e).__name__}"
            return self._finish(mono)
        except (YoLinkError, ValueError):
            pass                         # recorded against the device
        return self._finish(mono) if not s.pending else None

    def run_now(self, group, reason, notify, mono):
        """Run a whole sweep synchronously (the --test-sensors command)."""
        self.queue.insert(0, Sweep(group, reason, notify))
        while True:
            done = self.step(mono)
            if done is not None:
                return done

    # ---- results -------------------------------------------------------------

    def faults(self, sweep, mono):
        if sweep.failure:
            return {CHECK: [f"sensor check couldn't run: {sweep.failure}"]}
        found = {d: self.health.faults(d, mono) for d in sweep.devices}
        return {d: f for d, f in found.items() if f}

    def _finish(self, mono):
        s = self.queue.pop(0)
        faults = self.faults(s, mono)
        if faults:
            log.warning("sensor check (%s): %s", s.reason,
                        "; ".join(p for ps in faults.values() for p in ps))
        else:
            log.info("sensor check (%s): all %d devices OK", s.reason, len(s.devices))
        if s.notify:
            self._push(s, faults)
        return s

    def _push(self, sweep, faults):
        if self.notifier is None or not getattr(self.notifier, "enabled", True):
            return                       # no health channel: Kuma and the log only
        recs = self.health.records
        if faults:
            self.notifier.send(PUSH_TITLE, "; ".join(p for ps in faults.values() for p in ps),
                               urgent=False)
            for d in faults:
                recs[d].pushed = True
        if sweep.failure:
            return                       # nothing was checked: nothing resolved
        fixed = [d for d in [CHECK, *sweep.devices] if recs[d].pushed and d not in faults]
        if fixed:
            self.notifier.send(PUSH_TITLE,
                               "; ".join(self.health.resolved_text(d) for d in fixed),
                               urgent=False)
            for d in fixed:
                recs[d].pushed = False
