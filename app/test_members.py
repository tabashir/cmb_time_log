"""Run: python -m unittest -v test_members"""
import base64
import json
import unittest

from members import (COMPANIONS_MAX, COOKIE_MAX, NAME_MAX, clean_name, dump_state, load_state,
                     member_pin_ok, member_pin_token, normalise_companions, parse_arrows)


def enc(obj):
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")


class Names(unittest.TestCase):
    def test_clean_name(self):
        self.assertEqual(clean_name("  Sam \t  Smith\n"), "Sam Smith")
        self.assertEqual(clean_name("x" * 100), "x" * NAME_MAX)
        self.assertEqual(clean_name(None), "")
        self.assertEqual(clean_name(42), "")

    def test_dedupe_against_main_and_each_other(self):
        items = [{"name": "jez", "arrows": "5"},            # same as main (case-insensitive)
                 {"name": " Sam ", "arrows": "6", "checked": True},
                 {"name": "SAM", "arrows": "9"},            # duplicate of Sam
                 {"name": "  ", "arrows": "1"},             # empty
                 {"name": "Alex  Jones", "arrows": "x"},    # bad arrows -> None
                 "garbage"]
        got = normalise_companions("Jez", items)
        self.assertEqual(got, [{"name": "Sam", "arrows": 6, "checked": True},
                               {"name": "Alex Jones", "arrows": None, "checked": False}])

    def test_cap(self):
        items = [{"name": f"P{i}"} for i in range(20)]
        self.assertEqual(len(normalise_companions("Jez", items)), COMPANIONS_MAX)
        self.assertEqual(COMPANIONS_MAX, 5)


class Arrows(unittest.TestCase):
    def test_valid(self):
        for raw, want in [("0", 0), ("12", 12), (" 99 ", 99), ("007", 7), (6, 6), (0, 0)]:
            self.assertEqual(parse_arrows(raw), want, raw)

    def test_invalid(self):
        for raw in ["", " ", "-1", "100", "1.5", "1e2", "abc", "٣", None, True, -1, 100, 3.0, "12 3"]:
            self.assertIsNone(parse_arrows(raw), repr(raw))


class Cookie(unittest.TestCase):
    def test_round_trip(self):
        st = {"name": "Jez", "arrows": 12,
              "companions": [{"name": "Sam", "arrows": 6, "checked": True},
                             {"name": "Alex", "arrows": None, "checked": False}],
              "guardians": {"sam": "Jez"}, "range": "indoor"}
        self.assertEqual(load_state(dump_state(st)), st)

    def test_range_defaults_to_outdoor(self):
        self.assertEqual(load_state(enc({"name": "Jez"}))["range"], "outdoor")
        self.assertEqual(load_state(enc({"name": "Jez", "range": "moon"}))["range"], "outdoor")
        self.assertEqual(load_state(enc({"name": "Jez", "range": "indoor"}))["range"], "indoor")

    def test_guardian_choices_cleaned(self):
        st = load_state(enc({"name": "Jez", "guardians": {" SAM ": " Jez ", "": "x", "kit": 5, "a": "b"}}))
        self.assertEqual(st["guardians"], {"sam": "Jez", "a": "b"})
        self.assertEqual(load_state(enc({"name": "Jez", "guardians": ["x"]}))["guardians"], {})

    def test_garbage_gives_fresh_state(self):
        fresh = {"name": "", "arrows": None, "companions": [], "guardians": {}, "range": "outdoor"}
        for raw in [None, "", "!!!", "not-base64-json", enc([1, 2, 3]), enc("str"), enc(None),
                    base64.urlsafe_b64encode(b"\xff\xfe").decode(),
                    base64.urlsafe_b64encode(b"[" * 2000).decode()]:   # deep nesting
            self.assertEqual(load_state(raw), fresh, raw)

    def test_wrong_types_inside_are_cleaned(self):
        st = load_state(enc({"name": ["x"], "arrows": "500", "companions": {"a": 1}}))
        self.assertEqual(st, {"name": "", "arrows": None, "companions": [], "guardians": {}, "range": "outdoor"})
        st = load_state(enc({"name": "Jez", "arrows": 3,
                             "companions": [{"name": "Jez"}, {"name": "Kim", "arrows": 4, "checked": 1}, 7]}))
        self.assertEqual(st["companions"], [{"name": "Kim", "arrows": 4, "checked": True}])

    def test_oversized_cookie_rejected(self):
        raw = enc({"name": "Jez", "pad": "x" * 5000})
        self.assertGreater(len(raw), COOKIE_MAX)
        self.assertEqual(load_state(raw)["name"], "")

    def test_dump_stays_under_limit(self):
        st = {"name": "N" * 500, "arrows": 1,
              "companions": [{"name": f"{i}" + "y" * 500, "arrows": 1, "checked": True} for i in range(50)]}
        raw = dump_state(st)
        self.assertLessEqual(len(raw), COOKIE_MAX)
        back = load_state(raw)
        self.assertEqual(len(back["name"]), NAME_MAX)
        self.assertEqual(len(back["companions"]), COMPANIONS_MAX)

    def test_cookie_safe_characters(self):
        raw = dump_state({"name": 'O\'Brien "Jr"; x=1, é', "arrows": 1, "companions": []})
        self.assertRegex(raw, r"^[A-Za-z0-9_-]+$")
        self.assertEqual(load_state(raw)["name"], 'O\'Brien "Jr"; x=1, é')


class MemberPin(unittest.TestCase):
    def test_no_pin_means_open(self):
        self.assertTrue(member_pin_ok(None, "", "secret"))

    def test_valid_token(self):
        tok = member_pin_token("1234", "secret")
        self.assertTrue(member_pin_ok(tok, "1234", "secret"))
        self.assertNotIn("1234", tok)

    def test_changed_pin_or_secret_invalidates(self):
        tok = member_pin_token("1234", "secret")
        self.assertFalse(member_pin_ok(tok, "9999", "secret"))
        self.assertFalse(member_pin_ok(tok, "1234", "other-secret"))

    def test_missing_or_bad_token(self):
        for tok in [None, "", 123, "1234", "x" * 32]:
            self.assertFalse(member_pin_ok(tok, "1234", "secret"), tok)


if __name__ == "__main__":
    unittest.main()
