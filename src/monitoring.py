"""Health assessment and its periodic publication (Uptime Kuma / ping).

Every interval: two HTTP calls (hub and siren) plus what is already known about
each door sensor (DeviceHealth: MQTT reports, state checks and sweeps). The
cost per check doesn't grow with the number of doors. Decides nothing about
alarms. Problems are listed in a fixed order so Kuma messages stay stable.
"""
import logging
import time

import requests

from policy import STANDBY
from yolink_client import YoLinkError

log = logging.getLogger("door_alert")
LINK_GRACE_S = 120
QUEUE_WAIT_WARN_S = 2.0


class Monitor:
    def __init__(self, cfg, session, links, health, groups, publisher, ensure, now,
                 startup_note, mode_text, events=None):
        self.cfg, self.session, self.links, self.health = cfg, session, links, health
        self.groups, self.publisher = groups, publisher
        self.ensure = ensure             # callable(why) -> bool: API usable
        self.now = now
        self.startup_note = startup_note  # rides on the first health push
        self.mode_text = mode_text        # callable() -> e.g. "ARMED"
        self.events = events              # runtime.EventQueue, for its wait times
        self.outside = []                # OutsideButton objects, set by main()
        self.next_heartbeat = 0.0
        self.last_problems = None

    def _sirens(self):
        return list(dict.fromkeys(g.config.siren_id for g in self.groups))

    def _sensors(self):
        return [s for g in self.groups for s in g.config.sensors]

    def health_problems(self, mono):
        """A list of problems, empty when everything is healthy.

        Every mode: YoLink API reachable, hub online, siren reachable, every
        door sensor online, recently heard from and battery above the low
        level. While a group needs the link: MQTT link up (after a short grace)."""
        if not self.ensure("health check"):
            return ["YoLink API unreachable"]
        problems = []
        if self.session.hub_note:
            problems.append(self.session.hub_note)
        for button in self.outside:
            if button.problem():
                problems.append(button.problem())
        for dev in [self.session.hub_id, *self._sirens()]:
            if not dev:
                continue
            try:
                self.health.read(dev, mono)
            except requests.RequestException as e:
                return [f"YoLink API unreachable: {type(e).__name__}"]
            except (YoLinkError, ValueError):
                pass                     # recorded against the device
            problems += self.health.faults(dev, mono)
        listening = self.links.link is not None
        for dev in self._sensors():
            problems += self.health.faults(dev, mono, listening=listening)

        link_late = (self.links.link is None and self.links.link_down_since is not None
                     and mono - self.links.link_down_since > LINK_GRACE_S)
        if link_late and any(g.state.mode != STANDBY for g in self.groups):
            problems.append("MQTT link down")
        elif link_late:
            g = next((g for g in self.groups if g.state.preflight_active), None)
            if g is not None:
                problems.append(f"pre-flight: MQTT link down, DND ends in "
                                f"{g.config.schedule.minutes_to_end(self.now())} min")
        return problems

    def _log_queue_wait(self):
        if self.events is None or not hasattr(self.events, "take_max_wait"):
            return
        wait = self.events.take_max_wait()
        if wait > QUEUE_WAIT_WARN_S:
            log.warning("event queue: an event waited %.1f s to be handled", wait)
        else:
            log.debug("event queue: longest wait %.0f ms", wait * 1000)

    def service(self, mono):
        """Every interval_min: run the checks and publish them."""
        if not self.cfg["hb_enabled"] or mono < self.next_heartbeat:
            return
        self.next_heartbeat = mono + self.cfg["hb_interval_min"] * 60
        self._log_queue_wait()
        t0 = time.monotonic()
        problems = self.health_problems(mono)
        ping_ms = int((time.monotonic() - t0) * 1000)

        if problems != self.last_problems:
            if problems:
                log.warning("health: %s", "; ".join(problems))
            else:
                log.info("health: OK")
            self.last_problems = problems

        if self.publisher.publish(problems, self.mode_text(), self.startup_note, ping_ms):
            self.startup_note = None
