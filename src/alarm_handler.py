"""Carrying out SoundSiren: the siren call, suppression and the alarm message.

Suppression is per physical siren: once a siren has been triggered, further
triggers within its own alarm duration are not re-sent, whichever group or
door asked. (One siren can only sound once at a time.)

Incident rule: that window is one incident. If a *different* door opens during
it, no new siren call is made, but an urgent notice naming that door is pushed:
one door opening after another can indicate wandering, and the siren gives no
clue which door it was. The same door again within the incident (repeat events,
state checks) is only logged. The next trigger after the window starts a new
incident.

Policy decides *whether* to sound; this decides nothing about that.
"""
import logging
import time

import requests

from yolink_client import YoLinkError

log = logging.getLogger("door_alert")


class AlarmExecutor:
    def __init__(self, yl, notifier, now):
        self.yl, self.notifier, self.now = yl, notifier, now
        self.duration = {}       # siren_id -> its alarm duration (s), once read
        self.quiet_until = {}    # siren_id -> monotonic time until re-triggering
        self.incident = {}       # siren_id -> doors already reported in this window

    def ensure_duration(self, siren_id):
        """Read the siren's alarm duration if not known yet. Never fatal: an
        unreachable siren must not stop the doors being watched (alarms still
        go to the notification channels)."""
        if self.duration.get(siren_id) is not None:
            return
        try:
            self.duration[siren_id] = self.yl.siren_duration(siren_id)
            log.info("siren alarm duration: %s s", self.duration[siren_id])
        except (YoLinkError, requests.RequestException, ValueError) as e:
            log.warning("siren: can't read its alarm duration (%s); "
                        "will retry, door monitoring continues", e)

    def sound(self, siren_id, device_id, how, detail):
        """Trigger the siren and send the alarm. Messages name the door as it's
        called in the YoLink app, e.g. "Back Door opened at 02:14"."""
        what = f"{self.yl.name(device_id)} {how} at {self.now():%H:%M}"
        mono = time.monotonic()
        if mono < self.quiet_until.get(siren_id, 0.0):
            reported = self.incident.setdefault(siren_id, set())
            if device_id in reported:
                log.info("%s (%s): siren already sounding", what, detail)
                return
            reported.add(device_id)
            log.warning("ALARM: %s (%s) -> siren already sounding, notice sent", what, detail)
            self.notifier.send("Door alert", f"{what} (siren already sounding)")
            return
        try:
            self.yl.siren_alarm(siren_id)
        except (YoLinkError, requests.RequestException, ValueError) as e:
            log.error("%s (%s): SIREN FAILED: %s", what, detail, e)
            self.notifier.send("Door alert: SIREN FAILED",
                               f"{what}, but the siren did not sound ({str(e)[:100]})")
            return
        self.quiet_until[siren_id] = mono + (self.duration.get(siren_id) or 0)
        self.incident[siren_id] = {device_id}
        log.warning("ALARM: %s (%s) -> siren triggered", what, detail)
        self.notifier.send("Door alert", f"{what}, siren triggered")
