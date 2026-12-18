"""Monitor groups, black box: membership, input routing, the shared link,
per-siren suppression and the incident rule.

Groups are injected as GroupConfig objects here; test_features.py builds the
same objects from [group.*] config sections.
"""
import datetime as dt
import unittest

import stubs  # noqa: F401
from stubs import config
from harness import System, H
from config import ConfigError
from events import INSIDE_BUTTON
from harness import PORCH
from groups import GroupConfig, build_groups
from policy import GroupPolicy, GroupState, Schedule, ARMED, BYPASS, STANDBY

BOTH = frozenset({INSIDE_BUTTON, PORCH})
D = lambda h, m=0, day=11: dt.datetime(2026, 12, day, h, m)


def entry(sensors=("front",), dnd=(H(22), H(6)), **kw):
    kw.setdefault("bypass_inputs", BOTH)
    kw.setdefault("bypass_minutes", 15)
    return GroupConfig("entry", tuple(sensors), "siren-1", Schedule(*dnd), **kw)


def perimeter(sensors=("back", "garage"), dnd=(H(22), H(6)), **kw):
    return GroupConfig("perimeter", tuple(sensors), "siren-1", Schedule(*dnd), **kw)


class MembershipTests(unittest.TestCase):
    def test_study_in_entry_group_disarms_with_front(self):
        """Moving the study into the entry group: one press disarms both."""
        s = System(groups=[entry(sensors=("front", "study")), perimeter()])
        s.press()
        self.assertEqual(s.mode("entry"), BYPASS)
        s.report("front")
        s.report("study")
        self.assertEqual(s.sirens(), 0)
        self.assertEqual(s.mode("perimeter"), ARMED)     # no bypass inputs: unaffected
        s.report("back")
        self.assertEqual(s.sirens(), 1)
        self.assertIn("Back opened", s.alarms()[0])

    def test_study_with_own_hours_is_just_another_group(self):
        study = GroupConfig("study", ("study",), "siren-1", Schedule(H(23), H(5)))
        s = System(groups=[entry(), study], wall=D(22, 30))
        self.assertEqual(s.ctl.status(), {"entry": STANDBY, "study": ARMED})
        s.report("front")
        self.assertEqual(s.sirens(), 0)
        s.report("study")
        self.assertEqual(s.sirens(), 1)
        self.assertIn("Study opened", s.alarms()[0])

    def test_alarm_message_names_the_door_that_opened(self):
        s = System(groups=[entry(sensors=("front", "study"))])
        s.report("study")
        self.assertIn("Study opened", s.alarms()[0])

    def test_unknown_device_ignored(self):
        s = System(groups=[entry()])
        s.report("shed")
        self.assertEqual(s.sirens(), 0)


class InputRoutingTests(unittest.TestCase):
    def test_inside_button_only_reaches_groups_that_list_it(self):
        s = System(groups=[entry(), perimeter()])
        s.press()
        self.assertEqual(s.ctl.status(), {"entry": BYPASS, "perimeter": ARMED})
        s.press()
        self.assertEqual(s.mode("entry"), ARMED)

    def test_outside_button_only_reaches_groups_that_list_it(self):
        s = System(groups=[entry(bypass_inputs=frozenset({INSIDE_BUTTON}))])
        s.press_outside()
        self.assertEqual(s.mode("entry"), ARMED)


class ValidationTests(unittest.TestCase):
    def test_sensor_in_two_groups_rejected(self):
        with self.assertRaises(ConfigError) as e:
            build_groups(config(), [entry(sensors=("front", "back")), perimeter()])
        self.assertIn("back", str(e.exception))

    def test_duplicate_group_names_rejected(self):
        with self.assertRaises(ConfigError):
            build_groups(config(), [entry(), entry(sensors=("other",))])

    def test_at_least_one_group(self):
        with self.assertRaises(ConfigError):
            build_groups(config(), [])

    def test_the_example_is_one_entry_group_with_the_inside_button(self):
        (g,) = build_groups(config())
        self.assertEqual((g.name, g.config.sensors), ("entry", ("sensor-1",)))
        self.assertEqual(g.config.bypass_inputs, frozenset({INSIDE_BUTTON}))


class SharedLinkTests(unittest.TestCase):
    def test_link_kept_while_any_group_needs_it(self):
        s = System(groups=[entry(), perimeter(dnd=(H(23), H(5)))])
        s.at(D(22, 30))                  # entry in DND, perimeter armed
        self.assertEqual(s.mode("entry"), STANDBY)
        self.assertTrue(s.link_open)
        s.at(D(23, 30))                  # both in DND
        self.assertFalse(s.link_open)

    def test_reconnect_checks_every_groups_doors(self):
        s = System(groups=[entry(), perimeter()])
        s.link_lost()
        s.step(5)
        s.yl.reads.clear()
        s.link_up()
        self.assertEqual(sorted(s.yl.reads), ["back", "front", "garage"])

    def test_arming_checks_only_that_groups_doors(self):
        # 05:59: entry (22-06) in DND, perimeter (23-05) armed, so the link is up.
        s = System(groups=[entry(preflight_min=0), perimeter(dnd=(H(23), H(5)))],
                   wall=D(5, 59, 12))
        self.assertEqual(s.ctl.status(), {"entry": STANDBY, "perimeter": ARMED})
        s.yl.reads.clear()
        s.at(D(6, 0, 12))                # entry arms
        self.assertEqual(s.yl.reads, ["front"])

    def test_open_door_found_on_arming_alarms(self):
        s = System(groups=[entry(preflight_min=0)], wall=D(23))
        self.assertFalse(s.link_open)
        s.yl.door["front"] = "open"
        s.at(D(6, 0, 12))                # arms: link wanted again
        s.link_up()                      # link comes up -> check the doors
        self.assertEqual(s.sirens(), 1)
        self.assertIn("Front is open", s.alarms()[0])


class SirenSuppressionTests(unittest.TestCase):
    def test_suppression_is_per_physical_siren_across_groups(self):
        s = System(groups=[entry(), perimeter()])
        s.report("front")
        s.report("back")                 # same siren, still sounding
        self.assertEqual(s.sirens(), 1)
        s.step(31)
        s.report("back")
        self.assertEqual(s.sirens(), 2)

    def test_two_sirens_sound_independently(self):
        shed = GroupConfig("shed", ("shed",), "siren-2", Schedule(H(22), H(6)))
        s = System(groups=[entry(), shed])
        s.report("front")
        s.report("shed")
        self.assertEqual(s.yl.siren_calls, ["siren-1", "siren-2"])


class IncidentTests(unittest.TestCase):
    """While the siren sounds, a *different* door opening is pushed (possible
    wandering) without a new siren call; the same door again is only logged."""

    def setUp(self):
        self.s = System(groups=[entry(sensors=("front", "study")), perimeter()])

    def test_second_door_pushed_without_new_siren(self):
        self.s.report("front")
        self.s.step(5)
        self.s.report("study")
        self.assertEqual(self.s.sirens(), 1)
        self.assertEqual(len(self.s.alarms()), 2)
        self.assertIn("Study opened", self.s.alarms()[1])
        self.assertIn("siren already sounding", self.s.alarms()[1])
        self.assertTrue(self.s.notifier.sent[1][2])     # urgent

    def test_second_door_in_another_group_also_pushed(self):
        self.s.report("front")
        self.s.report("back")
        self.assertIn("Back opened", self.s.alarms()[1])

    def test_same_door_again_not_pushed(self):
        self.s.report("front")
        self.s.step(5)
        self.s.report("front")
        self.assertEqual(len(self.s.alarms()), 1)

    def test_each_further_door_pushed_once(self):
        for d in ("front", "study", "study", "back", "front"):
            self.s.report(d)
        self.assertEqual([a.split(" ")[0] for a in self.s.alarms()], ["Front", "Study", "Back"])

    def test_new_incident_after_siren_window(self):
        self.s.report("front")
        self.s.report("study")
        self.s.step(31)
        self.s.report("study")           # window over: new siren, new incident
        self.assertEqual(self.s.sirens(), 2)
        self.assertIn("siren triggered", self.s.alarms()[2])
        self.s.step(1)
        self.s.report("front")           # a different door in the new incident
        self.assertEqual(len(self.s.alarms()), 4)

    def test_state_check_of_door_already_reported_not_pushed(self):
        self.s.report("front")
        self.s.yl.door["front"] = "open"
        self.s.step(5)
        self.s.press(); self.s.press()   # re-arm: checks the entry doors
        self.assertEqual(len(self.s.alarms()), 1)

    def test_state_check_finding_another_open_door_is_pushed(self):
        self.s.report("front")
        self.s.yl.door.update(front="open", study="open")
        self.s.press(); self.s.press()
        self.assertEqual(len(self.s.alarms()), 2)
        self.assertIn("Study is open", self.s.alarms()[1])


class PurePolicyTests(unittest.TestCase):
    """GroupPolicy on its own: state in, actions out, time passed in."""

    def setUp(self):
        self.p = GroupPolicy(entry())
        self.st = GroupState(mode=ARMED)

    def names(self, acts):
        return [type(a).__name__ for a in acts]

    def test_no_clock_or_io_needed(self):
        acts = self.p.inside_button(self.st, "gpio", D(12), mono=500.0)
        self.assertEqual((self.st.mode, self.st.bypass_until, acts), (BYPASS, 1400.0, []))

    def test_rearm_asks_for_reconcile_but_not_link(self):
        self.st.mode, self.st.bypass_until = BYPASS, 1400.0
        self.assertEqual(self.names(self.p.inside_button(self.st, "gpio", D(12), mono=600.0)),
                         ["Reconcile"])

    def test_arming_from_standby_wants_link(self):
        st = GroupState(mode=STANDBY)
        self.assertEqual(self.names(self.p.schedule_step(st, D(6, 0, 12))),
                         ["WantLink", "Reconcile"])

    def test_standby_releases_link_and_cancels_reconcile(self):
        self.assertEqual(self.names(self.p.schedule_step(self.st, D(22))),
                         ["CancelReconcile", "ReleaseLink"])

    def test_preflight_wants_link_and_a_sensor_check(self):
        st = GroupState(mode=STANDBY)
        acts = self.p.preflight_step(st, D(5, 45, 12))
        self.assertEqual(self.names(acts), ["WantLink", "CheckSensors"])
        self.assertEqual(acts[1].reason, "pre-flight")

    def test_open_report_while_armed_returns_siren_action(self):
        from events import SensorReport
        acts = self.p.door_report(self.st, SensorReport(4, "front", "DoorSensor.Alert", "open"))
        self.assertEqual((type(acts[0]).__name__, acts[0].device_id), ("SoundSiren", "front"))


if __name__ == "__main__":
    unittest.main()
