#!/usr/bin/env python3
"""yolink_test.py - test the YoLink cloud path: token, MQTT door events, siren.

Subcommands:
    list    Get a token and list every device (name, type, device ID).
    watch   Subscribe to the home's MQTT reports and print everything that arrives.
    siren   Trigger the siren once over the HTTP API.
    test    Full path: wait for the door sensor to open, then sound the siren.
    health  Run the controller's health check once and show what each device reports.

Usage:  python3 yolink_test.py [-c config.ini] [--door ID] {list,watch,siren,test,health}
        The door is the first sensor of the first [group.*] section; --door picks
        another.
Needs:  pip install paho-mqtt requests   (paho-mqtt 2.x)

Notes:
  * The siren sounds for its own alarm duration (set in the YoLink app).
    Siren.setState alarm=false has no effect, so these tools never send it.
  * Access tokens last about 2 hours. These test tools don't refresh them, so
    restart a long-running `watch` or `test` after that.
  * YoLink allows a UAC 5 concurrent MQTT connections and 10 new connections per
    5 minutes. Restarting the script many times in a row can hit that limit.
"""

import argparse
import configparser
import json
import queue
import signal
import sys
import time
import uuid
from datetime import datetime

import requests
import paho.mqtt.client as mqtt

import pathlib
import sys

# The program lives in ../src; run this from the install folder, e.g.
#   cd /opt/door_alert && python3 hw_test/yolink_test.py
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))

from yolink_client import YoLink, YoLinkError


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

def load_config(path):
    cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    if not cp.read(path):
        sys.exit(f"error: config file {path} not found (copy config.ini.example)")
    try:
        y, d = cp["yolink"], cp["devices"]
        hb = cp["heartbeat"] if cp.has_section("heartbeat") else {}
        sensors = [x.strip() for sec in cp.sections() if sec.startswith("group.")
                   for x in cp.get(sec, "sensors", fallback="").split(",") if x.strip()]
        cfg = {
            "sensors": sensors,
            "uaid": y.get("uaid", "").strip(),
            "secret": y.get("secret_key", "").strip(),
            "api_url": y.get("api_url", "https://api.yosmart.com").rstrip("/"),
            "mqtt_host": y.get("mqtt_host", "api.yosmart.com"),
            "mqtt_port": y.getint("mqtt_port", 8003),
            "door_id": sensors[0] if sensors else "",
            "siren_id": d.get("siren_id", "").strip(),
            "hub_id": hb.get("hub_id", "").split(";")[0].strip() if hb else "",
            "trigger_events": {e.strip() for e in
                               d.get("trigger_events", "DoorSensor.Alert").split(",")
                               if e.strip()},
        }
    except KeyError as e:
        sys.exit(f"error: config file is missing section {e}")
    if not cfg["uaid"] or not cfg["secret"]:
        sys.exit("error: set uaid and secret_key in [yolink]")
    return cfg


def need(cfg, key, where):
    if not cfg[key]:
        sys.exit(f"error: set {where} (run `list` to find the ID)")
    return cfg[key]


def ts():
    return datetime.now().strftime("%H:%M:%S")


# --------------------------------------------------------------------------
# MQTT
# --------------------------------------------------------------------------

def start_mqtt(yl, cfg, on_report, on_connected=None):
    """Connect to the YoLink broker and subscribe to all device reports.

    Callbacks run on paho's network thread, so keep them short: hand work
    to the main thread through a queue.
    """
    topic = f"yl-home/{yl.home_id}/+/report"
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id=f"doorctl-{uuid.uuid4()}")
    client.username_pw_set(yl.token)  # username = access token, no password
    client.reconnect_delay_set(min_delay=5, max_delay=120)

    def on_connect(c, _u, _flags, rc, _props):
        if rc.is_failure:
            print(f"{ts()} MQTT connect refused: {rc}")
            return
        c.subscribe(topic, qos=0)
        print(f"{ts()} MQTT connected, subscribed to {topic}")
        if on_connected:
            on_connected()

    def on_disconnect(_c, _u, _flags, rc, _props):
        print(f"{ts()} MQTT disconnected: {rc}")

    def on_message(_c, _u, msg):
        try:
            payload = json.loads(msg.payload)
        except ValueError:
            print(f"{ts()} non-JSON message on {msg.topic}: {msg.payload!r}")
            return
        on_report(payload)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.connect(cfg["mqtt_host"], cfg["mqtt_port"], keepalive=60)
    client.loop_start()
    return client


def stop_mqtt(client):
    client.disconnect()
    client.loop_stop()


def wait_forever(q, handler):
    """Main-thread loop: pull events from the queue until Ctrl-C."""
    try:
        while True:
            try:
                ev = q.get(timeout=0.5)
            except queue.Empty:
                continue
            handler(ev)
    except KeyboardInterrupt:
        print()


# --------------------------------------------------------------------------
# Subcommands
# --------------------------------------------------------------------------

def connect(yl):
    yl.connect()
    print(f"{ts()} token ok (expires in {yl.expires_in / 60:.0f} min), "
          f"home {yl.home_id}, {len(yl.devices)} devices")


def cmd_list(yl, _cfg, _args):
    connect(yl)
    print(f"\n{'NAME':<28} {'TYPE':<16} {'MODEL':<12} DEVICE ID")
    for d in sorted(yl.devices.values(), key=lambda d: (d.get("type", ""), d.get("name", ""))):
        print(f"{d.get('name', '?'):<28} {d.get('type', '?'):<16} "
              f"{d.get('modelName', '?'):<12} {d['deviceId']}")


def cmd_watch(yl, cfg, args):
    connect(yl)
    q = queue.Queue()
    client = start_mqtt(yl, cfg, q.put)

    def show(p):
        dev = p.get("deviceId", "?")
        if args.door_only and dev not in {cfg["door_id"], *cfg["sensors"]}:
            return
        data = p.get("data", {})
        state = data.get("state")
        print(f"{ts()} {yl.name(dev):<24} {p.get('event', '?'):<26} state={state}")
        if args.raw:
            print(json.dumps(p, indent=2))

    print("watching; open and close the door. Ctrl-C to quit.")
    wait_forever(q, show)
    stop_mqtt(client)


def cmd_siren(yl, cfg, _args):
    siren_id = need(cfg, "siren_id", "[devices] siren_id")
    connect(yl)
    st = yl.call("Siren.getState", siren_id)
    print(f"{ts()} siren '{yl.name(siren_id)}' state={st.get('state')} "
          f"alarm duration={st.get('alarmDuation', '?')}s")
    yl.siren_alarm(siren_id)
    print(f"{ts()} siren triggered; it stops on its own")


def cmd_test(yl, cfg, _args):
    door_id = need(cfg, "door_id", "sensors in a [group.*] section, or give --door")
    siren_id = need(cfg, "siren_id", "[devices] siren_id")
    connect(yl)
    for dev_id in (door_id, siren_id):
        if dev_id not in yl.devices:
            sys.exit(f"error: device {dev_id} from config is not on this account")

    duration = yl.siren_duration(siren_id) or 0.0
    print(f"{ts()} siren alarm duration: {duration:g}s")
    sounding_until = [0.0]
    q = queue.Queue()

    def on_report(p):
        if p.get("deviceId") != door_id:
            return
        event = p.get("event", "")
        state = p.get("data", {}).get("state")
        print(f"{ts()} door: {event} state={state}")
        if state == "open" and event in cfg["trigger_events"]:
            q.put(("open", event))

    # Reconcile after every (re)connect: an open door we missed still alarms.
    client = start_mqtt(yl, cfg, on_report, on_connected=lambda: q.put(("reconcile", None)))

    def handle(ev):
        kind, detail = ev
        if kind == "reconcile":
            state = yl.door_state(door_id)
            print(f"{ts()} reconcile: door is {state}")
            if state != "open":
                return
            detail = "reconcile"
        now = time.time()
        if now < sounding_until[0]:
            print(f"{ts()} DOOR OPEN ({detail}) - siren already sounding")
            return
        yl.siren_alarm(siren_id)
        sounding_until[0] = now + duration
        print(f"{ts()} DOOR OPEN ({detail}) -> siren triggered")

    print(f"armed: '{yl.name(door_id)}' -> '{yl.name(siren_id)}'. Ctrl-C to quit.")
    try:
        wait_forever(q, handle)
    finally:
        stop_mqtt(client)


def cmd_health(yl, cfg, args):
    door_id = need(cfg, "door_id", "sensors in a [group.*] section, or give --door")
    siren_id = need(cfg, "siren_id", "[devices] siren_id")
    connect(yl)
    hub_id, hub_type = yl.find_hub(cfg["hub_id"])
    print(f"{ts()} hub: {yl.name(hub_id) + ' (' + hub_type + ')' if hub_id else 'none found'}")
    problems, info = yl.health_check(door_id, siren_id, hub_id,
                                     silent_max_s=args.silent_max * 60,
                                     battery_low=args.battery_low)
    for label in ("hub", "siren", "door sensor"):
        if label in info:
            d = info[label]
            print(f"\n{label}: online={d.get('online', 'not reported')} "
                  f"reportAt={d.get('reportAt', 'not reported')}")
            if args.raw:
                print(json.dumps(d, indent=2))
    age = info.get("door_age_s")
    print(f"\ndoor sensor: last report "
          f"{f'{age / 60:.0f} min ago' if age is not None else 'unknown (no reportAt)'}, "
          f"battery {info.get('battery', 'not reported')}/4")
    print(f"\nresult: {'OK' if not problems else '; '.join(problems)}")


def main():
    ap = argparse.ArgumentParser(description="Test the YoLink token / MQTT / siren path.")
    ap.add_argument("-c", "--config", default="config.ini")
    ap.add_argument("--door", help="door sensor device ID (default: from the config)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list devices and their IDs")
    w = sub.add_parser("watch", help="print MQTT reports as they arrive")
    w.add_argument("--door-only", action="store_true", help="only the configured door sensors")
    w.add_argument("--raw", action="store_true", help="also print the full JSON")
    sub.add_parser("siren", help="trigger the siren once")
    sub.add_parser("test", help="door open -> siren, end to end")
    h = sub.add_parser("health", help="run the health check once")
    h.add_argument("--raw", action="store_true", help="print each device's full getState data")
    h.add_argument("--silent-max", type=float, default=540, help="minutes (default 540)")
    h.add_argument("--battery-low", type=int, default=1, help="0-4 (default 1)")
    args = ap.parse_args()

    def on_sigterm(*_):
        raise KeyboardInterrupt  # same clean shutdown path as Ctrl-C
    signal.signal(signal.SIGTERM, on_sigterm)

    cfg = load_config(args.config)
    if args.door:
        cfg["door_id"] = args.door
    yl = YoLink(cfg["uaid"], cfg["secret"], cfg["api_url"])
    cmds = {"list": cmd_list, "watch": cmd_watch, "siren": cmd_siren, "test": cmd_test,
            "health": cmd_health}
    try:
        cmds[args.cmd](yl, cfg, args)
    except (YoLinkError, requests.RequestException, OSError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
