"""Run: python -m unittest -v test_usage"""
import unittest
from datetime import date, datetime, timedelta

from usage import (build_sessions, day_usage, merge_intervals, monthly, presence,
                   round_half_hour, to_close, usage_range)

_id = [0]


def ev(name, action, t):
    _id[0] += 1
    return {"id": _id[0], "name": name, "name_key": name.lower(), "action": action, "event_time": t}


def dt(s):
    return datetime.fromisoformat(s)


NOW = dt("2026-11-22T18:00")


def usage_for(events, day, now=NOW):
    s, u = build_sessions(events, now)
    return day_usage(s, u, date.fromisoformat(day))


def periods(r):
    return [(a.strftime("%H:%M"), b.strftime("%H:%M")) for a, b in r["periods"]]


class Rounding(unittest.TestCase):
    def test_boundaries(self):
        m = 60
        self.assertEqual(round_half_hour(0), 0.0)
        self.assertEqual(round_half_hour(14 * m), 0.0)
        self.assertEqual(round_half_hour(15 * m), 0.5)
        self.assertEqual(round_half_hour(74 * m), 1.0)    # 1h14 -> 1.0
        self.assertEqual(round_half_hour(75 * m), 1.5)    # 1h15 -> 1.5 (half-up)
        self.assertEqual(round_half_hour(74 * m + 59), 1.0)
        self.assertEqual(round_half_hour(105 * m), 2.0)   # 1h45 -> 2.0
        self.assertEqual(round_half_hour(104 * m), 1.5)
        self.assertEqual(round_half_hour(24 * 3600), 24.0)


class Merge(unittest.TestCase):
    def test_overlap_nesting_gap_touching(self):
        a = lambda h1, h2: (dt(f"2026-11-01T{h1}"), dt(f"2026-11-01T{h2}"))
        got = merge_intervals([a("10:00", "11:00"), a("10:30", "12:30"),   # overlap
                               a("10:45", "11:15"),                        # nested
                               a("14:00", "15:00"), a("15:00", "16:00"),   # touching
                               a("17:00", "17:00")])                       # zero length dropped
        self.assertEqual(got, [a("10:00", "12:30"), a("14:00", "16:00")])


class DayUsage(unittest.TestCase):
    def test_overlapping_people_is_union_not_sum(self):
        evs = [ev("A", "in", "2026-11-01T10:00"), ev("A", "out", "2026-11-01T12:00"),
               ev("B", "in", "2026-11-01T11:00"), ev("B", "out", "2026-11-01T12:30")]
        r = usage_for(evs, "2026-11-01")
        self.assertEqual(periods(r), [("10:00", "12:30")])
        self.assertEqual(r["raw_seconds"], 150 * 60)
        self.assertEqual(r["rounded_hours"], 2.5)
        self.assertEqual(r["members"], 2)
        self.assertEqual(r["estimated"], [])

    def test_nested_and_gap(self):
        evs = [ev("A", "in", "2026-11-01T10:00"), ev("A", "out", "2026-11-01T13:00"),
               ev("B", "in", "2026-11-01T11:00"), ev("B", "out", "2026-11-01T12:00"),
               ev("C", "in", "2026-11-01T14:00"), ev("C", "out", "2026-11-01T15:14")]
        r = usage_for(evs, "2026-11-01")
        self.assertEqual(periods(r), [("10:00", "13:00"), ("14:00", "15:14")])
        self.assertEqual(r["raw_seconds"], (180 + 74) * 60)
        self.assertEqual(r["rounded_hours"], 4.0)   # 4h14 -> 4.0

    def test_missing_signout_capped_and_flagged(self):
        evs = [ev("A", "in", "2026-11-01T10:00")]   # never signed out, previous day
        r = usage_for(evs, "2026-11-01")
        self.assertEqual(periods(r), [("10:00", "13:00")])   # 3h cap
        self.assertEqual(r["estimated"], ["A"])

    def test_missing_signout_capped_at_midnight(self):
        evs = [ev("A", "in", "2026-11-01T22:30")]
        self.assertEqual(usage_for(evs, "2026-11-01")["raw_seconds"], 90 * 60)
        self.assertEqual(usage_for(evs, "2026-11-02")["raw_seconds"], 0)

    def test_missing_signout_capped_at_next_signin(self):
        evs = [ev("A", "in", "2026-11-01T10:00"), ev("A", "in", "2026-11-01T11:00"),
               ev("A", "out", "2026-11-01T12:00")]
        r = usage_for(evs, "2026-11-01")
        self.assertEqual(periods(r), [("10:00", "12:00")])
        self.assertEqual(r["estimated"], ["A"])

    def test_unmatched_signout_ignored_but_flagged(self):
        evs = [ev("A", "out", "2026-11-01T12:00"),
               ev("B", "in", "2026-11-01T10:00"), ev("B", "out", "2026-11-01T11:00")]
        r = usage_for(evs, "2026-11-01")
        self.assertEqual(r["raw_seconds"], 3600)
        self.assertEqual(r["unmatched"], ["A"])

    def test_signout_too_long_after_signin_not_paired(self):
        evs = [ev("A", "in", "2026-11-01T10:00"), ev("A", "out", "2026-11-03T11:00")]
        r1 = usage_for(evs, "2026-11-01")
        self.assertEqual(r1["raw_seconds"], 3 * 3600)
        self.assertEqual(r1["estimated"], ["A"])
        self.assertEqual(usage_for(evs, "2026-11-03")["unmatched"], ["A"])

    def test_midnight_crossing_split(self):
        evs = [ev("A", "in", "2026-11-01T23:00"), ev("A", "out", "2026-11-02T01:30")]
        d1, d2 = usage_for(evs, "2026-11-01"), usage_for(evs, "2026-11-02")
        self.assertEqual(periods(d1), [("23:00", "00:00")])
        self.assertEqual(d1["raw_seconds"], 3600)
        self.assertEqual(d2["raw_seconds"], 90 * 60)
        self.assertEqual(d2["rounded_hours"], 1.5)
        self.assertEqual(d1["members"], 1)
        self.assertEqual(d2["members"], 1)

    def test_ongoing_today_runs_to_now_not_estimated(self):
        evs = [ev("A", "in", "2026-11-22T16:00")]
        r = usage_for(evs, "2026-11-22")
        self.assertEqual(r["raw_seconds"], 2 * 3600)
        self.assertEqual(r["ongoing"], ["A"])
        self.assertEqual(r["estimated"], [])

    def test_name_matching_is_case_insensitive(self):
        evs = [ev("Jez", "in", "2026-11-01T10:00"), ev("jez", "out", "2026-11-01T11:00")]
        self.assertEqual(usage_for(evs, "2026-11-01")["raw_seconds"], 3600)


class Monthly(unittest.TestCase):
    def test_month_end_midnight_crossing_and_sum_of_rounded(self):
        evs = [
            # Oct 31 23:00 -> Nov 1 00:45: 1h00 in Oct, 0h45 in Nov
            ev("A", "in", "2026-10-31T23:00"), ev("A", "out", "2026-11-01T00:45"),
            # Nov 2: 1h15 -> 1.5 rounded
            ev("B", "in", "2026-11-02T10:00"), ev("B", "out", "2026-11-02T11:15"),
            # Nov 3: missing sign-out -> 3h estimated
            ev("C", "in", "2026-11-03T10:00"),
        ]
        days = usage_range(evs, date(2026, 10, 30), date(2026, 11, 4), NOW)
        rows = {m["month"]: m for m in monthly(days)}
        oct_, nov = rows["2026-10"], rows["2026-11"]
        self.assertEqual(oct_["hours"], 1.0)
        self.assertEqual(oct_["days_used"], 1)
        self.assertEqual(oct_["members"], 1)
        self.assertFalse(oct_["estimated"])
        # Nov: 0h45 -> 1.0, 1h15 -> 1.5, 3h -> 3.0 ; sum of rounded = 5.5
        # (raw total 5h00 would round to 5.0 - proves we sum rounded dailies)
        self.assertEqual(nov["hours"], 5.5)
        self.assertEqual(nov["days_used"], 3)
        self.assertEqual(nov["members"], 3)
        self.assertTrue(nov["estimated"])
        self.assertEqual(nov["hours"], sum(d["rounded_hours"] for d in days if d["date"].month == 11))

    def test_distinct_members_across_days(self):
        evs = [ev("A", "in", "2026-11-01T10:00"), ev("A", "out", "2026-11-01T11:00"),
               ev("A", "in", "2026-11-02T10:00"), ev("A", "out", "2026-11-02T11:00")]
        (m,) = monthly(usage_range(evs, date(2026, 11, 1), date(2026, 11, 2), NOW))
        self.assertEqual((m["members"], m["days_used"], m["hours"]), (1, 2, 2.0))


class Presence(unittest.TestCase):
    def test_present_vs_stale(self):
        evs = [ev("A", "in", "2026-11-22T10:00"),                                       # present
               ev("B", "in", "2026-11-22T09:00"), ev("B", "out", "2026-11-22T11:00"),  # left
               ev("C", "in", "2026-11-20T10:00"),                                       # stale
               ev("D", "in", "2026-11-21T10:00"), ev("D", "out", "2026-11-21T12:00")]  # left
        present, missing = presence(evs, NOW)
        self.assertEqual([e["name"] for e in present], ["A"])
        self.assertEqual([e["name"] for e in missing], ["C"])


class CloseRange(unittest.TestCase):
    T = dt("2026-11-22T21:30")

    def names(self, evs, t=None):
        return sorted(e["name"] for e in to_close(evs, t or self.T))

    def test_selects_only_open_signins_today_before_close(self):
        evs = [ev("Alice", "in", "2026-11-22T19:00"),                                     # closed
               ev("Bob", "in", "2026-11-22T18:00"), ev("Bob", "out", "2026-11-22T20:00"),  # already left
               ev("Carol", "in", "2026-11-21T19:00"),                                     # stale: untouched
               ev("Dave", "in", "2026-11-22T21:45"),                                      # after close
               ev("Eve", "in", "2026-11-22T21:30"),                                       # exactly at close
               ev("Jez", "in", "2026-11-22T20:00")]                                       # the closer
        self.assertEqual(self.names(evs), ["Alice", "Eve", "Jez"])

    def test_signout_after_close_time_not_reclosed(self):
        evs = [ev("A", "in", "2026-11-22T19:00"), ev("A", "out", "2026-11-22T21:45")]
        self.assertEqual(self.names(evs), [])

    def test_nobody_present(self):
        self.assertEqual(self.names([]), [])

    def test_signin_after_closure_is_present_again(self):
        evs = [ev("A", "in", "2026-11-22T19:00"), ev("A", "out", "2026-11-22T21:30"),  # closure out
               ev("A", "in", "2026-11-22T21:50")]
        present, _ = presence(evs, dt("2026-11-22T22:00"))
        self.assertEqual([e["name"] for e in present], ["A"])

    def test_closure_signouts_are_normal_for_usage(self):
        evs = [ev("A", "in", "2026-11-21T19:00"), ev("B", "in", "2026-11-21T20:00")]
        close = dt("2026-11-21T21:30")
        evs += [ev(e["name"], "out", "2026-11-21T21:30") for e in to_close(evs, close)]
        r = usage_for(evs, "2026-11-21")
        self.assertEqual(periods(r), [("19:00", "21:30")])
        self.assertEqual(r["rounded_hours"], 2.5)
        self.assertEqual(r["estimated"], [])
        self.assertEqual(r["unmatched"], [])


if __name__ == "__main__":
    unittest.main()
