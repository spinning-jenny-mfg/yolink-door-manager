# Hardware

What to buy and build: the controller (the indoor box with the button, switch and
lights), the outside button, and the YoLink devices. The wiring is in
[wiring.svg](wiring.svg) and [INSTALL.md](INSTALL.md), step 4.

Items marked *[model]* are placeholders for the parts used in the original build.

## Bill of materials

### Controller

| Qty | Part | Notes |
| --- | --- | --- |
| 1 | Raspberry Pi Zero W | 2.4 GHz Wi-Fi and Bluetooth on board |
| 1 | Red LED | Armed |
| 1 | Yellow LED | Standby |
| 1 | Green LED | Bypass (see the note on green below) |
| 1 | Orange LED | ARMED/AUTO switch at ARMED |
| 4 | 220 Ω resistor | One per LED |
| 2 | 1 kΩ resistor | In series with the button and the switch, to protect the Pi's inputs |
| 1 | Momentary pushbutton, normally open | The inside bypass button. This implementaton uses 6.5mm one with a 3D printed cap.
| 1 | Two-position toggle switch (SPST) | ARMED/AUTO. This design uses a latching pushbutton, but a rocker switch could be substituted. |
| 2 | Small rectangular perfboard (20mm (6 holes) x 80mm) | Left and right of the Pi (see Construction) |
| — | Hookup wire, headers | Perfboards to the Pi's GPIO header |
| — | Screws to suit the printed standoffs | Pi and both perfboards |
| 1 | 5 V USB charger | A good-quality 2 A charger works; with a cheap one, get 2.5 A. A weak supply shows up as Wi-Fi dropouts |
| 1 | Micro-USB cable | The Pi Zero W's power input is micro-USB, which is getting hard to find; a short, good-quality cable |
| 1 | High-endurance microSD card | 16 GB or more |
| 1 | 3D-printed controller enclosure | OpenSCAD source in `hardware/` |

### Outside button (optional)

| Qty | Part | Notes |
| --- | --- | --- |
| 1 | Bluetooth camera-shutter button | The original build uses a Camkix. It comes with its button-cell battery, which can't be monitored: replace it on a schedule |
| 1 | 3D-printed button enclosure | OpenSCAD source in `hardware/` |

### YoLink devices

| Qty | Part | Notes |
| --- | --- | --- |
| 1 | YoLink Hub, YS1603 | With more than one hub on the account, set `[heartbeat] hub_id` |
| 1 per door | YoLink Door Sensor, YS7704 | |
| 1 | YoLink Siren Alarm, YS7103 (indoor) | Set its alarm duration in the YoLink app (30–60 s) |

### Related, but outside this project

| Qty | Part | Notes |
| --- | --- | --- |
| 1 | YoLink Motion Sensor, YS7804 | Outside the relative's bedroom door, managed in the YoLink app |

The motion sensor isn't used by the controller. It covers the late-night hours in
the YoLink app, while this project covers the doors. It's a PIR sensor, chosen over
YoLink's radar version on purpose: a PIR's detection cone can be aimed, so it could be
placed to cover only the bedroom doorway rather than the whole room, and set so that
a small dog passes underneath the cone without triggering it.

## LEDs

The colors were chosen because they communicate the status clearly: yellow for
"nothing is being watched but the system is on", red for "armed", green for "OK to go out", and a separate
orange for the switch, a different color and physically separated so it's never confused with the door's state.

All four run from the Pi's 3.3 V GPIO through 220 Ω. Red, yellow and orange LEDs
have low forward voltages and draw a few milliamps each. **Green may need adjusting:**
older-style green LEDs work like the others, but a modern pure-green LED (forward
voltage around 3 V) is noticeably dimmer at 3.3 V through 220 Ω. If yours is, use a
lower resistor for green (around 100 Ω) or an older-style green LED.

## Construction

There's no printed circuit board. The parts are soldered to two small perfboards,
one on each side of the Pi, all three on screw-down mounts printed into the bottom of
the enclosure, with spacers so heat from the electronics can escape.

- **Left perfboard:** the inside pushbutton, with the yellow, red and green LEDs
  above it, their 220 Ω resistors and the button's 1 kΩ resistor.
- **Right perfboard:** the ARMED/AUTO switch and the orange LED, with its 220 Ω
  resistor and the switch's 1 kΩ resistor.
- **Center:** the Pi Zero W, wired to both boards from its GPIO header (pins in the
  wiring diagram), with a shared ground.

Check the wiring with `hw_test/io_test.py` (INSTALL.md, step 4) before closing the
enclosure.

## Enclosures

The OpenSCAD source for the controller enclosure and the outside button enclosure
is in [`hardware/`](../hardware/). 
