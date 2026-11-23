"""Run: python -m unittest -v test_supervision"""
import unittest
from datetime import date, datetime

from supervision import (check_signin, guardian_options, is_supervised, orphaned_by_signout,
                         subtract_intervals, unsupervised_intervals, unsupervised_now)
from usage import build_sessions

J = {
    "sam": {"name": "Sam", "guardians": {"jez": "Jez", "amy": "Amy"}},
    "kit": {"name": "Kit", "guardians": {}},                      # none registered
}


def dt(s):
    return datetime.fromisoformat(s)


class SignIn(unittest.TestCase):
    def test_chosen_guardian_present(self):
        r = check_signin(["sam"], {"sam": "Jez"}, J, present_keys={"jez"})
        self.assertEqual(r["sam"], {"guardian": "Jez", "absent": False, "no_guardians": False, "error": None})

    def test_chosen_guardian_absent_is_flagged_not_blocked(self):
        r = check_signin(["sam"], {"sam": "jez"}, J, present_keys=set())
        self.assertEqual((r["sam"]["guardian"], r["sam"]["absent"], r["sam"]["error"]), ("Jez", True, None))

    def test_chosen_absent_but_other_approved_guardian_covers(self):
        r = check_signin(["sam"], {"sam": "Jez"}, J, present_keys={"amy"})
        self.assertTrue(r["sam"]["absent"])                      # entry flag: chosen one not here
        self.assertTrue(is_supervised("sam", J, {"amy", "sam"}))  # but Sam is supervised

    def test_junior_as_companion_with_main_user_guardian(self):
        r = check_signin(["jez", "sam"], {"sam": "Jez"}, J, present_keys=set())
        self.assertFalse(r["sam"]["absent"])
        self.assertNotIn("jez", r)                               # Jez isn't a junior

    def test_no_guardians_registered_allowed_and_flagged(self):
        r = check_signin(["kit"], {}, J, present_keys=set())
        self.assertEqual(r["kit"], {"guardian": None, "absent": True, "no_guardians": True, "error": None})

    def test_missing_or_unapproved_choice_is_an_error(self):
        for choice in ["", "Bob", None]:
            self.assertIsNotNone(check_signin(["sam"], {"sam": choice}, J, set())["sam"]["error"])

    def test_case_insensitive(self):
        r = check_signin(["sam"], {"sam": "  JEZ "}, J, present_keys={"jez"})
        self.assertEqual(r["sam"]["guardian"], "Jez")

    def test_options_and_defaults(self):
        opts, default = guardian_options("sam", J, present_keys={"amy"}, group_keys={"jez", "sam"}, main_key="jez")
        self.assertEqual(opts, [("Amy", "Amy (on range)"), ("Jez", "Jez (you)")])
        self.assertEqual(default, "Jez")                          # main user is an approved guardian
        _, default = guardian_options("sam", J, set(), {"sam"}, "sam", remembered="amy")
        self.assertEqual(default, "Amy")                          # last choice
        _, default = guardian_options("sam", J, {"jez"}, {"sam"}, "sam")
        self.assertEqual(default, "Jez")                          # the only guardian here
        self.assertEqual(guardian_options("bob", J, set(), set(), "bob"), ([], ""))


    def test_display_names_preferred(self):
        J2 = {"sam": {"name": "sam", "guardians": {"jez": "jez"}}}
        opts, _ = guardian_options("sam", J2, {"jez"}, {"sam"}, "sam", display={"jez": "Jez"})
        self.assertEqual(opts, [("Jez", "Jez (on range)")])
        r = check_signin(["sam"], {"sam": "JEZ"}, J2, {"jez"}, display={"jez": "Jez", "sam": "Sam"})
        self.assertEqual(r["sam"]["guardian"], "Jez")
        self.assertIn("Sam", check_signin(["sam"], {}, J2, set(), display={"sam": "Sam"})["sam"]["error"])


class Ongoing(unittest.TestCase):
    def test_guardian_leaves_with_another_still_present(self):
        self.assertEqual(orphaned_by_signout({"jez"}, {"jez", "amy", "sam"}, J), [])

    def test_last_guardian_leaves(self):
        self.assertEqual(orphaned_by_signout({"jez"}, {"jez", "sam"}, J), ["sam"])
        self.assertEqual(unsupervised_now({"sam"}, J), {"sam"})

    def test_guardian_and_junior_leave_together(self):
        self.assertEqual(orphaned_by_signout({"jez", "sam"}, {"jez", "sam"}, J), [])

    def test_no_guardians_registered_is_unsupervised(self):
        self.assertEqual(unsupervised_now({"kit", "jez"}, J), {"kit"})

    def test_non_junior_leaving_unrelated(self):
        self.assertEqual(orphaned_by_signout({"bob"}, {"bob", "sam", "jez"}, J), [])


class Intervals(unittest.TestCase):
    def iv(self, a, b):
        return (dt(f"2026-11-01T{a}"), dt(f"2026-11-01T{b}"))

    def test_subtract(self):
        base = [self.iv("10:00", "14:00")]
        got = subtract_intervals(base, [self.iv("09:00", "10:30"), self.iv("11:00", "12:00"),
                                        self.iv("11:30", "12:30"), self.iv("13:30", "15:00")])
        self.assertEqual(got, [self.iv("10:30", "11:00"), self.iv("12:30", "13:30")])
        self.assertEqual(subtract_intervals(base, []), base)
        self.assertEqual(subtract_intervals(base, [self.iv("08:00", "16:00")]), [])

    def test_unsupervised_with_overlapping_guardians(self):
        n = [0]

        def ev(name, action, t):
            n[0] += 1
            return {"id": n[0], "name": name, "name_key": name.lower(), "action": action,
                    "event_time": f"2026-11-01T{t}"}
        evs = [ev("Sam", "in", "10:00"), ev("Sam", "out", "15:00"),
               ev("Jez", "in", "10:00"), ev("Jez", "out", "11:00"),     # covers 10-11
               ev("Amy", "in", "10:30"), ev("Amy", "out", "12:00"),     # overlaps Jez, covers to 12
               ev("Jez", "in", "13:00"), ev("Jez", "out", "14:00"),     # 13-14
               ev("Kit", "in", "10:00"), ev("Kit", "out", "10:45")]     # no guardians at all
        sessions, _ = build_sessions(evs, dt("2026-11-02T09:00"))
        got = [(n_, a.strftime("%H:%M"), b.strftime("%H:%M"))
               for n_, a, b in unsupervised_intervals(sessions, J, date(2026, 11, 1))]
        self.assertEqual(got, [("Kit", "10:00", "10:45"), ("Sam", "12:00", "13:00"), ("Sam", "14:00", "15:00")])

    def test_fully_supervised_day_is_empty(self):
        evs = [{"id": 1, "name": "Sam", "name_key": "sam", "action": "in", "event_time": "2026-11-01T10:00"},
               {"id": 2, "name": "Jez", "name_key": "jez", "action": "in", "event_time": "2026-11-01T09:00"},
               {"id": 3, "name": "Sam", "name_key": "sam", "action": "out", "event_time": "2026-11-01T11:00"},
               {"id": 4, "name": "Jez", "name_key": "jez", "action": "out", "event_time": "2026-11-01T12:00"}]
        sessions, _ = build_sessions(evs, dt("2026-11-02T09:00"))
        self.assertEqual(unsupervised_intervals(sessions, J, date(2026, 11, 1)), [])


if __name__ == "__main__":
    unittest.main()
