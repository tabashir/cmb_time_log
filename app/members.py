"""Pure helpers for the member form: names, arrow counts, companions, the remember-me cookie.
No Flask, no DB."""
import base64
import hashlib
import hmac
import json
import re

NAME_MAX = 60
ARROWS_MAX = 99
COMPANIONS_MAX = 5
COOKIE_MAX = 3000          # encoded bytes; browsers allow ~4096 per cookie
RANGES = ("outdoor", "indoor")   # first = default (pre-ranges data is outdoor)
GUESTS_MAX = 3             # guest rows on the sign-in form
GUEST_PREFIX = "guest:"    # guest name_key prefix, so a guest never collides with a member


def clean_name(raw, max_len=NAME_MAX):
    """Collapse whitespace, trim, cap length."""
    if not isinstance(raw, str):
        return ""
    return re.sub(r"\s+", " ", raw).strip()[:max_len]


def parse_arrows(raw):
    """Whole number 0..ARROWS_MAX from a form/cookie value, else None."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 0 <= raw <= ARROWS_MAX else None
    if not isinstance(raw, str):
        return None
    raw = raw.strip()
    if not re.fullmatch(r"[0-9]{1,3}", raw):
        return None
    n = int(raw)
    return n if n <= ARROWS_MAX else None


def normalise_companions(main_name, items, cap=COMPANIONS_MAX):
    """items: iterable of dicts with name/arrows/checked. Returns cleaned list:
    names normalised, empties dropped, duplicates (case-insensitive, including the
    main name) dropped keeping the first, capped at `cap`."""
    seen = {clean_name(main_name).lower()} - {""}
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        name = clean_name(it.get("name"))
        key = name.lower()
        if not name or key in seen:
            continue
        seen.add(key)
        out.append({"name": name, "arrows": parse_arrows(it.get("arrows")), "checked": bool(it.get("checked"))})
        if len(out) >= cap:
            break
    return out


def clean_range(raw):
    """'outdoor' / 'indoor'; anything else -> the default (outdoor)."""
    return raw if raw in RANGES else RANGES[0]


def guest_key(name):
    return GUEST_PREFIX + clean_name(name).lower()


def is_guest_key(key):
    return isinstance(key, str) and key.startswith(GUEST_PREFIX)


GUARDIAN_CHOICES_MAX = 8


def clean_guardian_choices(raw):
    """{junior name/key: guardian name} -> {junior_key: guardian name}, cleaned and capped."""
    out = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        k, v = clean_name(k).lower(), clean_name(v)
        if k and v:
            out[k] = v
        if len(out) >= GUARDIAN_CHOICES_MAX:
            break
    return out


def empty_state():
    return {"name": "", "arrows": None, "companions": [], "guardians": {}, "range": RANGES[0]}


def load_state(raw):
    """Parse the cookie. Anything unexpected -> fresh empty state (never raises)."""
    if not raw or not isinstance(raw, str) or len(raw) > COOKIE_MAX:
        return empty_state()
    try:
        data = json.loads(base64.urlsafe_b64decode(raw.encode() + b"=" * (-len(raw) % 4)))
    except (ValueError, TypeError, RecursionError):
        return empty_state()
    if not isinstance(data, dict):
        return empty_state()
    name = clean_name(data.get("name"))
    comps = data.get("companions")
    return {
        "name": name,
        "arrows": parse_arrows(data.get("arrows")),
        "companions": normalise_companions(name, comps if isinstance(comps, list) else []),
        "guardians": clean_guardian_choices(data.get("guardians")),
        "range": clean_range(data.get("range")),
    }


def dump_state(state):
    """Encode for the cookie (base64url JSON, no padding). Drops companions if over size."""
    st = {"name": clean_name(state.get("name")), "arrows": parse_arrows(state.get("arrows")),
          "companions": normalise_companions(state.get("name"), state.get("companions") or []),
          "guardians": clean_guardian_choices(state.get("guardians")),
          "range": clean_range(state.get("range"))}
    while True:
        raw = base64.urlsafe_b64encode(json.dumps(st, separators=(",", ":")).encode()).decode().rstrip("=")
        if len(raw) <= COOKIE_MAX or not (st["companions"] or st["guardians"]):
            return raw
        if st["guardians"]:
            st["guardians"].pop(next(iter(st["guardians"])))
        else:
            st["companions"] = st["companions"][:-1]


def member_pin_token(pin, secret):
    """Value stored in the signed session after a correct MEMBER_PIN. Derived from the PIN
    and the app secret, so the PIN itself isn't stored and changing the PIN (or the
    secret) invalidates every token issued before."""
    return hmac.new(str(secret).encode(), b"member-pin:" + str(pin).encode(), hashlib.sha256).hexdigest()[:32]


def member_pin_ok(token, pin, secret):
    """True if no PIN is configured, or `token` matches the current PIN."""
    if not pin:
        return True
    if not isinstance(token, str) or not token:
        return False
    return hmac.compare_digest(token, member_pin_token(pin, secret))
