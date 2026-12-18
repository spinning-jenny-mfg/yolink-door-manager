"""Monitor-group policy: what a group of door sensors does, and nothing else.

A monitor group is a set of door sensors plus the rules that apply to all of
them. Behavior belongs to the group, so a door gets its behavior by being a
member: moving the study door into the entry group makes one disarm press cover
both doors; giving it different hours is a new group, not new code.

GroupPolicy is built from a group's capabilities:

    schedule    its own do-not-disturb window (STANDBY inside it) and pre-flight
    bypass      which inputs may bypass it, and for how long (the inside
                button's time is the same for every group)
    manual_arm  the input (the ARMED/AUTO switch) that arms it inside DND

Early bypass: inside DND, buttons are ignored, except that a press whose
(timed) bypass would run past the end of DND starts the bypass at once. It ends
at press time plus the button's bypass time, so after DND ends only the rest is
left. A button pressed a minute before DND ends would otherwise do nothing and
the group would arm under the person's feet. Untimed bypasses don't get this.

Manual arm: with the switch at ARMED, the group behaves as if it were outside
its DND window; at AUTO it follows its schedule. A bypass overrides manual arm
exactly as it overrides scheduled arming, so arming the house can never trap
someone inside.

Rules:
  * No I/O, no clock reads, no knowledge of MQTT, sirens or notifications.
    The caller passes the time in (`wall` = local datetime for the schedule,
    `mono` = time.monotonic() for deadlines) and carries out the returned
    actions (events.SoundSiren, Reconcile, WantLink, ...).
  * The only state it touches is the GroupState handed to it.
  * Logging is the one side effect, kept so the operational log reads as before.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass

from events import (SoundSiren, Reconcile, CancelReconcile, WantLink, ReleaseLink,
                    CheckSensors)

log = logging.getLogger("door_alert")
STANDBY, ARMED, BYPASS = "STANDBY", "ARMED", "BYPASS"


class Schedule:
    """Do-not-disturb window; handles windows that cross midnight."""

    def __init__(self, start_min, end_min):
        self.start, self.end = start_min, end_min

    def in_dnd(self, now):
        t = now.hour * 60 + now.minute
        if self.start < self.end:
            return self.start <= t < self.end
        return t >= self.start or t < self.end

    def seconds_to_start(self, now):
        """Seconds until the DND window next starts (only meaningful outside it)."""
        t = now.hour * 60 + now.minute
        return ((self.start - t) % 1440) * 60 - now.second

    def seconds_to_end(self, now):
        """Seconds until the DND window ends (only meaningful inside it)."""
        t = now.hour * 60 + now.minute
        return ((self.end - t) % 1440) * 60 - now.second

    def minutes_to_end(self, now):
        """Minutes until the DND window ends (only meaningful inside it)."""
        t = now.hour * 60 + now.minute
        return (self.end - t) % 1440

    def describe(self):
        f = lambda m: f"{m // 60:02d}:{m % 60:02d}"
        return f"DND {f(self.start)}-{f(self.end)}"


@dataclass
class GroupState:
    """Everything that changes for one group. Nothing else lives here."""
    mode: str | None = None              # None until the first schedule step
    bypass_until: float | None = None    # monotonic deadline; None = untimed/none
    preflight_active: bool = False
    manual: bool = False                 # the switch arms this group (last seen)
    early: bool = False                  # in a bypass that began inside DND


class _GroupLog:
    """The module logger, with "<group>: " in front of each message when
    there is more than one group (with one group, log lines read as they always did)."""

    def __init__(self):
        self.prefix = ""

    def info(self, msg, *args):
        log.info(self.prefix + msg, *args)

    def warning(self, msg, *args):
        log.warning(self.prefix + msg, *args)


class GroupPolicy:
    def __init__(self, group, named=False):
        self.g = group                   # a group config (see groups.py)
        self.log = _GroupLog()
        if named:
            self.log.prefix = f"{group.name}: "

    # ---- queries -------------------------------------------------------------

    def needs_link(self, st):
        """True while the group needs the cloud link: armed or bypassed (outside
        DND, or manually armed), or in pre-flight."""
        return st.mode != STANDBY or st.preflight_active

    def in_preflight(self, wall):
        m = self.g.preflight_min
        return m > 0 and 0 < self.g.schedule.minutes_to_end(wall) <= m

    def bypassable_by(self, input_name):
        return input_name in self.g.bypass_inputs

    # ---- time ----------------------------------------------------------------

    def schedule_step(self, st, wall, switch_armed=False):
        """DND and manual-arm transitions.

        The group should be watched when it is outside DND, or when the switch
        is at ARMED and the group accepts manual arming. Becoming unwatched
        (DND, or the switch back to AUTO inside DND) overrides everything,
        including a bypass. While it stays watched, nothing here changes, so a
        bypass carries on when DND starts with the switch at ARMED."""
        manual = bool(switch_armed and self.g.manual_arm)
        switched = manual != st.manual
        st.manual = manual
        in_dnd = self.g.schedule.in_dnd(wall)
        watched = manual or not in_dnd
        if watched:
            st.early = False             # an early bypass is now an ordinary one
        elif st.early and not switched:
            return []                    # early bypass: carries on until DND ends
        if not watched and st.mode != STANDBY:
            why = ("startup inside DND" if st.mode is None
                   else "switch set to AUTO, inside DND" if switched else "DND started")
            return self.enter_standby(st, why)
        if watched and st.mode in (STANDBY, None):
            if not in_dnd:
                why = "DND ended" if st.mode else "startup outside DND"
            else:
                why = "switch set to ARMED" if st.mode else "startup, switch at ARMED"
            return self.enter_armed(st, why)
        return []

    def bypass_step(self, st, mono):
        if st.mode == BYPASS and st.bypass_until and mono >= st.bypass_until:
            if st.early:                 # can't happen (it ends after DND); be safe
                return self.cancel_early(st, "bypass timer expired inside DND")
            return self.enter_armed(st, "bypass timer expired")
        return []

    def preflight_step(self, st, wall):
        """In standby near the end of DND, start needing the link early so a
        broken credential or dead connection is found while people are awake."""
        if ((st.mode == STANDBY or st.early) and not st.preflight_active
                and self.in_preflight(wall)):
            st.preflight_active = True
            self.log.info("pre-flight: DND ends in %d min, connecting to YoLink early",
                     self.g.schedule.minutes_to_end(wall))
            return [WantLink(self.g.name), CheckSensors(self.g.name, "pre-flight")]
        return []

    # ---- inputs --------------------------------------------------------------

    def _early(self, st, label, seconds, wall, mono):
        """In standby: start the bypass now if it would run past the end of DND."""
        if seconds is None or seconds <= 0:
            self.log.info("%s ignored: standby (DND)", label)
            return []
        to_end = self.g.schedule.seconds_to_end(wall)
        if seconds <= to_end:
            self.log.info("%s ignored: standby (DND), and a %g min bypass would end "
                          "before DND does", label, seconds / 60)
            return []
        st.early = True
        self.log.info("%s: DND ends in %.1f min, so the bypass starts now", label, to_end / 60)
        return self.enter_bypass(st, label, seconds, mono)

    def inside_button(self, st, source, wall, mono):
        """Toggles. Armed -> bypass; bypass (however it began) -> armed.
        Standby (DND) -> an early bypass if a timed bypass would outlast DND."""
        if st.mode == STANDBY:
            seconds = self.g.bypass_minutes * 60 if self.g.bypass_timer else None
            return self._early(st, f"button ({source})", seconds, wall, mono)
        if st.mode == ARMED:
            if not self.g.bypass_timer:
                return self.enter_bypass(st, f"button {source}", None, mono)
            if self.g.bypass_minutes <= 0:
                self.log.warning("button (%s): bypass timer is 0 min, staying armed "
                            "(set bypass_timer_minutes)", source)
                return []
            return self.enter_bypass(st, f"button {source}", self.g.bypass_minutes * 60, mono)
        if st.mode == BYPASS:
            if st.early:                 # still inside DND: nothing to arm
                return self.cancel_early(st, f"button ({source})")
            return self.enter_armed(st, f"button ({source})")
        return []

    def outside_button(self, st, source, wall, mono, minutes):
        """Only ever disarms.

        Armed  -> bypass for the outside-button bypass time.
        Bypass -> if the group will stay unwatched for at least that long (time
                  left, an untimed bypass, or DND starting before the bypass
                  ends), nothing changes; otherwise topped up to that time from
                  now. Presses never stack.
        Standby (DND) -> an early bypass if it would outlast DND, else ignored."""
        label = f"outside button ({source})"
        want = minutes * 60          # the button's own bypass time
        if st.mode == STANDBY:
            return self._early(st, label, want, wall, mono)
        if st.mode is None:
            return []
        if st.mode == ARMED:
            return self.enter_bypass(st, label, want, mono)
        unwatched_until = st.bypass_until if st.bypass_until is not None else math.inf
        dnd_starts = mono + self.g.schedule.seconds_to_start(wall)
        if dnd_starts <= unwatched_until:
            unwatched_until = math.inf  # bypass runs straight into DND
        if unwatched_until - mono >= want - 1:  # 1 s slack: a press right after a press
            left = ("until the inside button is pressed" if st.bypass_until is None
                    else "into DND" if unwatched_until == math.inf
                    else f"for {(st.bypass_until - mono) / 60:.1f} more min")
            self.log.info("%s: already bypassed %s, unchanged", label, left)
            return []
        st.bypass_until = mono + want
        self.log.info("%s: bypass topped up to %g min", label, want / 60)
        return []

    # ---- sensors -------------------------------------------------------------

    def door_report(self, st, report):
        """A live report from one of this group's sensors."""
        if report.state == "open" and report.event in self.g.trigger_events:
            if st.mode == ARMED:
                return [SoundSiren(self.g.name, report.device_id, "opened", report.event)]
            self.log.info("door open ignored: %s", st.mode)
        return []

    def door_observed(self, st, device_id, state):
        """Current state found by a reconcile (state check)."""
        if state == "open":
            if st.mode == ARMED:
                return [SoundSiren(self.g.name, device_id, "is open", "state check")]
            self.log.info("door is open (state check), ignored: %s", st.mode)
        return []

    # ---- transitions (shared by every path above) --------------------------

    def enter_standby(self, st, reason):
        self.log.info("-> STANDBY (%s)", reason)
        st.mode = STANDBY
        st.bypass_until = None
        st.preflight_active = False
        st.early = False
        return [CancelReconcile(self.g.name), ReleaseLink(self.g.name)]

    def enter_armed(self, st, reason):
        self.log.info("-> ARMED (%s)", reason)
        was = st.mode
        st.mode = ARMED
        st.bypass_until = None
        st.preflight_active = False
        st.early = False
        actions = [WantLink(self.g.name)] if was in (STANDBY, None) else []
        # Check the doors now (or as soon as the link is up): an open door on
        # arming sounds the siren.
        return actions + [Reconcile(self.g.name)]

    def cancel_early(self, st, reason):
        """End an early bypass while still inside DND: back to standby. The
        pre-flight, if it has started, carries on (it isn't repeated)."""
        self.log.info("-> STANDBY (%s: early bypass ended, still inside DND)", reason)
        st.mode = STANDBY
        st.bypass_until = None
        st.early = False
        return [ReleaseLink(self.g.name)]

    def enter_bypass(self, st, label, seconds, mono):
        """Shared by every bypass input. seconds=None: until the inside button.
        From standby (an early bypass) it also needs the link."""
        was = st.mode
        st.mode = BYPASS
        if seconds is None:
            st.bypass_until = None
            self.log.info("-> BYPASS (%s), until the inside button is pressed", label)
        else:
            st.bypass_until = mono + seconds
            self.log.info("-> BYPASS (%s), re-arms in %g min", label, seconds / 60)
        return [WantLink(self.g.name)] if was == STANDBY else []
