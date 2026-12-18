# Design

This covers the logical design of the system: the rules the controller follows, and how the code is organized. 
Every rule implemented in the system is tested from the outside in `test/` (events and clocks in; siren calls, notifications
and LEDs out).

# Purpose
Support a "reverse" perimeter monitoring system. Unlike a traditional burglar alarm, the Yolink door sensors and hub aren't intended to detect someone coming in; they're meant to alert the homeowner to someone going out. Because the homeowner isn't comfortable with technology, and because there are multiple part-time caregivers who need to interact with the system, the physical appliance described here is designed to provide an easy to use and understand physical interface to the perimeter alarms. 

**One button, one switch, four lights.** The appliance design is deliberately simple and easy to use, with nothing to unlock, open, find or tap, and it works the same way every time, no matter who the user is. 

## Why not use Home Assistant?
YoLink works with Home Assistant, and an HA user could reproduce much of this with automations and a dashboard. This project is a deliberately different thing: a physical appliance for a caregiver who isn't comfortable with technology.

- **A physical device, not a dashboard** The HA alternative is a wall-mounted tablet
  with a dashboard on each side of the door, which is more to buy, mount, power and
  keep running, and harder to use at 3 a.m.
- **It does one job.** No server, add-ons or upgrades to keep compatible; it runs
  unattended on a Pi Zero and restarts itself if anything goes wrong.
- **The behavior is specified and tested.** Bypass timing, early bypass, the master
  group, the switch and the health checks are rules with tests behind them, not a
  set of automations that can interact in ways that are hard to see.

If you already run Home Assistant and are comfortable maintaining it, the rules below
are a reasonable specification to build from there.

## 1. Door groups

- Every door sensor is in exactly one **group**. One door is a group with one sensor.
- A `[group.NAME]` section states its own behavior: its sensors, its do-not-disturb
  (DND) window, its pre-flight, which buttons may bypass it, and whether the ARMED/AUTO
  switch arms it (`manual_arm`, default true). Nothing falls back to a shared section,
  so a missing setting stops startup, naming the group and the setting.
- What there is only one of is global: the siren (`[devices] siren_id`), what counts
  as a door opening (`[devices] trigger_events`), the inside button's bypass time
  (`[inside_button]`), and each outside button's bypass time (its own section).
- Moving a door to another group changes its behavior; a door that needs different
  hours is a new group. Both are config edits.

Note that the design uses DND windows instead of Armed windows. Armed would perhaps have been more straightforward, but DND aligns with Yolink nomenclature and configuration.

### Modes

Each group is in one of three modes:

| Mode | When | Doors |
| --- | --- | --- |
| STANDBY | Inside its DND window | Ignored |
| ARMED | Outside its DND window, or manually armed | An open door sounds the siren |
| BYPASS | A button was pressed while armed | Ignored until the bypass ends |

- Arming (at DND end, by the switch, or at the end of a bypass) checks the group's
  doors over HTTP; a door found open sounds the siren.
- DND starting ends a bypass, unless the switch is at ARMED (see 3).

### The master group

- Exactly one group lists `inside_button` in `bypass_inputs`: the **master group**, the
  one by the inside button and the LEDs. The LEDs show only this group. This group is intended to contain any bypassable entrance. This will typically be the main   entrance only but may need to include others that can be bypassed from the inside when the button is pressed. 
- A group lists at most one outside button. Several groups may share one.
- Zero or several groups with `inside_button`, or a group with two outside buttons,
  fails at startup.

## 2. Buttons

**The inside button** (master group only) toggles: ARMED → BYPASS, BYPASS → ARMED,
however the bypass started. Its bypass lasts `[inside_button] timer_minutes`, or, with
`timer_enabled = false`, until it's pressed again or DND starts.

**An outside button** (`[outside_button.NAME]`, Bluetooth) only ever disarms:

- ARMED → BYPASS for the button's `bypass_minutes`;
- during a bypass, it tops the time up to `bypass_minutes` if less is left. Presses
  never stack, never shorten an untimed bypass, and never extend a bypass that already
  runs into DND;
- it never re-arms. In the master group, only the inside button re-arms by hand;
  otherwise the timer does.

The master group's outside button is for coming home. Another group's outside button
gives a short entry bypass (a minute or two) that only its timer ends.

A button does the same thing whatever its name; what it does depends on its kind
(inside or outside).

**Early bypass.** Inside DND, a press is ignored, unless its *timed* bypass would last
past the end of DND. Then the bypass starts at once (green LED, the link connects) and
ends at press time plus the bypass time. A 15-minute inside bypass pressed 5 minutes
before DND ends leaves 10 minutes. Untimed bypasses never start early. Pressing the
inside button again during an early bypass returns to standby. If an early bypass
starts before the pre-flight window, the pre-flight still runs.

## 3. The ARMED/AUTO switch

- One two-position switch for the whole system (GPIO 12, closed to ground = ARMED,
  internal pull-up). It's polled, and a change counts after two equal readings.
- At ARMED, every group with `manual_arm` (the default) behaves as if it were outside
  its DND window. At AUTO, groups follow their schedules.
  - ARMED inside DND: the group arms and checks its doors.
  - AUTO inside DND: the group returns to standby, ending any bypass.
  - DND starting while at ARMED: nothing changes.
  - Outside DND the switch has no visible effect.
- Buttons bypass a manually armed group exactly as they do a scheduled one, so arming
  the house never traps anyone inside.
- `[arm_switch] enabled = false` on a board without the switch, so an unconnected pin
  can't read as ARMED.

**The orange LED** shows what the software *reads* from the switch. Switch at ARMED with
the LED dark means a broken wire, or the program isn't running: software can't tell a
broken wire from an open switch, so the LED is the check. It stays lit during a bypass.

## 4. Alarms

- An open door in an ARMED group calls the group's siren and sends an alarm to every
  enabled alarm channel (Pushover, ntfy, SMS), naming the door.
- The siren sounds for the duration set in the YoLink app (the API can't stop it).
  While it sounds, it isn't called again.
- While it sounds, a *different* door opening is pushed (urgent, no new siren call): a
  possible sign of wandering. The same door again is only logged.
- If the siren call fails, the alarm still goes out, marked SIREN FAILED. An unreachable
  siren never stops the doors being watched.

## 5. Health

### Faults, per device

| Device | Fault | Source |
| --- | --- | --- |
| Door sensor | offline; no report for `sensor_silent_max_min`; battery at or below `battery_low_level`; state unreadable, or neither open nor closed | `getState` (`online`, `reportAt`, battery) and MQTT reports |
| Hub | offline | `getState` (`online`) |
| Siren | `getState` fails, or `online` false | the call itself (sirens report neither `online` nor `reportAt`) |
| The check itself | can't get a token or reach YoLink | |

Door sensors are LoRa devices that sleep; `getState` returns the hub's cached copy, so
`reportAt` is the real liveness signal. Sensors report at least every 4 hours, so the
silence limit must be well above that (we use 540 minutes: two missed reports).

### When

- **While the link is up** (a group is armed or bypassed, or in pre-flight): MQTT
  reports and the regular door checks keep each sensor's record current, and silence
  is judged continuously.
- **Every health interval** (`[heartbeat] interval_min`; we use 5 minutes): two HTTP calls, hub
  and siren. The cost doesn't grow with the number of doors. The result goes to Uptime
  Kuma: `up` with each group's mode, or `down` with the problems.
- **The sensor check**: one `getState` per sensor, plus the hub and siren, spread out
  one call at a time and run only when no event is waiting:
  - daily at `[sensor_check] time` (we use 16:00, while someone can fix things);
  - at each group's pre-flight (that group's sensors);
  - once after every start (feeds Kuma, pushes nothing);
  - on demand: `src/door_alert.py --test-sensors [--notify]`.
- With the link down, silence isn't judged (nothing is listening). The last check's
  findings stand until the next one, or until an MQTT report from that sensor.

### Notifications

- Alarm channels and health channels are configured independently. Alarms go to the
  caregiver (Pushover, SMS) and optionally the maintainer (ntfy). Health messages go
  only to the maintainer (`[notify.health]`: ntfy, optional SMS), so the caregiver never
  gets them, and the maintainer can stop following alarms without losing health
  messages. The two may share one ntfy topic.
- Sensor check results go to the health channels only on problems, at every daily
  check and pre-flight until fixed, then once more when fixed ("Study Door: OK
  again, battery 4/4"). A check that can't run is a problem too.
- Uptime Kuma alerts the maintainer through its own notifications when the status
  goes down, or when the pushes stop (the Pi or program is dead).

## 6. LEDs

| Pattern | Meaning |
| --- | --- |
| Yellow / red / green | The master group is in standby / armed / bypassed |
| Red and yellow alternating | Some group is armed or bypassed and the YoLink link is down (not during a standby pre-flight) |
| Slow yellow blink | Startup: waiting for the clock to sync |
| Orange (separate) | The switch reads ARMED |

## 7. Code organization

One process with one event queue and one consumer. Input threads (the GPIO callback,
Bluetooth listeners, MQTT) only put `("kind", a, b)` tuples on the queue; everything
else happens on the main loop.

**Deciding**

- `policy.py`: `GroupPolicy`, what a group does with each event, and `GroupState`.
  Pure: no I/O, no clock reads. It returns actions (`SoundSiren`, `Reconcile`,
  `WantLink`, `ReleaseLink`, `CheckSensors`, ...).
- `groups.py`: `GroupConfig` and the group checks (one group per sensor, the master
  group, one outside button per group).
- `events.py`: typed events and actions; queue tuples are converted once, in
  `Controller.handle()`.

**Doing**

- `door_alert.py`: entry point and `Controller`, which routes events to groups and
  carries out the actions they return. It holds no policy.
- `link_manager.py`: the single shared MQTT connection (wildcard subscription), token
  renewal and reconnects, held while any group needs it.
- `session.py`: YoLink API readiness (token, home, devices, hub).
- `sensor_manager.py`: door-state checks over HTTP (reconciliation).
- `sensor_health.py`: each device's health record; the sensor check and its pushes.
- `alarm_handler.py`: siren calls, per-siren suppression, the other-door notice.
- `monitoring.py`: the periodic health check and its push to Kuma.
- `notification.py`, `notification_policy.py`: alarm channels, health channels,
  Kuma.
- `inputs.py`: one class per physical input (inside button, outside buttons, switch).
  `outputs.py`: the LEDs. `runtime.py`: systemd notifications, clock sync, the timed
  event queue. `config.py`: INI parsing and validation.
- `yolink_client.py`, `bt_button.py`: device integration.

**Blocking work.** YoLink HTTP calls are synchronous. Slow work (the sensor check) is
cut into one-call steps that run only when the queue is empty. The queue records how
long each event waited; the health check warns in the log above 2 seconds.

**Tests.** `test/harness.py` puts fakes at the system's edges (the YoLink HTTP API, the
MQTT broker, the LEDs, the notification channels) and runs the real code in between,
with clocks the test moves. `test_behavior.py` covers one group's core behavior and
the adapters, `test_groups.py` several groups, and `test_features.py` the config,
switch, early bypass, health and LEDs.
