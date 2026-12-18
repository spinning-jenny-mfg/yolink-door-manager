"""Typed events (into the core) and actions (out of the policy).

The event queue keeps its existing 3-tuple wire format, ("kind", a, b), because
every producer uses it: the GPIO callback, MqttLink's paho callbacks and the
Bluetooth button thread. `from_wire` converts a queued tuple into a typed event
at the single entry point, Controller.handle(). Nothing past that point looks
at tuples.

Actions are what a GroupPolicy decides should happen. The policy never does
any of these itself; the Controller carries them out, in the order returned.
"""
from __future__ import annotations

from dataclasses import dataclass

# Input names. Groups list by name which buttons may bypass them: the inside
# button is always "inside_button"; outside buttons are named in the config
# ([outside_button.NAME]). What a press does depends on the button's kind.
INSIDE_BUTTON = "inside_button"
ARM_SWITCH = "arm_switch"
INSIDE, OUTSIDE = "inside", "outside"     # button kinds


# ---- events ------------------------------------------------------------------

@dataclass(frozen=True)
class ButtonPressed:
    input: str            # the button's name: INSIDE_BUTTON, or an outside button's
    source: str           # e.g. "gpio", or "keypress"/"reconnect" for Bluetooth
    kind: str = INSIDE    # INSIDE toggles bypass; OUTSIDE only disarms or tops up


@dataclass(frozen=True)
class SwitchChanged:
    armed: bool           # True = ARMED position, False = AUTO


@dataclass(frozen=True)
class SensorReport:
    gen: int              # MQTT connection generation it arrived on
    device_id: str | None
    event: str            # YoLink event name, e.g. "DoorSensor.Alert"
    state: str | None     # "open" / "closed" / None
    battery: int | None = None   # 0-4, when the report carries it


@dataclass(frozen=True)
class LinkUp:
    gen: int


@dataclass(frozen=True)
class LinkDown:
    gen: int
    why: str


@dataclass(frozen=True)
class Stop:
    pass


def report_from_payload(gen, payload) -> SensorReport:
    p = payload or {}
    data = p.get("data") or {}
    battery = data.get("battery")
    try:
        battery = int(battery) if battery is not None else None
    except (TypeError, ValueError):
        battery = None
    return SensorReport(gen, p.get("deviceId"), p.get("event", ""), data.get("state"),
                        battery)


def from_wire(ev):
    """Queued ("kind", a, b) tuple -> typed event; None for unknown kinds."""
    kind, a, b = ev
    if kind == "button":
        return ButtonPressed(INSIDE_BUTTON, a, INSIDE)
    if kind == "outside_button":          # ("outside_button", source, button name)
        return ButtonPressed(b, a, OUTSIDE)
    if kind == "switch":
        return SwitchChanged(bool(a))
    if kind == "report":
        return report_from_payload(a, b)
    if kind == "mqtt_up":
        return LinkUp(a)
    if kind == "mqtt_down":
        return LinkDown(a, b)
    if kind == "stop":
        return Stop()
    return None


# ---- actions -----------------------------------------------------------------

@dataclass(frozen=True)
class SoundSiren:
    group: str
    device_id: str        # the sensor that caused it, named in the alarm message
    how: str              # "opened" / "is open"
    detail: str           # event name or "state check", for the log


@dataclass(frozen=True)
class Reconcile:
    """Check the group's sensors' current state as soon as the link allows."""
    group: str


@dataclass(frozen=True)
class CancelReconcile:
    group: str


@dataclass(frozen=True)
class WantLink:
    """The group has just started needing the cloud link (armed from standby,
    or pre-flight began)."""
    group: str


@dataclass(frozen=True)
class CheckSensors:
    """Read this group's sensors (and the hub and siren) now, and push any
    fault (the pre-flight check)."""
    group: str
    reason: str


@dataclass(frozen=True)
class ReleaseLink:
    """The group no longer needs the link. It is torn down only if no other
    group still needs it."""
    group: str
