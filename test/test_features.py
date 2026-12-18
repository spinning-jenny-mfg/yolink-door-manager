"""Features, black box: groups and buttons from the config file, the
ARMED/AUTO switch and its LED, early bypass, sensor health and the sensor
check, the health channel, the LEDs and Kuma with several groups.

The rules tested here are in docs/DESIGN.md.
"""
import datetime as dt
import unittest
from unittest.mock import patch

import stubs  # noqa: F401
from stubs import config, example_text
from harness import System, FakeYoLink, H
from config import ConfigError
from events import INSIDE_BUTTON, ARM_SWITCH
from harness import PORCH
from groups import GroupConfig
from policy import Schedule, ARMED, BYPASS, STANDBY

D = lambda h, m=0, day=11: dt.datetime(2026, 12, day, h, m)
BOTH = frozenset({INSIDE_BUTTON, PORCH})

GROUPS = """
[outside_button.porch]
uniq = AA:BB:CC:DD:EE:01
bypass_minutes = 10

[group.entry]
sensors = front, study
dnd_start = 07:00
dnd_end = 21:00
preflight_min = 20
bypass_inputs = inside_button, porch

[group.perimeter]
sensors = back, garage
dnd_start = 23:00
dnd_end = 05:00
preflight_min = 20
bypass_inputs =
"""

# Turns on the example's [arm_switch] section.
SWITCH = {"enabled = false\n\n[logging]": "enabled = true\n\n[logging]"}


def _example_entry():
    t = example_text()
    return t[t.index("[group.entry]"):t.index("[link]")]


def text(*extra, **replace):
    """The example config with its own [group.entry] taken out, so a test can
    define the groups (`extra`), and any `replace` edits applied."""
    t = example_text().replace(_example_entry(), "")
    for old, new in replace.items():
        assert old in t + "".join(extra), old
        t = t.replace(old, new)
    extra = "".join(extra)
    for old, new in replace.items():
        extra = extra.replace(old, new)
    return t + extra


def entry(sensors=("front",), **kw):
    kw.setdefault("bypass_inputs", BOTH)
    kw.setdefault("bypass_minutes", 15)
    kw.setdefault("manual_arm", ARM_SWITCH)
    return GroupConfig("entry", tuple(sensors), "siren-1", Schedule(H(22), H(6)), **kw)


def perimeter(sensors=("back",), **kw):
    kw.setdefault("manual_arm", ARM_SWITCH)
    return GroupConfig("perimeter", tuple(sensors), "siren-1", Schedule(H(22), H(6)), **kw)


# ---------------------------------------------------------------------------
# 1. Groups from the config file
# ---------------------------------------------------------------------------

class GroupConfigTests(unittest.TestCase):
    def test_each_group_states_its_own_behavior(self):
        cfg = config(text(GROUPS))
        entry_g, perim = cfg["groups"]
        self.assertEqual((entry_g.name, entry_g.sensors), ("entry", ("front", "study")))
        self.assertEqual((entry_g.schedule.start, entry_g.schedule.end), (H(7), H(21)))
        self.assertEqual(entry_g.bypass_inputs, BOTH)
        self.assertEqual((entry_g.bypass_timer, entry_g.bypass_minutes), (True, 15))
        self.assertEqual(cfg["outside_buttons"][0]["bypass_minutes"], 10)
        self.assertEqual((perim.schedule.start, perim.schedule.end), (H(23), H(5)))
        self.assertEqual(perim.bypass_inputs, frozenset())
        self.assertIsNone(entry_g.manual_arm)                       # no switch configured

    def test_siren_and_trigger_events_are_the_same_for_every_group(self):
        cfg = config(text(GROUPS))
        for g in cfg["groups"]:
            self.assertEqual(g.siren_id, "siren-1")
            self.assertEqual(g.trigger_events, frozenset(cfg["trigger_events"]))

    def test_a_missing_group_setting_names_the_group_and_the_setting(self):
        for line, setting in (("dnd_start = 23:00\n", "dnd_start"),
                              ("preflight_min = 20\nbypass_inputs =\n", "preflight_min"),
                              ("bypass_minutes = 10\n", "bypass_minutes")):
            with self.subTest(setting):
                with self.assertRaises(ConfigError) as e:
                    config(text(GROUPS.replace(line, "bypass_inputs =\n" if "bypass_inputs"
                                               in line else "")))
                self.assertIn(setting, str(e.exception))

    def test_a_group_without_buttons_needs_no_button_settings(self):
        cfg = config(text(GROUPS, """
[group.side]
sensors = side
dnd_start = 07:00
dnd_end = 21:00
preflight_min = 0
"""))
        side = cfg["groups"][2]
        self.assertEqual((side.bypass_inputs, side.preflight_min), (frozenset(), 0))

    def test_exactly_one_group_may_list_the_inside_button(self):
        with self.assertRaises(ConfigError) as e:
            config(text(GROUPS.replace("bypass_inputs =\n", "bypass_inputs = inside_button\n")))
        self.assertIn("entry, perimeter all list inside_button", str(e.exception))
        with self.assertRaises(ConfigError) as e:
            config(text(GROUPS.replace("bypass_inputs = inside_button, porch",
                                       "bypass_inputs = porch")))
        self.assertIn("no group lists inside_button", str(e.exception))

    def test_inside_bypass_time_is_global_one_button_one_set_of_leds(self):
        cfg = config(text(GROUPS, **{"timer_minutes = 15": "timer_minutes = 7"}))
        self.assertEqual({g.bypass_minutes for g in cfg["groups"]}, {7})
        self.assertEqual((cfg["bypass_timer"], cfg["bypass_minutes"]), (True, 7))

    def test_untimed_inside_bypass_needs_no_minutes(self):
        cfg = config(text(GROUPS, **{"timer_enabled = true\ntimer_minutes = 15":
                                     "timer_enabled = false"}))
        self.assertFalse(cfg["groups"][0].bypass_timer)

    def test_inside_button_settings_required(self):
        for edit in ({"timer_enabled = true\n": ""}, {"timer_minutes = 15\n": ""},
                     {"timer_minutes = 15": "timer_minutes = 0"}):
            with self.subTest(edit):
                with self.assertRaises(ConfigError) as e:
                    config(text(GROUPS, **edit))
                self.assertIn("[inside_button]", str(e.exception))

    def test_switch_arms_every_group_unless_a_group_opts_out(self):
        cfg = config(text(GROUPS + "manual_arm = false\n", **SWITCH))
        entry_g, perim = cfg["groups"]
        self.assertEqual((entry_g.manual_arm, perim.manual_arm), (ARM_SWITCH, None))

    def test_sensor_in_two_groups_rejected(self):
        with self.assertRaises(ConfigError):
            config(text(GROUPS.replace("back, garage", "back, study")))

    def test_unknown_button_rejected_with_the_known_names(self):
        with self.assertRaises(ConfigError) as e:
            config(text(GROUPS.replace("inside_button, porch", "inside_button, proch")))
        self.assertIn("proch", str(e.exception))
        self.assertIn("inside_button, porch", str(e.exception))

    def test_group_needs_sensors(self):
        with self.assertRaises(ConfigError):
            config(text(GROUPS.replace("sensors = back, garage", "sensors =")))

    def test_bad_group_time_names_the_section(self):
        with self.assertRaises(ConfigError) as e:
            config(text(GROUPS.replace("23:00", "23:61")))
        self.assertIn("group.perimeter", str(e.exception))

    def test_sensor_lists_split_on_commas_spaces_or_new_lines(self):
        for value in ("a, b,c", "a b c", "a,\n    b\n    c"):
            cfg = config(text(GROUPS.replace("sensors = front, study", f"sensors = {value}")))
            self.assertEqual(cfg["groups"][0].sensors, ("a", "b", "c"), value)

    def test_switch_is_off_unless_enabled(self):
        self.assertFalse(config()["arm_switch"]["enabled"])
        self.assertTrue(config(text(GROUPS, **SWITCH))["arm_switch"]["enabled"])

    def test_sensor_check_time(self):
        self.assertEqual(config()["sensor_check_time"], H(16))      # the example's
        off = config(text(GROUPS, **{"time = 16:00": "time ="}))
        self.assertIsNone(off["sensor_check_time"])
        with self.assertRaises(ConfigError):
            config(text(GROUPS, **{"time = 16:00": "time = 4pm"}))

    def test_the_example_files_commented_group_works_when_uncommented(self):
        lines, on = [], False
        for line in example_text().splitlines():   # keeps the example's own entry group
            on = on or line.startswith("# [group.")
            if on and line.startswith("# "):
                line = line[2:]
            elif on and not line.strip():
                on = False
            lines.append(line)
        groups = {g.name: g for g in config("\n".join(lines))["groups"]}
        self.assertEqual(set(groups), {"entry", "perimeter"})
        self.assertEqual(groups["perimeter"].schedule.describe(), "DND 08:00-20:30")

    def test_groups_from_config_run_end_to_end(self):
        s = System(cfg=config(text(GROUPS)), wall=D(22, 30))     # both armed (DND 7-21)
        s.press()
        self.assertEqual(s.ctl.status(), {"entry": BYPASS, "perimeter": ARMED})
        s.report("study")
        self.assertEqual(s.sirens(), 0)
        s.report("garage")
        self.assertEqual(s.sirens(), 1)


class HealthChannelTests(unittest.TestCase):
    """[notify.health]: the maintainer's channels, independent of the alarm channels."""
    NTFY = {"ntfy = false\nntfy_url   =                ; e.g. https://ntfy.sh/your-secret-topic":
            "ntfy = true\nntfy_url = https://ntfy.invalid/maintainer"}
    ALARM_NTFY = {"[notify.ntfy]\nenabled = false": "[notify.ntfy]\nenabled = true",
                  "url   =                     ; e.g. https://ntfy.sh/your-secret-alarm-topic":
                  "url = https://ntfy.invalid/maintainer"}

    def cfg(self, **edits):
        return config(text(GROUPS, **edits))

    def test_parsed(self):
        cfg = self.cfg(**self.NTFY)
        h = cfg["health"]
        self.assertEqual((h["ntfy"], h["url"], h["priority"], h["sms_to"]),
                         (True, "https://ntfy.invalid/maintainer", 3, []))
        self.assertFalse(config()["health"]["ntfy"])

    def test_ntfy_needs_a_url(self):
        with self.assertRaises(ConfigError):
            self.cfg(**{"ntfy = false\nntfy_url": "ntfy = true\nntfy_url"})

    def test_may_share_the_alarm_topic(self):
        cfg = self.cfg(**self.NTFY, **self.ALARM_NTFY)
        self.assertEqual(cfg["health"]["url"], cfg["ntfy"]["url"])

    def test_health_sms_uses_the_sms_account_with_alarm_texts_off(self):
        cfg = self.cfg(**{"sms_to =                    ;": "sms_to = +15551230000 ;",
                          "textbelt_key =\n": "textbelt_key = KEY\n"})
        self.assertEqual(cfg["health"]["sms_to"], ["+15551230000"])
        self.assertFalse(cfg["sms"]["enabled"])

    def test_health_sms_needs_the_account(self):
        with self.assertRaises(ConfigError) as e:
            self.cfg(**{"sms_to =                    ;": "sms_to = +15551230000 ;"})
        self.assertIn("textbelt_key", str(e.exception))

    def test_health_sms_numbers_checked(self):
        with self.assertRaises(ConfigError) as e:
            self.cfg(**{"sms_to =                    ;": "sms_to = 5551230000 ;",
                        "textbelt_key =\n": "textbelt_key = KEY\n"})
        self.assertIn("[notify.health] sms_to", str(e.exception))

    def test_posts_to_the_topic_and_texts_the_numbers(self):
        from notification import HealthNotifier
        cfg = self.cfg(**self.NTFY, **{"sms_to =                    ;": "sms_to = +15551230000 ;",
                                       "textbelt_key =\n": "textbelt_key = KEY\n"})
        n = HealthNotifier(cfg)
        self.assertEqual(n.describe(), "ntfy, sms")
        with patch("requests.post") as post:
            post.return_value.json.return_value = {"success": True}
            n.send("Door alert: sensor check", "Study battery low (1/4)")
            n.wait(5)
        urls = sorted(c.args[0] for c in post.call_args_list)
        self.assertEqual(urls, ["https://ntfy.invalid/maintainer", "https://textbelt.com/text"])
        sms = next(c for c in post.call_args_list if "textbelt" in c.args[0])
        self.assertEqual(sms.kwargs["data"]["phone"], "+15551230000")

    def test_alarms_and_health_are_independent(self):
        from notification import Notifier, HealthNotifier
        cfg = self.cfg(**self.NTFY)                      # health on, alarm ntfy off
        self.assertNotIn("ntfy", Notifier(cfg).channels)
        self.assertEqual(HealthNotifier(cfg).describe(), "ntfy")

    def test_test_sensors_notify_uses_the_health_channel(self):
        from door_alert import test_sensors
        yl = FakeYoLink(sensors=("front", "study", "back", "garage"))
        with patch("requests.post") as post:
            test_sensors(self.cfg(**self.NTFY), notify=True, yl=yl, out=lambda *_: None)
        self.assertEqual(post.call_args.args[0], "https://ntfy.invalid/maintainer")


class OutsideButtonConfigTests(unittest.TestCase):
    """The master group (entry) has the inside button and the porch button; the
    porch button is shared with the back door; the garage button gives the
    side door a short entry bypass that only its timer ends."""
    HOUSE = """
[outside_button.porch]
uniq = AA:BB:CC:DD:EE:01
bypass_minutes = 10

[outside_button.garage]
name = Shutter2
debounce_s = 5
bypass_minutes = 2

[group.entry]
sensors = front
dnd_start = 22:00
dnd_end = 06:00
preflight_min = 20
bypass_inputs = inside_button, porch

[group.back]
sensors = back
dnd_start = 22:00
dnd_end = 06:00
preflight_min = 20
bypass_inputs = porch

[group.side]
sensors = side
dnd_start = 22:00
dnd_end = 06:00
preflight_min = 20
bypass_inputs = garage
"""

    def house(self):
        return System(cfg=config(text(self.HOUSE)), wall=D(12))

    def test_named_buttons_parsed(self):
        cfg = config(text(self.HOUSE))
        self.assertEqual([b["name"] for b in cfg["outside_buttons"]], ["porch", "garage"])
        self.assertEqual(cfg["outside_buttons"][1],
                         {"name": "garage", "uniq": "", "device_name": "Shutter2",
                          "debounce_s": 5, "bypass_minutes": 2})

    def test_a_button_needs_its_identity_and_time(self):
        for old, where in (("uniq = AA:BB:CC:DD:EE:01\n", "outside_button.porch"),
                           ("bypass_minutes = 2\n", "[outside_button.garage] needs bypass_minutes")):
            with self.subTest(where):
                with self.assertRaises(ConfigError) as e:
                    config(text(self.HOUSE.replace(old, "")))
                self.assertIn(where, str(e.exception))

    def test_button_names_are_plain(self):
        with self.assertRaises(ConfigError):
            config(text(self.HOUSE.replace("[outside_button.porch]", "[outside_button.front porch]")))

    def test_at_most_one_outside_button_per_group(self):
        with self.assertRaises(ConfigError) as e:
            config(text(self.HOUSE.replace("bypass_inputs = inside_button, porch",
                                           "bypass_inputs = inside_button, porch, garage")))
        self.assertIn("at most one", str(e.exception))

    def test_porch_bypasses_both_its_groups_and_the_leds_go_green(self):
        s = self.house()
        s.press_outside(button="porch")
        self.assertEqual(s.ctl.status(), {"entry": BYPASS, "back": BYPASS, "side": ARMED})
        self.assertEqual(s.display.mode, BYPASS)

    def test_only_the_inside_button_re_arms_and_only_the_master_group(self):
        s = self.house()
        s.press_outside(button="porch")
        s.step(1)
        s.press_outside(button="porch")              # never re-arms
        self.assertEqual(s.mode("entry"), BYPASS)
        s.press()                                    # inside: entry only
        self.assertEqual(s.ctl.status(), {"entry": ARMED, "back": BYPASS, "side": ARMED})
        self.assertEqual(s.display.mode, ARMED)
        s.step(10 * 60)                              # back: its timer
        self.assertEqual(s.mode("back"), ARMED)

    def test_the_short_side_button_ends_only_by_its_timer_and_isnt_shown(self):
        s = self.house()
        s.press_outside(button="garage")
        self.assertEqual(s.ctl.status(), {"entry": ARMED, "back": ARMED, "side": BYPASS})
        self.assertEqual(s.display.mode, ARMED)      # the LEDs are the entry's
        s.press()                                    # inside: bypasses entry, not side
        self.assertEqual(s.ctl.status(), {"entry": BYPASS, "back": ARMED, "side": BYPASS})
        s.step(2 * 60 - 1)
        self.assertEqual(s.mode("side"), BYPASS)
        s.step(2)
        self.assertEqual(s.mode("side"), ARMED)

    def test_shared_button_time_is_the_buttons(self):
        s = self.house()
        s.press_outside(button="porch")
        s.step(10 * 60 - 1)
        self.assertEqual(s.ctl.status()["back"], BYPASS)
        s.step(2)
        self.assertEqual(s.ctl.status(), {"entry": ARMED, "back": ARMED, "side": ARMED})


# ---------------------------------------------------------------------------
# 2. The ARMED/AUTO switch
# ---------------------------------------------------------------------------

class SwitchTests(unittest.TestCase):
    def setUp(self):
        self.s = System(groups=[entry(), perimeter()], wall=D(23))   # inside DND
        self.assertEqual(self.s.ctl.status(), {"entry": STANDBY, "perimeter": STANDBY})

    def test_switch_to_armed_inside_dnd_arms_connects_and_checks(self):
        with self.assertLogs("door_alert", "INFO") as logs:
            self.s.switch(True)
        self.assertEqual(self.s.ctl.status(), {"entry": ARMED, "perimeter": ARMED})
        self.assertTrue(any("-> ARMED (switch set to ARMED)" in m for m in logs.output))
        self.assertTrue(self.s.link_open)
        self.s.yl.door["back"] = "open"
        self.s.link_up()                 # state check on connect
        self.assertEqual(self.s.sirens(), 1)

    def test_switch_to_auto_inside_dnd_goes_to_standby_and_releases_the_link(self):
        self.s.switch(True)
        self.s.link_up()
        with self.assertLogs("door_alert", "INFO") as logs:
            self.s.switch(False)
        self.assertEqual(self.s.mode("entry"), STANDBY)
        self.assertTrue(any("switch set to AUTO, inside DND" in m for m in logs.output))
        self.assertFalse(self.s.link_open)

    def test_bypass_overrides_manual_arm(self):
        self.s.switch(True)
        self.s.link_up()
        self.s.press()
        self.assertEqual(self.s.mode("entry"), BYPASS)
        self.s.report("front")
        self.assertEqual(self.s.sirens(), 0)
        self.s.press()
        self.assertEqual(self.s.mode("entry"), ARMED)

    def test_outside_button_overrides_manual_arm(self):
        self.s.switch(True)
        self.s.link_up()
        self.s.press_outside()
        self.assertEqual(self.s.mode("entry"), BYPASS)

    def test_bypass_timer_ends_back_in_manual_arm(self):
        self.s.switch(True)
        self.s.link_up()
        self.s.press()
        self.s.step(15 * 60 + 1)
        self.assertEqual(self.s.mode("entry"), ARMED)

    def test_switch_to_auto_during_a_bypass_inside_dnd(self):
        self.s.switch(True)
        self.s.press()
        self.s.switch(False)
        self.assertEqual(self.s.mode("entry"), STANDBY)

    def test_dnd_starting_with_switch_at_armed_changes_nothing(self):
        s = System(groups=[entry()], wall=D(21, 50))
        s.switch(True)
        s.press()
        s.at(D(22))
        self.assertEqual(s.mode("entry"), BYPASS)   # bypass carries on into DND
        s.step(15 * 60)
        self.assertEqual(s.mode("entry"), ARMED)    # and ends in manual arm
        self.assertTrue(s.link_open)

    def test_outside_dnd_the_switch_has_no_visible_effect(self):
        s = System(groups=[entry()], wall=D(12))
        s.switch(True)
        s.switch(False)
        self.assertEqual(s.mode("entry"), ARMED)
        self.assertTrue(s.link_open)

    def test_switch_returning_to_auto_at_dnd_end_keeps_the_group_armed(self):
        s = System(groups=[entry(preflight_min=0)], wall=D(5, 50, 12))
        s.switch(True)
        s.at(D(6, 0, 12))
        s.switch(False)
        self.assertEqual(s.mode("entry"), ARMED)

    def test_group_that_opts_out_ignores_the_switch(self):
        s = System(groups=[entry(), perimeter(manual_arm=None)], wall=D(23))
        s.switch(True)
        self.assertEqual(s.ctl.status(), {"entry": ARMED, "perimeter": STANDBY})

    def test_no_preflight_while_manually_armed(self):
        s = System(groups=[entry()], wall=D(5, 30, 12))
        s.switch(True)
        s.link_up()
        s.yl.reads.clear()
        s.at(D(5, 45, 12)); s.settle()
        self.assertNotIn("hub-1", s.yl.reads)        # no pre-flight sensor check


class SwitchLedTests(unittest.TestCase):
    def test_led_follows_what_the_software_reads(self):
        s = System(groups=[entry()], wall=D(23))
        self.assertFalse(s.display.switch_led)
        s.switch(True)
        self.assertTrue(s.display.switch_led)
        s.switch(False)
        self.assertFalse(s.display.switch_led)

    def test_led_stays_lit_during_a_bypass(self):
        s = System(groups=[entry()], wall=D(23))
        s.switch(True)
        s.link_up()
        s.press()
        self.assertEqual((s.display.mode, s.display.switch_led), (BYPASS, True))


class ArmSwitchInputTests(unittest.TestCase):
    """The GPIO adapter: a level, polled, posted on a stable change."""

    def make(self):
        from inputs import ArmSwitch
        from runtime import EventQueue

        class Pin:
            is_pressed = False

            def __init__(self, pin, pull_up):
                self.pin, self.pull_up = pin, pull_up

            def close(self):
                pass

        q = EventQueue()
        sw = ArmSwitch(q, button_class=Pin)
        return sw, q

    def drain(self, q):
        out = []
        while not q.empty():
            out.append(q.get_nowait())
        return out

    def test_first_reading_posted_at_once(self):
        sw, q = self.make()
        self.assertEqual((sw.button.pin, sw.button.pull_up), (12, True))  # ARMED = to ground
        sw.poll()
        self.assertEqual(self.drain(q), [("switch", False, None)])

    def test_change_needs_two_equal_readings(self):
        sw, q = self.make()
        sw.poll(); self.drain(q)
        sw.button.is_pressed = True
        sw.poll()
        self.assertEqual(self.drain(q), [])
        sw.poll()
        self.assertEqual(self.drain(q), [("switch", True, None)])

    def test_a_single_bounce_is_ignored(self):
        sw, q = self.make()
        sw.poll(); self.drain(q)
        sw.button.is_pressed = True
        sw.poll()
        sw.button.is_pressed = False
        sw.poll(); sw.poll()
        self.assertEqual(self.drain(q), [])


class InsideButtonInputTests(unittest.TestCase):
    def test_a_press_is_queued_as_a_gpio_button_event(self):
        from inputs import InsideButton
        from runtime import EventQueue

        class Pin:
            def __init__(self, pin, pull_up, bounce_time):
                self.pin, self.pull_up = pin, pull_up
                self.when_pressed = None

        q = EventQueue()
        b = InsideButton(q, button_class=Pin)
        self.assertEqual((b.button.pin, b.button.pull_up), (26, True))
        b.button.when_pressed()
        self.assertEqual(q.get_nowait(), ("button", "gpio", None))


class EarlyBypassTests(unittest.TestCase):
    """Inside DND a press is ignored, unless its timed bypass would outlast DND:
    then the bypass starts at once and only the rest is left after DND ends.
    (Usual setup: DND 22:00-06:00, inside 15 min, outside 10 min, pre-flight 20.)"""

    def system(self, at=D(5, 55, 12), **kw):
        s = System(wall=D(23), **kw)
        s.at(at)
        s.link_up()                      # the pre-flight connection, if one was opened
        return s

    def test_inside_press_5_min_before_dnd_ends_gives_10_min_after(self):
        s = self.system()
        s.press()
        self.assertEqual((s.mode(), s.display.mode), (BYPASS, BYPASS))   # green at once
        s.at(D(6, 0, 12))
        self.assertEqual(s.mode(), BYPASS)
        s.at(D(6, 9, 12))
        self.assertEqual(s.mode(), BYPASS)
        s.at(D(6, 10, 12))
        self.assertEqual(s.mode(), ARMED)

    def test_outside_press_5_min_before_dnd_ends_gives_5_min_after(self):
        s = self.system()
        s.press_outside()
        self.assertEqual(s.mode(), BYPASS)
        s.at(D(6, 4, 12))
        self.assertEqual(s.mode(), BYPASS)
        s.at(D(6, 5, 12))
        self.assertEqual(s.mode(), ARMED)

    def test_a_press_whose_bypass_would_end_inside_dnd_is_ignored(self):
        s = self.system(at=D(5, 40, 12))         # 20 min left, 15 min bypass
        with self.assertLogs("door_alert", "INFO") as logs:
            s.press()
        self.assertEqual(s.mode(), STANDBY)
        self.assertTrue(any("would end before DND does" in m for m in logs.output))

    def test_untimed_bypass_gets_no_early_start(self):
        s = self.system(at=D(5, 59, 12), bypass_timer=False)
        s.press()
        self.assertEqual(s.mode(), STANDBY)
        s.at(D(6, 0, 12))
        self.assertEqual(s.mode(), ARMED)

    def test_the_bypass_connects_the_link(self):
        s = System(wall=D(23), preflight_min=0)
        s.at(D(5, 55, 12))
        self.assertFalse(s.link_open)
        s.press()
        self.assertTrue(s.link_open)

    def test_inside_button_again_goes_back_to_standby_and_dnd_end_arms(self):
        s = self.system()
        s.settle()
        hub_reads = s.yl.reads.count("hub-1")
        s.press()
        s.press()
        self.assertEqual((s.mode(), s.display.mode), (STANDBY, STANDBY))
        s.step(1); s.settle()
        self.assertEqual(s.yl.reads.count("hub-1"), hub_reads)   # pre-flight not repeated
        self.assertTrue(s.link_open)                              # pre-flight still wants it
        s.at(D(6, 0, 12))
        self.assertEqual(s.mode(), ARMED)

    def test_doors_ignored_during_the_bypass_and_checked_when_it_ends(self):
        s = self.system()
        s.press()
        s.report()
        s.at(D(6, 5, 12))
        s.report()
        self.assertEqual(s.sirens(), 0)
        s.yl.door["sensor-1"] = "open"
        s.at(D(6, 10, 12))               # re-arms: door check finds it open
        self.assertEqual(s.sirens(), 1)

    def test_outside_press_tops_up_an_early_bypass(self):
        s = self.system()
        s.press_outside()                # until 06:05
        s.at(D(5, 58, 12))
        s.press_outside()                # 7 min left < 10: until 06:08
        s.at(D(6, 7, 12))
        self.assertEqual(s.mode(), BYPASS)
        s.at(D(6, 8, 12))
        self.assertEqual(s.mode(), ARMED)

    def test_switch_to_armed_during_it_makes_it_an_ordinary_bypass(self):
        s = System(groups=[GroupConfig("entry", ("sensor-1",), "siren-1",
                                       Schedule(H(22), H(6)), bypass_inputs=BOTH,
                                       bypass_minutes=15,
                                       manual_arm=ARM_SWITCH)], wall=D(23))
        s.at(D(5, 55, 12))
        s.press()
        s.switch(True)
        self.assertEqual(s.mode("entry"), BYPASS)
        s.press()                        # watched now: the press re-arms
        self.assertEqual(s.mode("entry"), ARMED)

    def test_a_long_early_bypass_still_gets_the_preflight_check(self):
        s = self.system(at=D(5, 25, 12), bypass_minutes=45)   # 35 min left, 45 min bypass
        s.press()
        self.assertEqual(s.mode(), BYPASS)
        s.yl.reads.clear()
        s.at(D(5, 40, 12)); s.settle()   # the pre-flight window opens
        self.assertIn("hub-1", s.yl.reads)

    def test_seconds_to_end(self):
        sched = Schedule(H(22), H(6))
        self.assertEqual(sched.seconds_to_end(dt.datetime(2026, 12, 12, 5, 55, 30)), 270)


# ---------------------------------------------------------------------------
# 3. Sensor health
# ---------------------------------------------------------------------------

def health_system(**kw):
    kw.setdefault("groups", [entry(sensors=("front", "study"), preflight_min=20)])
    kw.setdefault("sensor_check_time", H(16))
    kw.setdefault("wall", D(12))
    return System(**kw)


class SweepTests(unittest.TestCase):
    def test_startup_check_reads_every_device_and_pushes_nothing(self):
        s = System(groups=[entry(sensors=("front", "study"))], settle=False)
        s.yl.battery["study"] = 1
        s.settle()
        self.assertEqual(sorted(set(s.yl.reads)), ["front", "hub-1", "siren-1", "study"])
        self.assertEqual(s.pushes("sensor check"), [])

    def test_one_call_per_step_and_only_when_the_queue_is_empty(self):
        s = health_system()
        s.at(D(16))                      # also runs the regular door check
        calls = []
        for _ in range(4):               # hub, siren, front, study
            calls.append(len(s.yl.reads))
            s.step()
        self.assertEqual([b - a for a, b in zip(calls, calls[1:])], [1, 1, 1])
        with s._clock():                 # an event waiting: no sweep call this step
            s.events.put(("button", "gpio", None))
            n = len(s.yl.reads)
            s.ctl.step()
        self.assertEqual(len(s.yl.reads), n)

    def test_daily_check_pushes_faults_not_urgent(self):
        s = health_system()
        s.yl.battery["study"] = 1
        s.at(D(16))
        s.settle()
        (title, msg, urgent), = s.pushes("sensor check")
        self.assertEqual(title, "Door alert: sensor check")
        self.assertEqual(msg, "Study battery low (1/4)")
        self.assertFalse(urgent)

    def test_daily_check_silent_when_all_is_well(self):
        s = health_system()
        s.at(D(16))
        s.settle()
        self.assertEqual(s.pushes("sensor check"), [])

    def test_daily_check_runs_once_a_day(self):
        s = health_system()
        s.yl.battery["study"] = 1
        s.at(D(16)); s.settle()
        s.at(D(17)); s.settle()
        self.assertEqual(len(s.pushes("sensor check")), 1)

    def test_starting_after_the_check_time_waits_for_tomorrow(self):
        s = health_system(wall=D(16, 30))
        s.yl.battery["study"] = 1
        s.at(D(17)); s.settle()
        self.assertEqual(s.pushes("sensor check"), [])
        s.at(D(16, 0, 12)); s.settle()
        self.assertEqual(len(s.pushes("sensor check")), 1)

    def test_fault_nags_at_every_daily_check_and_preflight_until_fixed(self):
        s = health_system()
        s.yl.battery["study"] = 1
        s.at(D(16)); s.settle()          # daily
        s.at(D(5, 40, 12)); s.settle()   # pre-flight (DND ends 06:00)
        s.at(D(16, 0, 12)); s.settle()   # daily again
        self.assertEqual([m for _, m, _ in s.pushes("sensor check")],
                         ["Study battery low (1/4)"] * 3)

    def test_first_clean_check_after_a_fault_pushes_resolved_once(self):
        s = health_system()
        s.yl.battery["study"] = 1
        s.at(D(16)); s.settle()
        s.yl.battery["study"] = 4        # battery changed
        s.at(D(5, 40, 12)); s.settle()
        s.at(D(16, 0, 12)); s.settle()
        self.assertEqual([m for _, m, _ in s.pushes("sensor check")],
                         ["Study battery low (1/4)", "Study: OK again, battery 4/4"])

    def test_preflight_checks_that_groups_sensors(self):
        s = System(groups=[entry(sensors=("front",)), perimeter(sensors=("back",),
                                                                 preflight_min=0)],
                   wall=D(23))
        s.yl.reads.clear()
        s.at(D(5, 40, 12)); s.settle()
        self.assertNotIn("back", s.yl.reads)
        self.assertIn("front", s.yl.reads)

    def test_check_that_cannot_run_is_pushed_and_its_recovery_too(self):
        s = health_system()
        s.yl.api_down = True
        s.yl.token = None
        s.at(D(16)); s.settle()
        s.yl.api_down = False
        s.at(D(16, 0, 12)); s.settle()
        self.assertEqual([m for _, m, _ in s.pushes("sensor check")],
                         ["sensor check couldn't run: YoLink API unreachable",
                          "sensor check is running again"])

    def test_offline_hub_and_unreadable_siren_are_faults(self):
        s = health_system()
        s.yl.online["hub-1"] = False
        s.yl.failing["siren-1"] = "Siren.getState failed: code=000201"
        s.at(D(16)); s.settle()
        (_, msg, _), = s.pushes("sensor check")
        self.assertIn("Hub 1 offline", msg)
        self.assertIn("Siren 1: can't read its state", msg)

    def test_sensor_not_reported_for_too_long_is_silent(self):
        s = health_system(reconcile_min=1000)
        s.yl.last_report("front", hours_ago=6)
        s.at(D(16)); s.settle()          # 10 h by now
        (_, msg, _), = s.pushes("sensor check")
        self.assertEqual(msg, "Front silent 10.0 h")

    def test_sensor_offline(self):
        s = health_system()
        s.yl.online["front"] = False
        s.at(D(16)); s.settle()
        self.assertEqual(s.pushes("sensor check")[0][1], "Front offline")

    def test_unknown_door_state_is_a_fault_not_closed(self):
        s = health_system()
        s.yl.door["front"] = "error"
        s.at(D(16)); s.settle()
        self.assertEqual(s.pushes("sensor check")[0][1], "Front state unknown (error)")
        self.assertEqual(s.sirens(), 0)

    def test_sensor_check_goes_to_the_maintainer_never_the_caregiver(self):
        s = health_system()
        s.yl.battery["study"] = 1
        s.at(D(16)); s.settle()
        self.assertEqual(len(s.pushes("sensor check")), 1)          # health channel
        self.assertEqual(s.alarms(), [])                            # alarm channels

    def test_without_a_health_channel_nothing_is_pushed(self):
        s = health_system()
        s.health_notifier.enabled = False
        s.yl.battery["study"] = 1
        s.at(D(16)); s.settle()
        self.assertEqual((s.pushes(), s.alarms()), ([], []))

    def test_notify_off_still_checks_but_does_not_push(self):
        s = health_system(sensor_check_notify=False)
        s.yl.battery["study"] = 1
        s.yl.reads.clear()
        s.at(D(16)); s.settle()
        s.at(D(5, 40, 12)); s.settle()   # pre-flight too
        self.assertIn("study", s.yl.reads)
        self.assertEqual(s.pushes("sensor check"), [])


class KumaHealthTests(unittest.TestCase):
    def system(self, **kw):
        kw.setdefault("groups", [entry(sensors=("front", "study"))])
        return System(hb_enabled=True, hb_mode="kuma", hb_url="http://kuma.invalid/push",
                      **kw)

    def last(self, s):
        return s.outbox.urls()[-1]

    def test_every_check_reads_only_the_hub_and_the_siren(self):
        s = self.system(reconcile_min=1000)
        s.yl.reads.clear()
        s.step(5 * 60)
        self.assertEqual(s.yl.reads, ["hub-1", "siren-1"])

    def test_each_sensor_reported_by_name(self):
        s = self.system()
        s.yl.battery["study"] = 1
        s.yl.online["front"] = False
        s.step(5 * 60)                   # the state check reads both doors
        self.assertIn("Front+offline%3B+Study+battery+low+%281%2F4%29", self.last(s))

    def test_battery_from_an_mqtt_report(self):
        s = self.system(reconcile_min=1000)   # nothing but the report says so
        s.report("front", state="closed", event="DoorSensor.Report", battery=1)
        s.step(5 * 60)
        self.assertIn("Front+battery+low", self.last(s))

    def test_silence_judged_while_listening(self):
        s = self.system(silent_max_min=60)
        s.yl.last_report("front", hours_ago=0.5)
        s.report("study", state="closed", event="DoorSensor.Report")
        s.step(5 * 60)
        self.assertNotIn("silent", self.last(s))
        s.step(40 * 60)                  # 1 h 10 min since front last reported
        self.assertIn("Front+silent+1.2+h", self.last(s))
        self.assertNotIn("Study+silent", self.last(s))   # heard over MQTT

    def test_an_mqtt_report_clears_silence(self):
        s = self.system(silent_max_min=60)
        s.yl.last_report("front", hours_ago=2)
        s.step(5 * 60)
        self.assertIn("Front+silent", self.last(s))
        s.report("front", state="closed", event="DoorSensor.Report")
        s.step(5 * 60)
        self.assertNotIn("silent", self.last(s))

    def test_no_false_silence_while_nothing_is_listening(self):
        """With the link down, the sensor isn't heard from, but that isn't a
        fault: only a read or a live link can tell."""
        s = self.system(wall=D(21), silent_max_min=60)
        s.yl.last_report("front", hours_ago=0.2)
        s.at(D(22))                      # DND (22-06): link released
        s.at(D(5, 30, 12))               # 7.5 h unheard, before the pre-flight
        self.assertFalse(s.link_open)
        self.assertNotIn("silent", self.last(s))
        self.assertIn("status=up", self.last(s))

    def test_last_reads_fault_stands_until_the_next_read(self):
        s = self.system(wall=D(21), silent_max_min=60, sensor_check_time=H(3))
        s.yl.last_report("front", hours_ago=0.2)
        s.at(D(22))                      # link released
        s.at(D(3, 0, 12)); s.settle()    # daily check (03:00) finds it silent
        s.step(5 * 60)
        self.assertFalse(s.link_open)
        self.assertIn("Front+silent", self.last(s))


class TestSensorsCommandTests(unittest.TestCase):
    def run_cmd(self, yl, cfg=None):  # noqa
        from door_alert import test_sensors
        lines = []
        ok = test_sensors(cfg or config(text(GROUPS)), notify=False, yl=yl, out=lines.append)
        return ok, lines

    def yl(self):
        return FakeYoLink(sensors=("front", "study", "back", "garage"))

    def test_full_report_and_ok(self):
        ok, lines = self.run_cmd(self.yl())
        self.assertTrue(ok)
        self.assertEqual(lines[0], "group entry: Front, Study")
        self.assertEqual(lines[1], "group perimeter: Back, Garage")
        self.assertTrue(any(l.strip().startswith("hub") and "OK" in l for l in lines))
        self.assertTrue(any("Study: OK (battery 4/4, last report 10 min ago)" in l
                            for l in lines))
        self.assertEqual(lines[-1], "result: OK")

    def test_fault_makes_it_fail(self):
        yl = self.yl()
        yl.battery["garage"] = 1
        ok, lines = self.run_cmd(yl)
        self.assertFalse(ok)
        self.assertTrue(any("Garage: FAULT: Garage battery low (1/4)" in l for l in lines))
        self.assertEqual(lines[-1], "result: 1 fault(s)")

    def test_api_unreachable(self):
        yl = self.yl()
        yl.api_down = True
        ok, lines = self.run_cmd(yl)
        self.assertFalse(ok)
        self.assertEqual(lines[0], "sensor check couldn't run: YoLink API unreachable")


# ---------------------------------------------------------------------------
# 4. Several groups on the LEDs and in Kuma
# ---------------------------------------------------------------------------

class DisplayTests(unittest.TestCase):
    def test_leds_show_the_master_group_only(self):
        s = System(groups=[entry(), perimeter(bypass_inputs=frozenset())])
        s.press()                        # entry bypassed, perimeter still armed
        self.assertEqual(s.display.mode, BYPASS)
        s.press()
        self.assertEqual(s.display.mode, ARMED)


    def test_fail_when_any_group_needs_the_link_and_it_is_down(self):
        s = System(groups=[entry(), GroupConfig("perimeter", ("back",), "siren-1",
                                                Schedule(H(22), H(6)))], wall=D(12))
        s.link_lost()
        self.assertEqual(s.display.mode, "FAIL")


class MultiGroupKumaTests(unittest.TestCase):
    def test_no_fail_on_the_leds_during_a_standby_preflight(self):
        s = System(groups=[entry()], wall=D(5, 30, 12))
        s.at(D(5, 45, 12))               # pre-flight: link wanted, not yet up
        self.assertTrue(s.link_open)
        self.assertEqual(s.display.mode, STANDBY)

    def test_ok_message_lists_each_groups_mode(self):
        late = GroupConfig("perimeter", ("back",), "siren-1", Schedule(H(23), H(5)))
        s = System(groups=[entry(), late], wall=D(22, 30), hb_enabled=True, hb_mode="kuma",
                   hb_url="http://kuma.invalid/push")
        self.assertIn("OK+%28entry+standby%2C+perimeter+armed%29", s.outbox.urls()[-1])


class QueueWaitTests(unittest.TestCase):
    def test_longest_wait_measured_and_reset(self):
        from runtime import EventQueue
        q = EventQueue()
        with patch("time.monotonic", return_value=100.0):
            q.put(("button", "gpio", None))
        with patch("time.monotonic", return_value=103.5):
            q.get_nowait()
        self.assertEqual(q.take_max_wait(), 3.5)
        self.assertEqual(q.take_max_wait(), 0.0)

    def test_long_wait_logged_by_the_health_check(self):
        s = System(hb_enabled=True, hb_mode="kuma", hb_url="http://kuma.invalid/push")
        with s._clock():
            s.events.put(("button", "gpio", None))
        s.mono += 3
        with self.assertLogs("door_alert", "WARNING") as logs:
            s.step(5 * 60)
        self.assertTrue(any("event queue: an event waited" in m for m in logs.output))


if __name__ == "__main__":
    unittest.main()
