# YoLink Door Alert

A reverse perimeter alarm built on YoLink sensors and a Raspberry Pi Zero W. It
alerts the household when a door opens at the wrong time, and still lets people
go out and come back in without setting off the alarm.

## Purpose

This system was built for a local homeowner as part of a Yolink alarm system installation.  An elderly relative living with the homeowner has started to wander at night, including going outside. It isn't yet at the point where round-the-clock sitters are justified, but the homeowner needs to know when a door opens late at night or early in the morning, without staying awake all night. 

He also needs an easy way to go outside and come back in during the monitoring period, and a simple way to arm the doors during the day, when he's napping, working outside, or making a quick visit to the store. That's where this appliance comes in. The alternative is finding his phone, opening the app, finding the right sensor, disabling it, going outside, coming back in, and remembering to do it all in reverse. That's slow, and painful for someone who isn't comfortable with technology. Plus, there are paid part-time caregivers there during the day, and this is more straightforward than trying to manage them all as users on the Yolink app.

## How it works

The system complements a YoLink motion detector outside the relative's bedroom, which is managed with the standard YoLink app, tied to a Yolink siren in the homeowner's bedroom. That detector is active late at night and early in the morning only. In the evening and early morning there are windows when
the relative may be up and about, but shouldn't be going outside unnoticed. This system uses the same YoLink hub and siren, with YoLink door sensors, to watch the doors.

Besides the YoLink devices, this system provides a small custom controller inside the main entrance and a Bluetooth button outside of it.

**The controller** has a pushbutton on the left side with three indicator LEDs above it:

| LED | Meaning |
| --- | --- |
| Yellow | Standby: outside the active alarm period |
| Red | The main entrance door is armed |
| Green | The main entrance door is bypassed |

Pressing the left button while the main entrance is armed bypasses it for a configurable number of minutes. Pressing it again re-arms the door.

On the right of the controller is an **ARMED/AUTO switch** with an orange LED. At ARMED, the orange
LED lights and every door is armed, even outside its normal alarm period. Back at
AUTO, the manual arm is off, and the doors follow their normal alarm periods again.
The orange LED lights only when the system is manually armed. There is no separate
indicator for the doors being armed by their schedule; if the main door shares the
other doors' schedule, its LEDs serve that purpose. That's a deliberate choice for
simplicity and clarity for this user, and one could easily be added.

**The outside Bluetooth button**, mounted by the main entrance, disarms the main
entrance door for a configurable number of minutes. Unlike the inside button, it
never re-arms anything.

**Alarm periods** are set per group of doors. The main entrance is one group; the
other doors can share a group or have groups of their own, each with its own
do-not-disturb (DND) window. In this house they all use the same window, but they
don't have to.

**When a door opens** in an armed group, the system sounds the YoLink siren in the
homeowner's bedroom (loud enough to be heard throughout the house) and notifies a
backup caregiver by phone: a push notification (Pushover), and optionally an SMS.

**Health problems** (a sensor gone quiet, a low battery, the hub or siren offline,
the controller itself down) go to the system maintainer instead, by ntfy (optionally
SMS) and through [Uptime Kuma](https://github.com/louislam/uptime-kuma), which we
recommend for anyone setting this up for a similar use. Alarm and health channels
are configured separately: the maintainer can follow alarms on the same ntfy topic
while the system is new, and turn that off later, and the caregiver never receives
health messages.

**Configuration** is a single INI file. There is no settings UI in this version.

If you already use Home Assistant, see
[Why not Home Assistant?](docs/DESIGN.md#why-not-home-assistant) for why this is a
standalone appliance instead.

## Hardware

- Raspberry Pi Zero W, with a 5 V USB charger (a good-quality 2 A, or 2.5 A if it's a
  cheap one), a micro-USB cable, and a high-endurance SD card
- A YoLink hub, YoLink door sensors (one per door), and a YoLink siren
- For the controller: a momentary pushbutton; red, yellow and green LEDs; a
  two-position toggle switch and an orange LED; a 220 Ω resistor per LED, and a
  1 kΩ series resistor each for the button and the switch
- Optional: Bluetooth "camera shutter" buttons for outside doors

The full parts list, LED notes, construction and enclosures are in
[docs/HARDWARE.md](docs/HARDWARE.md); the OpenSCAD source is in `hardware/`.

![Wiring and connections](docs/wiring.svg)

| Function | GPIO (BCM) | Header pin |
| --- | --- | --- |
| Red LED | 27 | 13 |
| Yellow LED | 22 | 15 |
| Green LED | 23 | 16 |
| Orange LED (switch) | 24 | 18 |
| Inside pushbutton (to GND) | 26 | 37 |
| ARMED/AUTO switch (to GND, closed = ARMED) | 12 | 32 |

## Getting started

[docs/INSTALL.md](docs/INSTALL.md) takes a blank SD card to a running,
self-restarting controller, with a test at each step. In short:

1. Install Raspberry Pi OS Lite, set the timezone, and install the packages.
2. Copy this repository to `/opt/door_alert`, and create `config.ini` from
   [deploy/config.ini.example](deploy/config.ini.example).
3. Run the setup checks in `hw_test/` (wiring, YoLink account, siren).
4. Set up notifications and Uptime Kuma, do a foreground trial run, then install
   the systemd service.

You'll need a YoLink account with API access (User Access Credentials, created in
the YoLink app).

## Repository layout

```text
src/        the program (src/door_alert.py is the entry point)
hw_test/    setup checks, run by hand on the Pi: wiring, YoLink, Bluetooth button
test/       code tests with simulated hardware: python3 test/run.py
deploy/     config.ini.example, door-alert.service (systemd)
hardware/   OpenSCAD source for the controller and outside-button enclosures
docs/       INSTALL.md (setup), HARDWARE.md (parts and construction),
            DESIGN.md (the rules, and how the code is organized), wiring.svg
```

The two kinds of tests answer different questions. `hw_test/` asks "is the setup
working?" and uses real hardware, the live YoLink account and the real siren, so
it's only ever run by hand. `test/` asks "does the code work?": every rule in
[docs/DESIGN.md](docs/DESIGN.md) is tested from the outside (events and clocks in;
siren calls, notifications and LEDs out), with no hardware or accounts. It runs in
about a second:

```bash
python3 test/run.py
```

## Operational details

**Indicator patterns.** Besides yellow, red and green:

- *Red and yellow alternating*: a door group is armed or bypassed, but the
  connection to YoLink is down, so doors aren't being watched. It recovers on its
  own; if it doesn't, the maintainer gets a health alert.
- *Slow yellow blink at startup*: waiting for the clock to sync, since the alarm
  periods depend on the time of day.

**Bypass timing.**

- The inside button's bypass can be untimed instead (`timer_enabled = false`):
  the door then stays bypassed until the button is pressed again, or the DND
  window starts.
- An outside button press during a bypass tops the time up to its full length if
  less is left; presses never stack.
- *Early bypass*: buttons do nothing inside the DND window, with one exception. A
  press whose timed bypass would last past the end of DND starts the bypass at once,
  and only the remainder is left once DND ends. So a press a minute before the alarm
  period starts doesn't leave the door to arm under someone's feet.

**Groups and buttons.**

- Exactly one group, the one with the main entrance door, is controlled by the
  inside button and shown on the LEDs.
- Other doors can have their own outside button for a short entry bypass (a minute
  or two). Only its timer ends it, and it doesn't show on the LEDs.
- An outside button can serve several groups; a group has at most one.

**Pre-flight.** Shortly before an alarm period starts, the controller connects to
YoLink and checks the sensors. We use 30 minutes: enough time to notice and fix a
problem while people are still up, rather than finding it when the doors arm.

**Sensor check.** Once a day, at each pre-flight, and after every restart, the
controller checks every door sensor (battery, last report, online), the hub and the
siren. We run the daily check at 16:00 local, when someone is around to change a battery
or re-seat a sensor before evening. Problems are pushed to the maintainer at every check
until fixed, then once more when fixed. Nothing is sent while everything is fine.
`src/door_alert.py --test-sensors` runs the same check on demand.

**Reliability.**

- It runs as a systemd service with a watchdog, backed by the Pi's hardware
  watchdog, and an optional read-only filesystem that survives power cuts.
- It keeps one MQTT connection to YoLink only while some door group needs it, and
  checks the doors' state over HTTP whenever it (re)connects or arms.
- Bluetooth buttons sleep after about 30 seconds, and a press on a sleeping button
  only wakes it and reconnects. So the controller counts either the key press or
  the reconnect as the press, and ignores the other one within a few seconds: one
  press always works, whether the button was awake or asleep.
- YoLink's API can't stop the siren, so set the siren's alarm duration in the
  YoLink app to something tolerable (30–60 seconds).

## Safety notice

This is a custom-developed solution for a single user, shared as-is. It is not a
certified medical alert, security or monitoring product, and not a substitute for
supervision or professional care. It depends on things that can fail without
warning: your internet connection and Wi-Fi, YoLink's cloud service, and
battery-powered sensors, sirens and buttons. A door opened during a bypass, inside a
do-not-disturb window, or while any of these is down will not raise an alarm. YoLink's
local hub, which has a local API, would remove the dependency on YoLink's cloud, at
a considerably higher hardware cost; this version uses the cloud API only. If you
use it for someone's safety, test it regularly (the
[acceptance checklist](docs/INSTALL.md#12-acceptance-checklist) is a good routine),
act on its health alerts, and have a backup plan for when it isn't working. It comes
with no warranty; see the license below.

## License

MIT. See [LICENSE](LICENSE).
