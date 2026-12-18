"""Monitor groups: which sensors belong together, and their capabilities.

A group config provides these attributes (all a GroupPolicy may read):

    name                    unique group name
    sensors                 tuple of YoLink device IDs; each sensor in one group
    siren_id                siren this group sounds
    trigger_events          YoLink event names that count as "door opened"
    schedule                policy.Schedule (its own DND window)
    preflight_min           minutes before DND ends to start needing the link
    bypass_inputs           frozenset of input names allowed to bypass the group
    bypass_timer            inside-button bypass is timed (False = until pressed)
    bypass_minutes          inside-button bypass length
    manual_arm              input that arms the group inside DND (ARM_SWITCH),
                            or None

Groups come from [group.NAME] sections (config.py builds GroupConfig objects).
One door is a group with one sensor.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from config import ConfigError
from events import INSIDE_BUTTON
from policy import GroupPolicy, GroupState


@dataclass(frozen=True)
class GroupConfig:
    """One monitor group's configuration (see the module docstring)."""
    name: str
    sensors: tuple
    siren_id: str
    schedule: Schedule
    trigger_events: frozenset = frozenset({"DoorSensor.Alert", "DoorSensor.StatusChange"})
    preflight_min: float = 20
    bypass_inputs: frozenset = frozenset()
    bypass_timer: bool = True
    bypass_minutes: float = 0
    manual_arm: str | None = None    # ARM_SWITCH, or None


@dataclass
class MonitorGroup:
    """A group's config, its policy and its state, kept together."""
    config: object
    named: bool = False              # name the group in log lines (several groups)
    policy: GroupPolicy = field(init=False)
    state: GroupState = field(default_factory=GroupState)

    def __post_init__(self):
        self.policy = GroupPolicy(self.config, named=self.named)

    @property
    def name(self):
        return self.config.name


def validate_groups(configs):
    """Each group name unique; each sensor in exactly one group; exactly one
    master group (the one the inside button acts on, shown on the LEDs); at
    most one outside button per group (groups may share one)."""
    names, owner = set(), {}
    for g in configs:
        if g.name in names:
            raise ConfigError(f"monitor group {g.name!r} defined twice")
        names.add(g.name)
        for s in g.sensors:
            if s in owner:
                raise ConfigError(f"sensor {s} is in both group {owner[s]!r} and "
                                  f"group {g.name!r}; a sensor can only be in one group")
            owner[s] = g.name
        outside = sorted(i for i in g.bypass_inputs if i != INSIDE_BUTTON)
        if len(outside) > 1:
            raise ConfigError(f"group {g.name!r} lists outside buttons {', '.join(outside)}; "
                              "a group can have at most one")
    masters = [g.name for g in configs if INSIDE_BUTTON in g.bypass_inputs]
    if len(masters) > 1:
        raise ConfigError(f"groups {', '.join(masters)} all list inside_button; exactly one "
                          "group (the one by the inside button and the LEDs) may")
    if configs and not masters:
        raise ConfigError("no group lists inside_button: exactly one group (the one by "
                          "the inside button and the LEDs) must")


def master_group(groups):
    """The group the inside button acts on and the LEDs show."""
    return next(g for g in groups if INSIDE_BUTTON in g.config.bypass_inputs)


def build_groups(cfg, configs=None):
    """Monitor groups: `configs` if given (tests), else the config's [group.*] sections."""
    configs = list(cfg["groups"] if configs is None else configs)
    if not configs:
        raise ConfigError("at least one monitor group is required")
    validate_groups(configs)
    return [MonitorGroup(c, named=len(configs) > 1) for c in configs]
