"""Core behavior of one door group, black box: events and clocks in,
observable effects out. Nothing here reads or sets controller internals, so
the internals are free to change. Also the link supervision, Kuma, the
notification channels and the device adapters.
"""
import datetime as dt
import json
import queue
import tempfile
import unittest
from unittest.mock import Mock, patch

import stubs  # noqa: F401
from stubs import config, example_text, CONFIG_EXAMPLE
from harness import System, FakeYoLink, H
from config import ConfigError, load_config
from policy import Schedule, ARMED, BYPASS, STANDBY

D = lambda h, m=0, day=11: dt.datetime(2026, 12, day, h, m)


def cfg_text(**replace):
    text = example_text()
    for old, new in replace.items():
        text = text.replace(old, new)
    return text


ENTRY = example_text()[example_text().index("[group.entry]"):example_text().index("[link]")]


class ConfigTests(unittest.TestCase):
    def test_load_unmodified_example_with_test_ids(self):
        cfg = config()
        self.assertEqual(cfg["trigger_events"], {"DoorSensor.Alert", "DoorSensor.StatusChange"})
        (g,) = cfg["groups"]
        self.assertEqual((g.name, g.sensors, g.siren_id), ("entry", ("sensor-1",), "siren-1"))
        self.assertEqual((g.schedule.start, g.schedule.end, g.preflight_min), (420, 1260, 20))
        self.assertEqual((g.bypass_timer, g.bypass_minutes), (True, 15))
        self.assertEqual(cfg["outside_buttons"], [])

    def test_missing_config_rejected(self):
        with self.assertRaises(ConfigError):
            load_config("/unavailable/test-door-alert.ini")

    def test_bad_time_rejected(self):
        with self.assertRaises(ConfigError):
            config(cfg_text(**{"dnd_start = 07:00": "dnd_start = 25:50"}))

    def test_equal_dnd_boundaries_rejected(self):
        with self.assertRaises(ConfigError):
            config(cfg_text(**{"dnd_end   = 21:00": "dnd_end   = 07:00"}))

    def test_siren_required(self):
        with self.assertRaises(ConfigError):
            config(cfg_text(**{"siren_id       = siren-1": "siren_id ="}))

    def test_a_group_needs_its_sensors(self):
        with self.assertRaises(ConfigError):
            config(cfg_text(**{"sensors = sensor-1 ;": "sensors = ;"}))

    def test_at_least_one_group(self):
        with self.assertRaises(ConfigError) as e:
            config(cfg_text(**{ENTRY: ""}))
        self.assertIn("no doors", str(e.exception))

    def test_default_silence_threshold_when_key_missing(self):
        """Door sensors report every 4 h even when nothing happens, so the
        built-in default must exceed that (540 min = two missed reports)."""
        text = "\n".join(l for l in example_text().splitlines()
                         if not l.startswith("sensor_silent_max_min"))
        self.assertEqual(config(text)["silent_max_min"], 540)

    def test_example_ships_540(self):
        self.assertEqual(config()["silent_max_min"], 540)


class ScheduleTests(unittest.TestCase):
    def test_cross_midnight_half_open_boundaries(self):
        s = Schedule(H(22), H(6))
        self.assertFalse(s.in_dnd(D(21, 59)))
        self.assertTrue(s.in_dnd(D(22)))
        self.assertTrue(s.in_dnd(D(5, 59, 12)))
        self.assertFalse(s.in_dnd(D(6, 0, 12)))

    def test_same_day_half_open_boundaries(self):
        s = Schedule(H(7), H(21))
        self.assertFalse(s.in_dnd(D(6, 59)))
        self.assertTrue(s.in_dnd(D(7)))
        self.assertFalse(s.in_dnd(D(21)))

    def test_preflight_minutes_to_end_and_seconds_to_start(self):
        s = Schedule(H(22), H(6))
        self.assertEqual(s.minutes_to_end(D(5, 50, 12)), 10)
        self.assertEqual(s.seconds_to_start(dt.datetime(2026, 12, 11, 21, 59, 30)), 30)


class ButtonTests(unittest.TestCase):
    def test_inside_timed_bypass_and_early_rearm_checks_the_door(self):
        s = System()
        s.press()
        self.assertEqual(s.mode(), BYPASS)
        s.press()
        self.assertEqual(s.mode(), ARMED)
        self.assertEqual(s.yl.reads, ["sensor-1"])      # re-arming checks the door

    def test_timed_bypass_rearms_when_the_timer_runs_out(self):
        s = System()
        s.press()
        s.step(15 * 60 - 1)
        self.assertEqual(s.mode(), BYPASS)
        s.step(2)
        self.assertEqual(s.mode(), ARMED)

    def test_inside_untimed_bypass_lasts_until_pressed(self):
        s = System(bypass_timer=False)
        s.press()
        s.step(5 * 3600)
        self.assertEqual(s.mode(), BYPASS)
        s.press()
        self.assertEqual(s.mode(), ARMED)

    def test_zero_bypass_timer_does_not_disarm(self):
        s = System(bypass_minutes=0)
        with self.assertLogs("door_alert", "WARNING"):
            s.press()
        self.assertEqual(s.mode(), ARMED)

    def test_inside_and_outside_ignored_in_dnd(self):
        s = System(wall=D(23))
        s.press()
        s.press_outside()
        self.assertEqual(s.mode(), STANDBY)

    def test_outside_disarms_but_never_rearms(self):
        s = System()
        s.press_outside("keypress")
        self.assertEqual(s.mode(), BYPASS)
        s.step(1)
        s.press_outside("reconnect")
        self.assertEqual(s.mode(), BYPASS)
        s.step(598)                      # 599 s after the first press
        self.assertEqual(s.mode(), BYPASS)
        s.step(2)                        # second press did not extend it
        self.assertEqual(s.mode(), ARMED)

    def test_outside_top_up_does_not_stack(self):
        s = System()
        s.press_outside()
        s.step(200)
        s.press_outside()                # 400 s left -> topped up to 600, not 1000
        s.step(599)
        self.assertEqual(s.mode(), BYPASS)
        s.step(2)
        self.assertEqual(s.mode(), ARMED)

    def test_outside_cannot_shorten_untimed_bypass(self):
        s = System(bypass_timer=False)
        s.press()
        s.press_outside()
        s.step(3600)
        self.assertEqual(s.mode(), BYPASS)

    def test_outside_does_not_change_a_bypass_that_runs_into_dnd(self):
        s = System(wall=D(21, 58))
        s.press()                        # 15 min: runs past 22:00
        with self.assertLogs("door_alert", "INFO") as logs:
            s.press_outside()
        self.assertTrue(any("into DND, unchanged" in m for m in logs.output))

    def test_dnd_ends_a_bypass_and_the_next_day_starts_armed(self):
        s = System(wall=D(21, 50))
        s.press()
        s.at(D(22))
        self.assertEqual(s.mode(), STANDBY)
        s.at(D(6, 0, 12))
        self.assertEqual(s.mode(), ARMED)


class EventAndAlarmTests(unittest.TestCase):
    def setUp(self):
        self.s = System()

    def test_matching_open_event_triggers_siren_and_notice(self):
        self.s.report()
        self.assertEqual(self.s.sirens(), 1)
        self.assertEqual(self.s.alarms(), ["Sensor 1 opened at 12:00, siren triggered"])

    def test_alarm_is_urgent(self):
        self.s.report()
        self.assertTrue(self.s.notifier.sent[0][2])

    def test_closed_door_does_not_alarm(self):
        self.s.report(state="closed")
        self.assertEqual(self.s.sirens(), 0)

    def test_unconfigured_event_does_not_alarm(self):
        self.s.report(event="DoorSensor.Other")
        self.assertEqual(self.s.sirens(), 0)

    def test_unconfigured_device_does_not_alarm(self):
        self.s.report(device="some-other-door")
        self.assertEqual(self.s.sirens(), 0)

    def test_stale_connection_event_does_not_alarm(self):
        self.s.report(gen=300)
        self.assertEqual(self.s.sirens(), 0)

    def test_open_ignored_in_bypass(self):
        self.s.press()
        self.s.report()
        self.assertEqual(self.s.sirens(), 0)

    def test_open_ignored_in_dnd(self):
        s = System(wall=D(23), connect=False)
        s.put("report", 1, {"deviceId": "sensor-1", "event": "DoorSensor.Alert",
                            "data": {"state": "open"}})
        self.assertEqual(s.sirens(), 0)

    def test_siren_not_resent_within_its_alarm_duration(self):
        self.s.report()
        self.s.step(5)
        self.s.report()
        self.assertEqual(self.s.sirens(), 1)
        self.s.step(26)                  # 31 s: the 30 s alarm is over
        self.s.report()
        self.assertEqual(self.s.sirens(), 2)

    def test_siren_failure_is_notified(self):
        self.s.yl.failing["siren-1"] = "Siren.setState failed: code=000201"
        self.s.report()
        (title, msg, _), = self.s.notifier.sent
        self.assertIn("SIREN FAILED", title)
        self.assertIn("did not sound", msg)

    def test_queued_events_processed_in_insertion_order(self):
        rep = ("report", self.s.broker.last.gen,
               {"deviceId": "sensor-1", "event": "DoorSensor.Alert", "data": {"state": "open"}})
        with self.s._clock():
            for ev in (rep, ("button", "gpio", None), rep):
                self.s.events.put(ev)
        self.s.step()
        self.assertEqual(self.s.sirens(), 1)
        self.assertEqual(self.s.mode(), BYPASS)

    def test_periodic_state_check_finds_open_door(self):
        self.s.yl.door["sensor-1"] = "open"
        self.s.step(5 * 60)              # reconcile_interval_min
        self.assertEqual(self.s.sirens(), 1)
        self.assertIn("Sensor 1 is open", self.s.alarms()[0])

    def test_state_check_closed_door_no_alarm(self):
        self.s.step(5 * 60)
        self.assertEqual(self.s.yl.reads, ["sensor-1"])
        self.assertEqual(self.s.sirens(), 0)

    def test_failed_state_check_retries_in_30_seconds(self):
        self.s.yl.failing["sensor-1"] = "DoorSensor.getState failed"
        self.s.step(5 * 60)
        self.s.step(29)
        self.assertEqual(self.s.yl.reads, ["sensor-1"])
        self.s.step(2)
        self.assertEqual(self.s.yl.reads, ["sensor-1", "sensor-1"])

    def test_connect_after_a_gap_checks_the_door(self):
        self.s.link_lost()
        self.s.step(5)                   # retry_min_s
        self.assertEqual(len(self.s.broker.opened), 2)
        self.s.yl.door["sensor-1"] = "open"
        self.s.link_up()
        self.assertEqual(self.s.sirens(), 1)

    def test_old_connection_cannot_replace_the_pending_one(self):
        first = self.s.broker.last.gen
        self.s.link_lost()
        self.s.step(5)
        self.s.put("mqtt_up", first, None)
        self.assertEqual(self.s.display.mode, "FAIL")
        self.s.link_up()
        self.assertEqual(self.s.display.mode, ARMED)

    def test_dnd_start_tears_down_the_link(self):
        self.s.at(D(22))
        self.assertEqual(self.s.mode(), STANDBY)
        self.assertFalse(self.s.link_open)
        self.assertEqual(self.s.display.mode, STANDBY)

    def test_dnd_end_rearms_connects_and_checks(self):
        s = System(wall=D(23))
        self.assertFalse(s.link_open)
        s.at(D(6, 0, 12))
        self.assertEqual(s.mode(), ARMED)
        self.assertTrue(s.link_open)
        s.yl.door["sensor-1"] = "open"   # open when the link comes up
        s.link_up()
        self.assertEqual(s.sirens(), 1)

    def test_preflight_connects_during_dnd(self):
        s = System(wall=D(5, 30, 12))
        self.assertFalse(s.link_open)
        with self.assertLogs("door_alert", "INFO") as logs:
            s.at(D(5, 45, 12))
        self.assertEqual(s.mode(), STANDBY)
        self.assertTrue(s.link_open)
        self.assertTrue(any("pre-flight" in m for m in logs.output))

    def test_link_down_shows_fail_on_the_leds(self):
        self.s.link_lost()
        self.assertEqual(self.s.display.mode, "FAIL")


class LinkSupervisionTests(unittest.TestCase):
    def test_backoff_doubles_up_to_the_maximum(self):
        s = System()
        s.link_lost()
        waits = []
        for _ in range(7):
            n = len(s.broker.opened)
            t = 0
            while len(s.broker.opened) == n:
                s.step(1)
                t += 1
            waits.append(t)
            s.put("mqtt_down", s.broker.last.gen, "connect failed")
        self.assertEqual(waits, [5, 10, 20, 40, 80, 120, 120])

    def test_token_renewal_connects_before_disconnecting(self):
        s = System()
        old = s.broker.last
        s.yl.age_fraction = 0.85         # past token_refresh_fraction
        s.step(1)
        new = s.broker.last
        self.assertIsNot(new, old)
        self.assertFalse(old.closed)     # still listening on the old one
        s.link_up()
        self.assertTrue(old.closed)

    def test_auth_refusal_forces_a_new_token(self):
        s = System()
        before = s.yl.token
        s.link_lost("refused: Not authorized")
        s.step(5)
        self.assertNotEqual(s.yl.token, before)


class SirenUnavailableTests(unittest.TestCase):
    """Requirement: an unreachable siren must not stop the doors being watched."""

    def setUp(self):
        self.yl = FakeYoLink()
        self.yl.failing["siren-1"] = "Siren.getState failed: code=000201"
        self.s = System(yl=self.yl)

    def test_link_connects_while_siren_unreachable(self):
        self.assertTrue(self.s.link_open)
        self.assertEqual(self.s.display.mode, ARMED)

    def test_door_still_watched_and_failure_pushed(self):
        self.s.report()
        self.assertIn("SIREN FAILED", self.s.notifier.sent[0][0])

    def test_duration_read_later_once_the_siren_answers(self):
        del self.yl.failing["siren-1"]
        self.s.link_lost()
        self.s.step(5)                   # reconnect -> API check reads the duration
        self.s.link_up()
        self.s.report()
        self.s.step(5)
        self.s.report(device="sensor-1")
        self.assertEqual(self.s.sirens(), 1)   # suppressed: duration (30 s) known

    def test_token_failure_still_stops_the_connection(self):
        yl = FakeYoLink()
        yl.api_down = True
        s = System(yl=yl)
        self.assertFalse(s.link_open)


class KumaTests(unittest.TestCase):
    def system(self, **kw):
        kw.setdefault("hb_enabled", True)
        kw.setdefault("hb_mode", "kuma")
        kw.setdefault("hb_url", "http://kuma.invalid/api/push/abc?status=up")
        return System(**kw)

    def test_healthy_publishes_up_with_the_mode(self):
        s = self.system()
        (url,) = s.outbox.urls()
        self.assertIn("status=up", url)
        self.assertIn("msg=OK+%28armed%29", url)
        self.assertTrue(url.startswith("http://kuma.invalid/api/push/abc?"))

    def test_next_push_after_the_interval(self):
        s = self.system()
        s.step(5 * 60 - 1)
        self.assertEqual(len(s.outbox.sent), 1)
        s.step(1)
        self.assertEqual(len(s.outbox.sent), 2)

    def test_offline_sensor_publishes_down(self):
        s = self.system()
        s.yl.online["sensor-1"] = False
        s.step(5 * 60)                   # state check reads it, then the push
        self.assertIn("status=down", s.outbox.urls()[-1])
        self.assertIn("Sensor+1+offline", s.outbox.urls()[-1])

    def test_outside_button_problem_reported(self):
        s = self.system()
        s.ctl.monitor.outside = [Mock(problem=Mock(return_value="outside button porch thread stopped"))]
        s.step(5 * 60)
        self.assertIn("outside+button+porch+thread+stopped", s.outbox.urls()[-1])

    def test_link_loss_reported_after_the_grace_period(self):
        s = self.system(retry_min_s=1000, retry_max_s=1000)   # stays down
        s.link_lost()
        s.step(5 * 60)
        self.assertIn("MQTT+link+down", s.outbox.urls()[-1])

    def test_link_loss_inside_the_grace_period_not_reported(self):
        s = self.system(hb_interval_min=1, retry_min_s=1000, retry_max_s=1000)
        s.step(59)
        s.link_lost()
        s.step(1)                        # push 1 s after the loss
        self.assertNotIn("MQTT", s.outbox.urls()[-1])

    def test_api_unreachable(self):
        s = self.system()
        s.yl.api_down = True
        s.yl.token = None                # needs a new token: fails
        s.step(5 * 60)
        self.assertIn("YoLink+API+unreachable", s.outbox.urls()[-1])

    def test_first_push_carries_the_startup_note(self):
        s = self.system(settle=False)
        s.ctl.monitor.startup_note = "started after a reboot (system up 0h02m)"
        s.ctl.monitor.next_heartbeat = 0
        s.step()
        self.assertIn("started+after+a+reboot", s.outbox.urls()[-1])
        s.step(5 * 60)
        self.assertNotIn("started", s.outbox.urls()[-1])

    def test_ping_mode_withholds_on_failure(self):
        s = self.system(hb_mode="ping", hb_url="http://ping.invalid/uuid")
        self.assertEqual(s.outbox.urls(), ["http://ping.invalid/uuid"])
        s.yl.online["sensor-1"] = False
        s.step(5 * 60)
        self.assertEqual(len(s.outbox.sent), 1)

    def test_kuma_url_preserves_endpoint_and_replaces_query(self):
        from notification import kuma_url
        url = kuma_url("http://host:3001/api/push/token?old=true", "down", "sensor offline", 123)
        self.assertTrue(url.startswith("http://host:3001/api/push/token?"))
        self.assertIn("status=down", url)
        self.assertNotIn("old=true", url)


class NotificationTransportTests(unittest.TestCase):
    """The alarm channels themselves (the edge of the system)."""

    def test_disabled_channels_no_send(self):
        from notification import Notifier
        n = Notifier(config())
        self.assertFalse(n.enabled)
        self.assertEqual(n.channels, {})

    def test_routing_only_enabled_transports(self):
        from notification import Notifier
        cfg = config()
        cfg["ntfy"].update(enabled=True, url="http://example.invalid/alerts")
        cfg["pushover"].update(enabled=True, user_key="abc", app_token="def")
        with patch("notification.Outbox") as outbox:
            n = Notifier(cfg)
            self.assertEqual(set(n.channels), {"ntfy", "pushover"})
            n.send("Door alert", "opened")
            self.assertEqual(outbox.return_value.send.call_count, 2)

    def test_pushover_priority_two_includes_retry_expire(self):
        from notification import Notifier
        cfg = config()
        cfg["pushover"].update(enabled=True, user_key="user", app_token="token", priority=2)
        with patch("notification.Outbox"):
            fn = Notifier(cfg)._pushover("Door alert", "open", True)
        with patch("requests.post") as post:
            fn()
        data = post.call_args.kwargs["data"]
        self.assertEqual((data["priority"], data["retry"], data["expire"]), (2, 60, 1800))

    def test_pushover_not_urgent_is_normal_priority(self):
        from notification import Notifier
        cfg = config()
        cfg["pushover"].update(enabled=True, user_key="user", app_token="token", priority=2)
        with patch("notification.Outbox"):
            fn = Notifier(cfg)._pushover("Door alert: sensor check", "battery low", False)
        with patch("requests.post") as post:
            fn()
        self.assertEqual(post.call_args.kwargs["data"]["priority"], 0)

    def test_ntfy_emergency_priority_and_bearer(self):
        from notification import Notifier
        cfg = config()
        cfg["ntfy"].update(enabled=True, url="http://example.invalid/topic", token="abc",
                           priority=5)
        with patch("notification.Outbox"):
            fn = Notifier(cfg)._ntfy("Door alert", "open", True)
        with patch("requests.post") as post:
            fn()
        self.assertEqual(post.call_args.kwargs["headers"]["Priority"], "5")
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer abc")

    def test_health_routing(self):
        from notification_policy import NotificationPolicy
        cfg = config()
        cfg["pushover"]["enabled"] = cfg["ntfy"]["enabled"] = True
        p = NotificationPolicy.from_config(cfg)
        self.assertEqual(p.routes("alarm.triggered"), ("pushover", "ntfy"))
        self.assertEqual(p.routes("health.status"), ())
        self.assertEqual(p.routes("unknown"), ())


class BluetoothTests(unittest.TestCase):
    def setUp(self):
        import types
        import sys
        for mod in ("evdev", "pyudev"):
            sys.modules.setdefault(mod, types.ModuleType(mod))
        sys.modules["evdev"].ecodes = types.SimpleNamespace(KEY_VOLUMEUP=115, KEY_ENTER=28,
                                                            EV_KEY=1)
        sys.modules["evdev"].InputDevice = Mock()
        sys.modules["evdev"].list_devices = Mock(return_value=[])
        sys.modules["pyudev"].Monitor = Mock()
        sys.modules["pyudev"].Context = Mock()
        import bt_button
        self.bt = bt_button

    def test_requires_device_identity(self):
        with self.assertRaises(ValueError):
            self.bt.BtButton(lambda *_: None)

    def test_keypress_and_reconnect_share_debounce(self):
        heard = []
        b = self.bt.BtButton(heard.append, uniq="AA:BB", debounce_s=3)
        with patch("time.monotonic", side_effect=[10, 11, 14]):
            b._fire("reconnect"); b._fire("keypress"); b._fire("keypress")
        self.assertEqual(heard, ["reconnect", "keypress"])

    def test_uniq_preferred_over_device_name(self):
        b = self.bt.BtButton(lambda *_: None, uniq="AA:BB", name="Button")
        self.assertTrue(b._matches(Mock(uniq="aa:bb", name="Wrong")))
        self.assertFalse(b._matches(Mock(uniq="cc:dd", name="Button")))

    def test_reconnect_event_generated_on_new_udev_node(self):
        b = self.bt.BtButton(lambda *_: None, uniq="AA:BB")
        b._attach = Mock()
        monitor = Mock()
        monitor.poll.side_effect = [Mock(action="add", device_node="/dev/input/event9"), None]
        b._on_udev(monitor)
        b._attach.assert_called_once_with("/dev/input/event9", fire_on_attach=True)


class YoLinkAdapterTests(unittest.TestCase):
    def setUp(self):
        from yolink_client import YoLink
        self.client = YoLink("client-id", "secret")
        self.client.token = "access-token"
        self.client.devices = {
            "sensor-1": {"token": "device-token", "name": "Front door", "type": "DoorSensor"},
            "siren-1": {"token": "siren-token", "name": "Alarm", "type": "Siren"}}

    def test_get_state_uses_the_device_type(self):
        with patch.object(self.client, "call", return_value={"state": {"state": "open"}}) as c:
            self.client.get_state("sensor-1")
        c.assert_called_once_with("DoorSensor.getState", "sensor-1")

    def test_siren_command_is_alarm_true(self):
        with patch.object(self.client, "call") as call:
            self.client.siren_alarm("siren-1")
        call.assert_called_once_with("Siren.setState", "siren-1", {"state": {"alarm": True}})

    def test_missing_device_rejected_before_http(self):
        from yolink_client import YoLinkError
        with patch.object(self.client.http, "post") as post:
            with self.assertRaises(YoLinkError):
                self.client.call("DoorSensor.getState", "missing")
            post.assert_not_called()

    def test_device_call_sends_access_token_and_device_token(self):
        reply = Mock()
        reply.json.return_value = {"code": "000000", "data": {"state": "open"}}
        with patch.object(self.client.http, "post", return_value=reply) as post:
            result = self.client.call("DoorSensor.getState", "sensor-1")
        self.assertEqual(result, {"state": "open"})
        self.assertEqual(post.call_args.kwargs["json"]["token"], "device-token")
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer access-token")

    def test_refresh_falls_back_to_client_credentials(self):
        from yolink_client import YoLinkError
        self.client.refresh_token = "refresh"
        with patch.object(self.client, "_token_request",
                          side_effect=[YoLinkError("bad refresh"), None]) as req:
            self.assertEqual(self.client.renew_token(), "client_credentials")
            self.assertEqual(req.call_count, 2)


class MqttAdapterTests(unittest.TestCase):
    def link(self):
        from link_manager import MqttLink
        events, client = queue.Queue(), Mock()
        with patch("paho.mqtt.client.Client", return_value=client):
            MqttLink(17, config(), "token", "home-1", events)
        return events, client

    def test_wildcard_subscription_and_generation_tag(self):
        events, client = self.link()
        client.connect_async.assert_called_once_with("api.yosmart.com", 8003, keepalive=60)
        client.on_connect(client, None, None, Mock(is_failure=False), None)
        client.subscribe.assert_called_once_with("yl-home/home-1/+/report", qos=0)
        self.assertEqual(events.get_nowait(), ("mqtt_up", 17, None))
        payload = {"deviceId": "sensor-1", "event": "DoorSensor.Alert", "data": {"state": "open"}}
        client.on_message(client, None, Mock(payload=json.dumps(payload).encode()))
        self.assertEqual(events.get_nowait(), ("report", 17, payload))

    def test_malformed_payload_ignored(self):
        events, client = self.link()
        client.on_message(client, None, Mock(payload=b"bad json"))
        self.assertTrue(events.empty())

    def test_disconnect_is_queued_not_handled_on_the_callback(self):
        events, client = self.link()
        client.on_disconnect(client, None, None, "connection lost", None)
        self.assertEqual(events.get_nowait()[:2], ("mqtt_down", 17))


if __name__ == "__main__":
    unittest.main()
