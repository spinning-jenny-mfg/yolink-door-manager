# Installation

This guide covers installation of the system on the Pi, not the physical construction of the appliance. For installation of the Yolink devices, use the Yolink app and guides.  This guide covers going from a blank SD card to a running, self-restarting door alert. Follow the steps in order, and ensure each step's check passes before going to the next.
[DESIGN.md](DESIGN.md) explains the rules the controller follows.

| Item | Assumed here |
| --- | --- |
| Board | Raspberry Pi Zero W (2.4 GHz Wi-Fi only) |
| OS | Raspberry Pi OS Lite 32-bit, Trixie (Python 3.13) |
| User | `dooralert` (use your own; change `User=` in the service file to match) |
| Install folder | `/opt/door_alert` |
| Wiring | See step 4 |

Commands run on the Pi over SSH unless noted.

| Steps | What |
| --- | --- |
| 1–3 | Pi, packages, code and config |
| 4–5 | Wiring and YoLink checks |
| 6–7 | Alarm notifications; health monitoring |
| 8–10 | Trial run, service, hardware watchdog |
| 11–13 | Good practice, acceptance checklist, read-only filesystem (last) |
| Appendix A | Outside Bluetooth buttons |
| Appendix B | More doors: groups |

There are two kinds of checks:

- **`hw_test/`: is the setup working?** Wiring, the YoLink account and devices,
  Bluetooth buttons, the network. Run by hand on the Pi, *before* trusting the
  program, so a miswire or a dead hub never gets debugged as a code problem. They
  use real hardware, the live YoLink account and the real siren.
- **`test/`: does the code work?** Simulated hardware, no accounts. Run them on any
  machine with Python 3 (developed on 3.13): `python3 test/run.py`.

## 1. OS setup

The timezone is the step most likely to cause trouble: the alarm periods use local
time, and a Pi with no timezone set runs on UTC.

1. Flash **Raspberry Pi OS Lite (32-bit)** with Raspberry Pi Imager. In its
   settings, set the hostname, the user, Wi-Fi (a 2.4 GHz network), and enable SSH.
2. Update everything:
   ```bash
   sudo apt update && sudo apt full-upgrade -y
   ```
3. Set the house's timezone (example below), then check it:
   ```bash
   sudo timedatectl set-timezone America/New_York
   timedatectl
   ```
4. Use chrony for time sync. The controller waits for `NTPSynchronized=yes` before
   trusting the schedule:
   ```bash
   sudo apt install -y chrony
   chronyc tracking
   timedatectl show -p NTPSynchronized --value   # expect: yes
   ```
5. Turn off Wi-Fi power saving, which causes dropouts on the Zero W. Find the
   connection name with `nmcli connection show`, then:
   ```bash
   sudo nmcli connection modify "<connection name>" 802-11-wireless.powersave 2
   sudo nmcli connection up "<connection name>"
   iw wlan0 get power_save   # expect: Power save: off
   ```
6. Give the Pi a fixed address (a DHCP reservation on the router is easiest).

## 2. Packages and Python environment

Install the GPIO libraries with apt and the YoLink libraries with pip. **Create the
venv with `--system-site-packages`**, or gpiozero can't see lgpio.

| Package | From | Why |
| --- | --- | --- |
| `python3-gpiozero`, `python3-lgpio` | apt | LEDs, button and switch. lgpio has no ARMv6 wheel on PyPI |
| `python3-venv`, `git` | apt | Virtual environment; getting the code |
| `paho-mqtt` (2.x), `requests` | pip, in the venv | YoLink MQTT and HTTP |
| `wireguard-tools` | apt | Only if you reach Uptime Kuma through a tunnel (step 7) |

```bash
sudo apt install -y python3-venv python3-gpiozero python3-lgpio git
sudo mkdir -p /opt/door_alert
sudo chown dooralert:dooralert /opt/door_alert
git clone <this repository> /opt/door_alert
cd /opt/door_alert
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install "paho-mqtt>=2" requests
```

Check:

```bash
python3 -c "import gpiozero, lgpio, paho.mqtt, requests; print('ok')"
groups   # should include gpio; if not: sudo usermod -aG gpio dooralert, log out and in
```

## 3. Code and config

The Pi needs `src/`, `hw_test/` and `deploy/`. `config.ini` sits at the top,
`/opt/door_alert/config.ini`. It holds your YoLink secret, so it stays out of git
(see `.gitignore`) and only its owner can read it.

1. Create the config and lock it down:
   ```bash
   cd /opt/door_alert
   cp deploy/config.ini.example config.ini
   chmod 600 config.ini
   ```
2. Create **User Access Credentials** in the YoLink app (Account → Advanced
   Settings → User Access Credentials), and put them in `[yolink] uaid` and
   `secret_key` in the config file.
3. The rest comes as you go: device IDs in step 5, notification channels in steps
   6 and 7. Every setting is explained in the instructions below. The main ones:
   - `[devices] siren_id`: the siren, for every group.
   - `[inside_button]`: the bypass time for the inside button.
   - `[group.entry]`: the main entrance door, the one by the controller.
     `sensors` is the door sensor ID; `dnd_start` and `dnd_end` are the hours when
     nothing happens (standby); outside them the door is armed. The window may
     cross midnight. `preflight_min` is how early to connect and check the sensors
     before DND ends.
   - `[arm_switch] enabled = true` if the ARMED/AUTO switch is fitted.

Run every command in this guide from `/opt/door_alert`. Pin numbers are fixed in
`src/inputs.py`, `src/outputs.py` and `hw_test/io_test.py`, not in the config.
A config mistake stops the program at startup with a message naming the section
and setting.

## 4. Wiring and the wiring check

![Wiring and connections](wiring.svg)

Parts and construction are in [HARDWARE.md](HARDWARE.md).

| Part | GPIO (BCM) | Header pin | Wiring |
| --- | --- | --- | --- |
| Red LED | 27 | 13 | GPIO → LED → 220 Ω → GND |
| Yellow LED | 22 | 15 | same |
| Green LED | 23 | 16 | same |
| Orange LED (switch) | 24 | 18 | same |
| Inside pushbutton | 26 | 37 | GPIO → 1 kΩ → button → GND; ground on pin 39 |
| ARMED/AUTO switch | 12 | 32 | GPIO → 1 kΩ → switch → GND, closed at ARMED; ground on pin 30 or 34 |

The program enables the internal pull-ups, so no external pull-up resistors are
needed. The 1 kΩ series resistors protect the Pi if an input pin is ever driven as
an output by mistake, for example after a wrong pin number in a code change. Leave
them out only if you're sure of every pin assignment. If you change GPIO pins during construction, remember to change them in the code as well. Button and switch assignments are in inputs.py; LED assignments are in outputs.py

```bash
cd /opt/door_alert && source .venv/bin/activate
python3 hw_test/io_test.py
```

Pass: each button press steps through the LED patterns, the switch drives the
orange LED, and Ctrl-C leaves every LED off.

| Press | Shows | Means |
| --- | --- | --- |
| start | Yellow | Standby |
| 1 | Red | Armed |
| 2 | Green | Bypass |
| 3 | Red/yellow alternating, never both lit | No connection to YoLink |
| 4 | Yellow | Back to standby |

Flipping the switch to ARMED lights the orange LED and prints `switch: ARMED`;
AUTO turns it off. If the LED lights at AUTO, the switch is wired the wrong way
round: ARMED must connect the pin to ground. Without a switch, it just reads AUTO.

If you see `PinFactoryFallback` warnings, the venv can't see lgpio: recreate it
with `--system-site-packages` (step 2).

## 5. YoLink checks: hw_test/yolink_test.py

Together these confirm the credentials, the device IDs, the event names and the
siren. Take the door sensors you'll use out of any alarm automation in the YoLink
app first, or you can't tell whether the Pi or YoLink sounded the siren.

| Command | Do | Pass |
| --- | --- | --- |
| `python3 hw_test/yolink_test.py list` | Copy the door sensor ID into `[group.entry] sensors`, and the siren ID into `[devices] siren_id` | Token ok, home ID printed, devices listed |
| `python3 hw_test/yolink_test.py watch --door-only` | Open and close the door a few times | Events arrive within a few seconds. If the open event isn't `DoorSensor.Alert` or `DoorSensor.StatusChange`, add its name to `trigger_events` |
| `python3 hw_test/yolink_test.py siren` | Listen | The siren sounds for the duration set in the YoLink app |
| `python3 hw_test/yolink_test.py test` | Open the door | The siren sounds. A second open while it's sounding is logged, not re-sent |
| `python3 hw_test/yolink_test.py health --raw` | Read the output | Hub found; for each device, `online` and `reportAt`, and the door sensor's battery level |

These tools use the first group's first sensor; put `--door <ID>` before the
command to pick another.

The health checks rely on what YoLink reports. In testing, door sensors reported
`online`, `reportAt` and battery, and the hub reported `online`, but the siren
reported neither `online` nor `reportAt`, so the siren is judged only by whether
YoLink answers for it. It's worth unplugging the siren for a few minutes and
running `health --raw` again: if it still reports OK, the controller can't detect
a dead siren on your setup either.

The API can't stop the siren, so set its alarm duration in the YoLink app to
something tolerable, such as 30–60 seconds. YoLink allows 10 new MQTT connections
per 5 minutes per credential, so pause if you restart these tools many times.

## 6. Alarm notifications: Pushover, ntfy, SMS

Alarms go to whoever backs up the siren, usually by Pushover and optionally SMS,
and, if they want, to the maintainer by ntfy. Only alarms go here: "door opened,
siren triggered", "another door opened while the siren is sounding", and "siren
call FAILED". Each channel is turned on in its own `[notify.*]` section, and every
enabled channel gets every alarm. Health messages have their own channels (step 7),
so the caregiver never receives them, and the maintainer can stop following alarms
by turning `[notify.ntfy]` off without losing health messages.

### Pushover (`[notify.pushover]`)

1. The recipient installs the Pushover app and creates an account. Their **user
   key** is on the Pushover dashboard. For several people, create a **delivery
   group** on pushover.net and use its key instead.
2. Create an application at pushover.net ("Your Applications" → Create an
   Application), named e.g. `Door alert`; that's the name shown on alerts. Copy
   its **API token**.
3. On the recipient's phone, allow Pushover's emergency alerts through Do Not
   Disturb (in the app's settings, and on iPhone the Critical Alerts permission),
   or a 3 a.m. alarm may be silent.
4. In `config.ini`:
   ```ini
   [notify.pushover]
   enabled = true
   user_key  = <user or group key>
   app_token = <application API token>
   priority = 2
   sound = persistent
   ```
   Priority 2 repeats every 60 s for up to 30 minutes until acknowledged.

### ntfy (`[notify.ntfy]`)

1. Pick a topic. It can be the same one the maintainer uses for health messages
   (step 7), so a single topic carries both. On the public ntfy.sh server anyone who
   knows a topic name can read it, so use a long random name, or a protected topic
   on your own server with an access token.
2. Subscribe to it in the ntfy app. Priority 5 can override Do Not Disturb on
   Android if you allow it in the app.
3. In `config.ini`:
   ```ini
   [notify.ntfy]
   enabled = true
   url   = https://ntfy.sh/<topic>
   token =                  ; only for a protected topic
   priority = 5
   ```

### SMS (`[notify.sms]`), optional

- **Textbelt** (quickest): a prepaid key from textbelt.com, no carrier
  registration. The log warns when fewer than 10 texts are left.
  ```ini
  [notify.sms]
  enabled = true
  provider = textbelt
  to = +1XXXXXXXXXX, +1YYYYYYYYYY
  textbelt_key = <key>
  ```
- **Twilio**: buy a local number and register it for A2P 10DLC (as a Sole
  Proprietor for personal use). Carriers block unregistered texts, so wait for
  approval. Trial accounts can only text verified numbers.
  ```ini
  [notify.sms]
  enabled = true
  provider = twilio
  to = +1XXXXXXXXXX
  twilio_account_sid = <ACxxxxxxxx>
  twilio_auth_token  = <token>
  twilio_from        = +1ZZZZZZZZZZ
  ```

Numbers are in `+1XXXXXXXXXX` form; each gets its own text.

Twilio is the gold standard for SMS delivery, and is included if you already have an account. Setting it up just for this is overkill and requires a painful amount of effort to get it working.

### Check

Tell the recipient(s) a test is coming, then:

```bash
python3 src/door_alert.py --test-notify
```

It sends one normal-priority message marked TEST through every enabled channel and
prints `OK` or `FAILED: <reason>` for each. Emergency priority is tested with a real
door opening in step 8.

## 7. Maintainer health monitoring

Equipment, software and network problems go to whoever maintains the system, never
to the caregiver. There are two paths:

- **Uptime Kuma** (`[heartbeat]`, recommended). Every 5 minutes the controller
  pushes `up` with each group's mode, or `down` with the problems, e.g.
  `Front Door battery low (1/4)` or `Main Hub offline`. If the Pi or program dies,
  the pushes stop and Kuma alerts on that too.
- **The health channels** (`[notify.health]`: ntfy, and optionally SMS): the sensor
  check's problems, repeated at every daily check and pre-flight until fixed, then an
  `OK again`. They're set up independently of the alarm channels.

### Uptime Kuma

1. **Create a monitor** in Uptime Kuma: Add New Monitor → type **Push**.
   - Heartbeat interval: **360** seconds, a little over the controller's 5 minutes.
   - Retries: 0 or 1. Optionally "Resend notification if down X times
     consecutively" (e.g. 12, hourly), so a dead battery isn't a single alert.
   - Copy the **Push URL**. Any `?status=up&msg=OK&ping=` on the end is fine; the
     controller replaces it.
2. **Set up Kuma's own alert**: Settings → Notifications → Setup Notification, e.g.
   type **ntfy** with the maintainer's topic. Test it, then attach it to the monitor.
3. **Make Kuma reachable from the Pi.** If Kuma runs on another network, a
   WireGuard split tunnel works well; see "Reaching Kuma through WireGuard" below.
4. In `config.ini`:
   ```ini
   [heartbeat]
   enabled = true
   mode = kuma
   url = http://<kuma host>:3001/api/push/<token>
   ```
   The example's values flag a door sensor with no report for 9 hours
   (`sensor_silent_max_min = 540`), or at battery level 1 of 4
   (`battery_low_level = 1`). Sensors report every 4 hours even when the door
   doesn't move, so anything under 4 hours raises false alarms.
5. **Check:**
   ```bash
   python3 src/door_alert.py --test-health
   ```
   Pass: `health: OK`, `push: OK`, and Kuma shows `TEST: OK`. To see a failure end to
   end, unplug the YoLink hub and run it again: it prints `<hub name> offline`, Kuma
   goes down with that message, and Kuma's alert arrives. Plug the hub back in.

For healthchecks.io instead of Kuma, set `mode = ping` and use its ping URL. It's
pinged only when everything is healthy, so problems show as missing pings, with no
reason given.

### The health channels and the sensor check

1. Choose the ntfy topic for health messages. It may be the same as the alarm topic
   in `[notify.ntfy]` (one topic for everything the maintainer follows), or its own.
2. In `config.ini`:
   ```ini
   [notify.health]
   ntfy = true
   ntfy_url = https://ntfy.sh/<topic>
   sms_to =                 ; optional: numbers to text
   ```
   `sms_to` uses the SMS account set up in `[notify.sms]` (step 6), even with alarm
   texts turned off there (`enabled = false`).
3. `[sensor_check] time` sets the daily check. We use 16:00: pick a time when
   someone is around to fix things. Empty turns the daily check off. It also runs at each pre-flight, and once after every
   start (that one only feeds Kuma).
4. **Check**, with the service running or not:
   ```bash
   python3 src/door_alert.py --test-sensors            # full report; exit status 1 on any fault
   python3 src/door_alert.py --test-sensors --notify   # and send it on the health channels
   ```

### Reaching Kuma through WireGuard

The tunnel carries only traffic for the Kuma host. YoLink and the alarm channels go
straight out over the house's internet, so alarms never depend on the tunnel. The
example uses a WireGuard server on a router (GL.iNet routers have one built in) on
the network where Kuma runs.

1. On the WireGuard server, allow remote access to the LAN, and choose an unusual
   tunnel subnet, e.g. `10.13.13.0/24`. Avoid `10.0.0.x`: some ISP gateways use it
   for their LAN, and if the house were on it, the Pi would route its own LAN into
   the tunnel.
2. Create a client profile for the Pi and **edit it before use**. Profiles are
   usually full tunnels:
   ```ini
   [Interface]
   PrivateKey = <from profile>
   Address = 10.13.13.2/24            # from profile
   # DNS = ...                        # DELETE: DNS through the tunnel breaks
   #                                  # YoLink lookups whenever the tunnel is down
   [Peer]
   PublicKey = <from profile>
   Endpoint = <server's public address>:51820
   AllowedIPs = <kuma host>/32, 10.13.13.0/24   # NOT 0.0.0.0/0
   PersistentKeepalive = 25
   ```
   Check that neither the tunnel subnet nor the Kuma host's address falls in the
   house's own range (`ip route` on the Pi shows it).
3. On the Pi:
   ```bash
   sudo apt install -y wireguard-tools
   sudo install -m 600 /dev/null /etc/wireguard/wg0.conf
   sudo nano /etc/wireguard/wg0.conf          # paste the edited profile
   sudo systemctl enable --now wg-quick@wg0
   sudo wg show                               # expect "latest handshake: ... seconds ago"
   ip route get 1.1.1.1                       # must NOT say "dev wg0"
   curl -fsS "http://<kuma host>:3001/api/push/<token>"   # expect {"ok":true}
   ```
   If the handshake works but `curl` hangs, add `MTU = 1280` under `[Interface]` and
   restart `wg-quick@wg0`.

If the tunnel goes down, the pushes stop reaching Kuma and the monitor goes down,
which is the alert you want. A Kuma **Ping** monitor on the Pi's tunnel address tells
a dead tunnel or Pi (ping down) apart from a problem the controller found (push says
`down`, ping up).

## 8. Foreground trial: src/door_alert.py

Run the controller in the terminal with a DND window a few minutes away, so you see
both changeovers without waiting.

1. In `config.ini`, temporarily set `[logging] level = DEBUG`,
   `[inside_button] timer_minutes = 1`, and in `[group.entry]` a DND window that
   starts about 3 minutes from now and lasts about 3 minutes.
2. Run it:
   ```bash
   python3 src/door_alert.py
   ```
3. Watch for these, in order:
   - Started inside the last `preflight_min` of DND: `pre-flight: ... connecting to
     YoLink early`, then `MQTT connection #1 up (pre-flight OK)`, LED still yellow.
   - At DND end: `-> ARMED` and the red LED, with no red/yellow flash (the
     connection is already up).
   - Opening the door sounds the siren, and the alarm arrives on every enabled
     channel (Pushover at emergency priority).
   - The button turns the LED green (`-> BYPASS`), and a door opened then is ignored.
   - After 1 minute: `-> ARMED`, with the siren if the door is open.
   - At DND start: `-> STANDBY` and yellow. At DND end: armed again.
   - With the switch: ARMED inside DND arms the door (red and orange); AUTO returns
     to standby (yellow).
4. Pull the Wi-Fi briefly. You should see red/yellow alternation, then automatic
   recovery and a door check.
5. Put the real DND times and bypass minutes back, and set `level = INFO`.

## 9. Install as a systemd service

The unit starts the controller at boot, restarts it 10 s after a crash, and restarts
it if it hangs (the program pings systemd's watchdog every 10 s; `WatchdogSec=120`).

```bash
sudo cp /opt/door_alert/deploy/door-alert.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now door-alert
systemctl status door-alert
journalctl -u door-alert -f          # live log
```

Edit `User=`, `WorkingDirectory=` and `ExecStart=` in the unit first if yours
differ. After changing `config.ini`, run `sudo systemctl restart door-alert`.

## 10. Hardware watchdog

The service watchdog covers a hung program; the hardware watchdog covers a kernel or
systemd hang by rebooting the Pi.

1. Check the device exists:
   ```bash
   ls -l /dev/watchdog   # if missing: add dtparam=watchdog=on to /boot/firmware/config.txt, reboot
   ```
2. In `/etc/systemd/system.conf`, set (uncomment):
   ```ini
   RuntimeWatchdogSec=15
   RebootWatchdogSec=2min
   ```
3. Apply and confirm:
   ```bash
   sudo systemctl daemon-reexec
   systemctl show -p RuntimeWatchdogUSec   # expect 15s
   ```
4. Optional test, which **crashes the kernel** (expect a reboot about 15 s later):
   ```bash
   echo c | sudo tee /proc/sysrq-trigger
   ```
   `door-alert` should come back by itself.

## 11. Good practice

- **SD card:** use a high-endurance card. The read-only filesystem (step 13) protects
  against power-cut corruption; the card type helps with wear.
- **Power:** a 5 V USB charger and micro-USB cable. A good-quality 2 A charger works;
  with an off-brand one, get 2.5 A. Undervoltage on a Zero W shows up as Wi-Fi drops; `vcgencmd get_throttled` should print `0x0`. A
  small UPS rides out blips.
- **Who hears about what:** alarms go to the alarm channels (step 6) and nowhere
  else. Health problems go to Kuma and the health channels (step 7). The two are set
  up independently, even when they share an ntfy topic. With Kuma off,
  most problems are only logged, and the program warns about that at startup.
- **Backups:** keep a private copy of `config.ini`; it holds your YoLink secret.
- **Upgrading:** keep the last working folder and `config.ini`, run
  `python3 test/run.py`, copy `src/`, `hw_test/` and `deploy/` as whole folders, then
  repeat the checklist in step 12.

## 12. Acceptance checklist

- [ ] `timedatectl` shows the right local time and `NTPSynchronized=yes`
- [ ] `hw_test/io_test.py`: all LED patterns; the switch drives the orange LED
- [ ] `hw_test/yolink_test.py test`: the siren sounds on door open
- [ ] `src/door_alert.py --test-notify`: every enabled channel `OK`, and each
      recipient confirms
- [ ] The recipient's phone lets emergency alerts through Do Not Disturb
- [ ] `src/door_alert.py --test-health`: `health: OK`, and Kuma shows the TEST push
- [ ] `src/door_alert.py --test-sensors --notify`: every device `OK`, and the
      report arrives on the health channels
- [ ] Hub unplugged: Kuma goes down with `<hub name> offline`, and Kuma's alert
      arrives
- [ ] Sensor check push: set `[sensor_check] time` 2 minutes ahead and
      `battery_low_level = 4`, restart; a `sensor check` message arrives on the health
      channels, and not on Pushover. Put both back, restart; the next check sends `OK again`
- [ ] With a tunnel: `sudo wg show` shows a recent handshake, and `ip route get
      1.1.1.1` doesn't use `wg0`. Tunnel stopped: alarms still work, and Kuma goes
      down within about 6 minutes
- [ ] Armed: a door opening sounds the siren and reaches every alarm channel
- [ ] Bypass: green LED, door opening ignored, re-arms after the timer (siren if the
      door is open)
- [ ] DND start: yellow, nothing happens on door open; DND end re-arms
- [ ] The log shows `pre-flight OK` before DND ends
- [ ] Switch at ARMED inside DND: red and orange, and a door opening sounds the
      siren; the button still bypasses; AUTO returns to yellow
- [ ] Switch wire pulled at ARMED: the orange LED goes dark; wire restored
- [ ] Wi-Fi pulled: red/yellow alternation, recovers by itself when restored
- [ ] `sudo reboot`: the service comes back, the LEDs show the right state, and
      Kuma's next push says `started after a reboot`
- [ ] Hardware watchdog confirmed (`RuntimeWatchdogUSec=15s`)
- [ ] The siren duration in the YoLink app is one the household can live with
- [ ] After a day, `journalctl -u door-alert | grep "event queue"` shows no
      warnings (events waiting more than 2 s to be handled)
- [ ] The household knows what yellow, red, green, alternating and orange mean,
      and what the button and the switch do
- [ ] Read-only filesystem enabled last (step 13), and `findmnt /` shows `overlay`
      after a power-cord reboot

## 13. Read-only filesystem (do this last)

With the overlay on, the SD card is never written, so a power cut can't corrupt it.
All writes go to RAM and vanish at reboot. Do this only after the checklist passes.

What changes:

- **Logs are lost at reboot.** `journalctl` shows only the current boot. Kuma's
  history keeps every outage, and each start (reboot or service restart).
- **The clock starts stale at every boot.** The controller waits for the clock to
  sync (slow yellow blink) before doing anything. An RTC module removes the wait.
- **Config, code, apt and Wi-Fi changes don't stick** unless the overlay is off.

Before enabling:

1. Set up the WireGuard tunnel, if used, with `wg-quick@wg0` enabled. Pair any
   Bluetooth buttons (Appendix A): pairings are stored on the SD card.
2. Cap the journal's RAM use: in `/etc/systemd/journald.conf`, set
   `RuntimeMaxUse=20M`.
3. A final `sudo apt update && sudo apt full-upgrade -y`, and final values in
   `config.ini` (`level = INFO`, real DND times and bypass minutes).

Enable:

1. `sudo raspi-config` → Performance Options → Overlay File System → **Yes** to the
   overlay, **Yes** to a read-only boot partition.
2. Reboot, then check:
   ```bash
   findmnt /                  # FSTYPE should be overlay
   systemctl status door-alert
   ```
3. Pull the power cord (not `sudo reboot`) and plug it back in. It should come back,
   wait for the clock, and show the right LED.

To make changes later: `sudo raspi-config` → Performance Options → Overlay File
System → **No** to both, reboot, make and test the change, then turn the overlay
back on. Forgetting the last part is the easy mistake: everything works, but the card
is writable again.

## Appendix A. Outside Bluetooth buttons

An inexpensive Bluetooth camera-shutter button outside a door lets someone coming in
disarm the main entrance without crawling through a window to get to the inside button. It only ever **disarms**.

| State when pressed | Result |
| --- | --- |
| Armed | Bypass for the button's `bypass_minutes`: green LED (master group), door ignored |
| Bypassed, at least `bypass_minutes` left (or untimed, or running into DND) | No change: presses never add time |
| Bypassed, less than `bypass_minutes` left | Topped up to `bypass_minutes` from now |
| Standby (DND), `bypass_minutes` or more before DND ends | Ignored |
| Standby (DND), less than `bypass_minutes` before DND ends | Bypass starts now, and ends `bypass_minutes` after the press |

Each button has its own section and name (`[outside_button.porch]`), and a group
lists the name in `bypass_inputs`. The main entrance group's button turns the LEDs
green, and the inside button re-arms it. A button for another door gives a short
entry bypass (a minute or two) that only its timer ends. A button can serve several
groups; a group takes at most one.

The button sleeps after about 30 seconds idle. The first press counts either way: as
a key press if the button is awake, or as the reconnect itself if it was asleep, since
it only reconnects when pressed. Presses within `debounce_s` (3 s) count as one.

Do all of this with the read-only filesystem **off** (step 13).

### A1. Enable Bluetooth

```bash
rfkill list                  # look for "hci0: Bluetooth ... Soft blocked: yes"
sudo rfkill unblock bluetooth
systemctl status bluetooth   # should be active (running)
```

### A2. Pair the button

```bash
sudo bluetoothctl
```

At the `[bluetooth]#` prompt:

```text
power on
agent on
default-agent
scan on
                          (put the button in pairing mode; note its MAC when it appears)
pair AA:BB:CC:DD:EE:FF
trust AA:BB:CC:DD:EE:FF   (without this it won't reconnect by itself after sleeping)
connect AA:BB:CC:DD:EE:FF
scan off
info AA:BB:CC:DD:EE:FF    (check: Paired: yes, Trusted: yes)
exit
```

### A3. Libraries, permissions and the button's identity

```bash
sudo apt install -y python3-evdev python3-pyudev evtest
sudo usermod -aG input dooralert       # to read /dev/input; log out and back in
```

The venv sees these apt packages because it was created with
`--system-site-packages`.

The controller recognizes the button by its `uniq` (normally its Bluetooth MAC), not
its `/dev/input/eventN` path, which changes every time it wakes. Press the button so
it's connected, then:

```bash
grep -B1 -A6 -i "shutter" /proc/bus/input/devices
```

Use the `U: Uniq=` value, e.g. `ff:ff:11:8d:4f:4f`. If it's empty, use the
`N: Name=` value as `name` instead.

### A4. Bench check

`hw_test/bt_button_test.py` checks the button on its own, with the same code the
program uses. Stop the service first: both take exclusive hold of the button.

```bash
sudo systemctl stop door-alert
python3 hw_test/bt_button_test.py --uniq <uniq> -v
```

Pass, each giving exactly one `press`: a press while awake (`reason=keypress`); a
press after more than 30 s idle (`reason=reconnect`); a quick double-tap (the second
is debounced).

### A5. Configure and run

```ini
[outside_button.porch]
uniq = <uniq from A3>
debounce_s = 3
bypass_minutes = 10

[group.entry]
...
bypass_inputs = inside_button, porch
```

```bash
sudo systemctl start door-alert
journalctl -u door-alert -f     # expect: outside button porch: watching for <uniq>
```

If the controller can't start a button, or its listener stops, Kuma reports
`outside button porch unavailable` or `... thread stopped`. Everything else keeps
working.

### A6. Checks

- [ ] Armed, press outside: green LED, log `-> BYPASS (outside button (...)), re-arms in 10 min`
- [ ] Pressed again straight away: log `already bypassed ... unchanged`
- [ ] A press after the button has slept: still exactly one press (`reconnect`)
- [ ] Inside button during an outside bypass: re-arms
- [ ] Bypass expires with the door open: siren

### A7. Things to know

- **A reconnect counts as a press.** That's what makes one press enough, but anything
  else that makes the button reconnect (Bluetooth restarting on the Pi while it's
  awake nearby) could start a bypass. Keep `bypass_minutes` only as long as someone
  needs to get in. Each bypass is logged with its source.
- **The button can't be monitored.** It's asleep almost all the time, so a dead
  battery only shows when a press does nothing. Replace it on a schedule.
- **Wi-Fi and Bluetooth share one radio** on the Zero W. If Wi-Fi gets flaky after
  enabling Bluetooth, moving the Pi closer to the access point usually helps.
- **Range:** test from where people actually stand, with the door closed.

## Appendix B. More doors: groups

A group is a set of doors with one behavior: a DND window, the buttons that may
bypass it, and whether the switch arms it. A door gets its behavior by being in a
group:

- "the study door should also disarm with the inside button": add its sensor ID to
  `[group.entry] sensors`;
- "the back and garage doors, but with different hours": a new group with its own
  `dnd_start` and `dnd_end`.

```ini
[group.perimeter]
sensors = <back door ID>, <garage door ID>
dnd_start = 07:00
dnd_end   = 21:00
preflight_min = 20
bypass_inputs =
```

Rules, checked at startup:

- Each sensor is in exactly one group.
- Exactly one group lists `inside_button`: the main entrance group, shown on the LEDs.
- A group lists at most one outside button.
- `manual_arm = false` keeps a group out of the ARMED/AUTO switch (default: the
  switch arms every group).

Startup logs each group, its doors and its rules:

```text
group entry: 1 door(s), DND 07:00-21:00, bypass by inside_button, porch, armed by the switch
group perimeter: 2 door(s), DND 07:00-21:00, bypass by nothing, armed by the switch
```

With more than one group, each mode change in the log names its group, and Kuma's OK
message lists each group's mode: `OK (entry armed, perimeter armed)`. Alarms name the
door that opened.
