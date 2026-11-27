"""Run: python -m unittest -v test_app   (needs Flask; uses a throwaway DB, clock fixed at 21:50)"""
import os
import tempfile
import unittest
from datetime import datetime

_tmp = tempfile.mkdtemp()
os.environ.update(DATA_DIR=_tmp, DB_PATH=os.path.join(_tmp, "test.db"), MEMBER_PIN="1234",
                  KEYHOLDER_PIN="", ADMIN_PASSWORD="")

import app as appmod  # noqa: E402

NOW = datetime(2026, 11, 22, 21, 50)


class FixedDT(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


appmod.datetime = FixedDT


class Base(unittest.TestCase):
    def setUp(self):
        appmod.app.config["TESTING"] = True
        appmod.MEMBER_PIN = "1234"
        with appmod.app.app_context():
            conn = appmod.db()
            with conn:
                conn.execute("DELETE FROM entries")
                conn.execute("DELETE FROM closures")
                conn.execute("DELETE FROM junior_guardians")
                conn.execute("DELETE FROM juniors")
        self.c = appmod.app.test_client()

    def unlock(self, c=None):
        r = (c or self.c).post("/pin", data={"pin": "1234", "next": "index"})
        self.assertEqual(r.status_code, 302)

    def rows(self, sql="SELECT * FROM entries ORDER BY id", args=()):
        with appmod.app.app_context():
            return [dict(r) for r in appmod.db().execute(sql, args)]

    def sign(self, name, action, t, rng="outdoor", arrows="6", c=None, follow_redirects=False, **extra):
        data = {"name": name, "arrows": arrows, "action": action, "event_time": f"2026-11-22T{t}", "range": rng}
        data.update(extra)
        return (c or self.c).post("/log", data=data, follow_redirects=follow_redirects)

    def close(self, name, c=None, **extra):
        return (c or self.c).post("/close", data={"name": name, "confirm": "1", **extra})


class MemberPin(Base):
    def test_pages_need_pin(self):
        r = self.c.get("/")
        self.assertEqual(r.status_code, 200)              # healthcheck-friendly
        self.assertIn(b"Members' PIN", r.data)
        self.assertNotIn(b"Sign in</button>", r.data)
        self.assertIn(b"Members' PIN", self.c.get("/on-range").data)

    def test_posts_rejected_without_pin(self):
        self.assertEqual(self.sign("Jez", "in", "20:00").status_code, 403)
        self.assertEqual(self.close("Jez").status_code, 403)
        self.assertEqual(self.c.post("/log", data={"name": "Jez", "op": "guest_out:guest:bob"}).status_code, 403)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.rows("SELECT * FROM closures"), [])

    def test_wrong_pin(self):
        r = self.c.post("/pin", data={"pin": "9999", "next": "index"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.sign("Jez", "in", "20:00").status_code, 403)

    def test_right_pin_remembered(self):
        self.unlock()
        self.assertEqual(self.sign("Jez", "in", "20:00").status_code, 302)
        self.assertEqual(len(self.rows()), 1)
        self.assertIn(b"Sign in</button>", self.c.get("/").data)

    def test_pin_change_invalidates(self):
        self.unlock()
        appmod.MEMBER_PIN = "5555"
        self.assertEqual(self.sign("Jez", "in", "20:00").status_code, 403)

    def test_no_pin_configured_is_open(self):
        appmod.MEMBER_PIN = ""
        self.assertEqual(self.sign("Jez", "in", "20:00").status_code, 302)

    def test_next_is_whitelisted(self):
        r = self.c.post("/pin", data={"pin": "1234", "next": "https://evil.example"})
        self.assertTrue(r.headers["Location"].endswith("/"))


class GuestFlow(Base):
    def setUp(self):
        super().setUp()
        self.unlock()

    def test_guest_signed_in_with_host(self):
        self.sign("Jez", "in", "20:00", rng="indoor", guest0_name="Bob Smith", guest0_arrows="3")
        g = [r for r in self.rows() if r["guest_of"]]
        self.assertEqual(len(g), 1)
        self.assertEqual((g[0]["name"], g[0]["name_key"], g[0]["guest_of"], g[0]["submitted_by"], g[0]["range"],
                          g[0]["arrows"]), ("Bob Smith", "guest:bob smith", "Jez", "Jez", "indoor", 3))

    def test_guest_needs_arrows(self):
        self.sign("Jez", "in", "20:00", guest0_name="Bob")
        self.assertEqual(self.rows(), [])

    def test_guest_cannot_duplicate_group_member(self):
        self.sign("Jez", "in", "20:00", guest0_name="jez", guest0_arrows="1")
        self.assertEqual(self.rows(), [])

    def test_ticked_guest_signed_out_with_host(self):
        self.sign("Jez", "in", "20:00", guest0_name="Bob", guest0_arrows="3")
        self.sign("Jez", "out", "21:00", guest_leave="guest:bob")
        outs = {r["name"]: r for r in self.rows() if r["action"] == "out"}
        self.assertEqual(set(outs), {"Jez", "Bob"})
        self.assertEqual((outs["Bob"]["guest_of"], outs["Bob"]["event_time"]), ("Jez", "2026-11-22T21:00"))

    def test_unticked_guest_stays_then_any_present_member_signs_out(self):
        self.sign("Jez", "in", "20:00", guest0_name="Bob", guest0_arrows="3")
        amy = appmod.app.test_client()
        self.unlock(amy)
        self.sign("Amy", "in", "20:10", c=amy)
        self.sign("Jez", "out", "21:00")                       # box unticked: Bob stays
        self.assertNotIn("Bob", [r["name"] for r in self.rows() if r["action"] == "out"])
        self.assertIn(b"Guest of Jez", amy.get("/on-range").data)
        amy.post("/log", data={"name": "Amy", "op": "guest_out:guest:bob", "event_time": "2026-11-22T21:30"})
        out = [r for r in self.rows() if r["action"] == "out" and r["name"] == "Bob"]
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["guest_of"], out[0]["submitted_by"]), ("Jez", "Amy"))

    def test_absent_non_host_cannot_sign_guest_out(self):
        self.sign("Jez", "in", "20:00", guest0_name="Bob", guest0_arrows="3")
        kim = appmod.app.test_client()
        self.unlock(kim)
        kim.post("/log", data={"name": "Kim", "op": "guest_out:guest:bob"})
        self.assertEqual([r for r in self.rows() if r["action"] == "out"], [])

    def test_close_signs_out_guests(self):
        self.sign("Jez", "in", "20:00", guest0_name="Bob", guest0_arrows="3")
        self.sign("Jez", "out", "21:00")
        self.close("Amy")
        bob = [r for r in self.rows() if r["name"] == "Bob" and r["action"] == "out"]
        self.assertEqual(len(bob), 1)
        self.assertEqual(bob[0]["guest_of"], "Jez")
        self.assertIsNotNone(bob[0]["closure_id"])


class Ranges(Base):
    def setUp(self):
        super().setUp()
        self.unlock()
        self.sign("Jez", "in", "20:00", rng="outdoor")
        self.sign("Amy", "in", "20:00", rng="indoor")

    def outs(self):
        return sorted(r["name"] for r in self.rows() if r["action"] == "out")

    def test_on_range_grouped(self):
        html = self.c.get("/on-range").data.decode()
        html = html[html.index("<h1>"):]   # skip the flash message
        self.assertLess(html.index("Outdoor"), html.index("Jez"))
        self.assertLess(html.index("Indoor"), html.index("Amy"))
        self.assertLess(html.index("Jez"), html.index("Indoor"))

    def test_close_one_range(self):
        self.close("Jez", scope="outdoor")
        self.assertEqual(self.outs(), ["Jez"])
        self.assertEqual(self.rows("SELECT range FROM closures"), [{"range": "outdoor"}])

    def test_close_both(self):
        self.close("Jez", scope="both")
        self.assertEqual(self.outs(), ["Amy", "Jez"])
        outs = {r["name"]: r["range"] for r in self.rows() if r["action"] == "out"}
        self.assertEqual(outs, {"Jez": "outdoor", "Amy": "indoor"})

    def test_default_scope_is_closers_range(self):
        self.close("Amy")
        self.assertEqual(self.outs(), ["Amy"])

    def jez(self):
        return [(r["action"], r["range"], r["event_time"][11:]) for r in self.rows() if r["name"] == "Jez"]

    def test_same_range_sign_in_is_skipped(self):
        self.sign("Jez", "in", "21:00", rng="outdoor")
        self.assertEqual(self.jez(), [("in", "outdoor", "20:00")])

    def test_move_closes_old_session_and_opens_new(self):
        r = self.sign("Jez", "in", "21:00", rng="indoor", follow_redirects=True)
        self.assertEqual(self.jez(), [("in", "outdoor", "20:00"), ("out", "outdoor", "21:00"), ("in", "indoor", "21:00")])
        self.assertIn("Moved to indoor at 21:00: Jez (was outdoor since 20:00)", r.data.decode())
        html = self.c.get("/on-range").data.decode()
        html = html[html.index("<h1>"):]
        self.assertGreater(html.index("Jez"), html.index("Indoor"))   # listed under indoor only
        self.assertEqual(html.count("Jez"), 1)

    def arrows_in(self, name):
        return [(r["range"], r["arrows"]) for r in self.rows() if r["name"] == name and r["action"] == "in"]

    def test_prefill_shows_current_count_not_remembered(self):
        self.c.post("/log", data={"name": "Jez", "arrows": "2", "op": "add"})   # phone now remembers 2
        html = self.c.get("/").data.decode()
        self.assertRegex(html, r'id="arrows" name="arrows" value="6"')        # on the range with 6

    def test_move_with_untouched_prefill_keeps_count(self):
        self.sign("Jez", "in", "21:00", rng="indoor", arrows="6")             # prefilled value sent back
        self.assertEqual(self.arrows_in("Jez"), [("outdoor", 6), ("indoor", 6)])

    def test_move_with_edited_count_uses_new_count(self):
        self.sign("Jez", "in", "21:00", rng="indoor", arrows="9")
        self.assertEqual(self.arrows_in("Jez"), [("outdoor", 6), ("indoor", 9)])

    def test_move_with_blank_count_carries_over(self):
        self.sign("Jez", "in", "21:00", rng="indoor", arrows="")
        self.assertEqual(self.arrows_in("Jez"), [("outdoor", 6), ("indoor", 6)])

    def test_new_sign_in_with_blank_count_still_rejected(self):
        self.sign("Kim", "in", "21:00", arrows="")
        self.assertEqual(self.arrows_in("Kim"), [])

    def test_guests_move_with_host(self):
        self.sign("Kim", "in", "20:15", rng="outdoor", guest0_name="Bob", guest0_arrows="3")
        self.sign("Kim", "in", "21:00", rng="indoor")
        bob = [(r["action"], r["range"], r["event_time"][11:], r["arrows"], r["guest_of"]) for r in self.rows()
               if r["name"] == "Bob"]
        self.assertEqual(bob, [("in", "outdoor", "20:15", 3, "Kim"), ("out", "outdoor", "21:00", None, "Kim"),
                               ("in", "indoor", "21:00", 3, "Kim")])

    def test_close_after_move_only_touches_right_range(self):
        self.sign("Jez", "in", "21:00", rng="indoor")      # Jez and Amy now both indoor
        self.sign("Kim", "in", "21:10", rng="outdoor")
        self.close("Kim", scope="outdoor")
        closure_outs = sorted(r["name"] for r in self.rows() if r["closure_id"])
        self.assertEqual(closure_outs, ["Kim"])
        self.close("Jez", scope="indoor")
        closure_outs = sorted((r["name"], r["range"]) for r in self.rows() if r["closure_id"])
        self.assertEqual(closure_outs, [("Amy", "indoor"), ("Jez", "indoor"), ("Kim", "outdoor")])

    def test_usage_split_by_range(self):
        self.sign("Jez", "out", "21:00")
        self.sign("Amy", "out", "21:30")
        with appmod.app.app_context():
            day = NOW.date()
            self.assertEqual(appmod.usage_days(day, day, "outdoor")[0]["raw_seconds"], 3600)
            self.assertEqual(appmod.usage_days(day, day, "indoor")[0]["raw_seconds"], 5400)
            self.assertEqual(appmod.usage_days(day, day)[0]["raw_seconds"], 5400)


class Groups(Base):
    """Phone owner + companions (also how members log archers without a phone)."""
    def setUp(self):
        super().setUp()
        self.unlock()

    def group(self, action, t, owner=True, sam=True, **extra):
        data = {"main_tick": "1", "c0_name": "Sam", "c0_arrows": "4", **extra}
        if owner:
            data["main_on"] = "1"
        if sam:
            data["c0_on"] = "1"
        return self.sign("Jez", action, t, **data)

    def ins(self, name):
        return [(r["event_time"][11:], r["arrows"], r["range"]) for r in self.rows()
                if r["name"] == name and r["action"] == "in"]

    def outs(self):
        return sorted(r["name"] for r in self.rows() if r["action"] == "out")

    def test_already_signed_in_keeps_original_time_when_companion_added(self):
        self.sign("Jez", "in", "20:00", arrows="6")
        r = self.group("in", "21:00", arrows="9")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.ins("Jez"), [("20:00", 6, "outdoor")])
        self.assertEqual(self.ins("Sam"), [("21:00", 4, "outdoor")])

    def test_all_ticked_already_on_writes_nothing(self):
        self.group("in", "20:00")
        n = len(self.rows())
        self.group("in", "21:00")
        self.assertEqual(len(self.rows()), n)

    def test_companion_signed_out_alone(self):
        self.group("in", "20:00")
        self.group("out", "21:00", owner=False)
        self.assertEqual(self.outs(), ["Sam"])

    def test_owner_signed_out_alone_companion_stays(self):
        self.group("in", "20:00")
        self.group("out", "21:00", sam=False)
        self.assertEqual(self.outs(), ["Jez"])
        self.assertIn(b"Sam", self.c.get("/on-range").data)

    def test_sign_out_skips_people_not_signed_in(self):
        self.sign("Jez", "in", "20:00")
        self.group("out", "21:00")                          # Sam was never in: no stray sign-out
        self.assertEqual(self.outs(), ["Jez"])

    def test_owner_unticked_signs_in_companion_only(self):
        self.group("in", "20:00", owner=False)
        self.assertEqual(self.ins("Jez"), [])
        self.assertEqual(len(self.ins("Sam")), 1)

    def test_junior_with_guardian_already_on(self):
        with appmod.app.app_context():
            conn = appmod.db()
            with conn:
                jid = conn.execute("INSERT INTO juniors (name, name_key) VALUES ('Sam', 'sam')").lastrowid
                conn.execute("INSERT INTO junior_guardians VALUES (?, 'Jez', 'jez')", (jid,))
        self.sign("Jez", "in", "20:00")
        self.group("in", "21:00", c0_guardian="Jez")
        sam = [r for r in self.rows() if r["name"] == "Sam"][0]
        self.assertEqual((sam["guardian"], sam["guardian_absent"]), ("Jez", 0))
        r = self.c.post("/log", data={"name": "Jez", "arrows": "6", "action": "out", "range": "outdoor",
                                      "event_time": "2026-11-22T21:30", "main_tick": "1", "main_on": "1",
                                      "c0_name": "Sam"}, follow_redirects=True)
        self.assertIn("Sam is still on the range with no guardian present", r.data.decode())
        self.assertEqual(self.outs(), ["Jez"])


class CloseTimes(Base):
    def setUp(self):
        super().setUp()
        self.unlock()

    def out_time(self, name):
        return [r["event_time"][11:] for r in self.rows() if r["name"] == name and r["action"] == "out"][0]

    def test_default_rounds_down_to_15(self):
        self.sign("Jez", "in", "19:00")
        self.close("Jez")                                   # now 21:50
        self.assertEqual(self.out_time("Jez"), "21:45")
        self.assertEqual(self.rows("SELECT closed_at FROM closures")[0]["closed_at"], "2026-11-22T21:45")

    def test_override_snaps_to_15(self):
        self.sign("Jez", "in", "19:00")
        self.close("Jez", close_at="21:08")
        self.assertEqual(self.out_time("Jez"), "21:15")

    def test_override_before_signin_uses_next_15_after_signin(self):
        self.sign("Jez", "in", "19:00")
        self.sign("Amy", "in", "21:10")
        self.sign("Kim", "in", "21:15")
        self.close("Jez", close_at="21:00")
        self.assertEqual(self.out_time("Jez"), "21:00")     # others keep the override
        self.assertEqual(self.out_time("Amy"), "21:15")
        self.assertEqual(self.out_time("Kim"), "21:30")     # on a mark: strictly after

    def test_default_time_before_late_signin(self):
        self.sign("Amy", "in", "21:47")
        self.close("Amy")                                   # default 21:45 < 21:47
        self.assertEqual(self.out_time("Amy"), "22:00")

    def test_future_override_rejected(self):
        self.sign("Jez", "in", "19:00")
        r = self.close("Jez", close_at="22:30")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.rows("SELECT * FROM closures"), [])

    def test_close_page_shows_both_checklists(self):
        for scope in ("outdoor", "indoor", "both"):
            html = self.c.post("/close", data={"name": "Jez", "scope": scope}).data.decode()
            self.assertIn("<h3>Outdoor</h3>", html)
            self.assertIn("<h3>Indoor</h3>", html)
            for item in appmod.CLOSING_CHECKLIST["outdoor"] + appmod.CLOSING_CHECKLIST["indoor"]:
                self.assertIn(f"<li>{item}</li>", html)
            self.assertLess(html.index("<h3>Outdoor</h3>"), html.index("<h3>Indoor</h3>"))

    def test_preview_writes_nothing(self):
        self.sign("Jez", "in", "19:00")
        r = self.c.post("/close", data={"name": "Jez", "close_at": "21:08"})
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"21:15", r.data)
        self.assertEqual(self.rows("SELECT * FROM closures"), [])


if __name__ == "__main__":
    unittest.main()
