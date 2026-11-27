"""Range sign-in/sign-out log. Flask + sqlite3, single file.

Run:  python app.py            (dev server on 0.0.0.0:5000)
Env:  ADMIN_PASSWORD  - required to use /admin (admin is disabled if unset)
      ADMIN_USER      - basic-auth username (default: admin)
      DATA_DIR        - folder for the DB and generated secret_key (default: ../db, i.e. <project>/db)
      DB_PATH         - sqlite file (default: $DATA_DIR/rangelog.db)
      SECRET_KEY      - signs the flash cookie (default: generated, saved in $DATA_DIR/secret_key)
      CLUB_NAME       - shown in page titles (default: Range Log)
      MAX_OPEN_HOURS  - cap for a sign-in never signed out (default: 3)
      KEYHOLDER_PIN   - if set, "Close range" requires this PIN; if unset anyone can close
      MEMBER_PIN      - if set, the sign-in page, every sign-in/out/close POST and the /on-range list
                        need this PIN (entered once per phone, remembered ~1 year)
"""
import csv
import hmac
import io
import os
import secrets
import sqlite3
import time
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Flask, Response, flash, g, redirect, render_template,
                   request, session, url_for)

import members
import supervision
import usage
from members import (ARROWS_MAX, COMPANIONS_MAX, GUESTS_MAX, NAME_MAX, RANGES, clean_name, clean_range,
                     guest_key, is_guest_key, parse_arrows)

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(os.path.dirname(HERE), "db")
DB_PATH = os.environ.get("DB_PATH") or os.path.join(DATA_DIR, "rangelog.db")
CLUB_NAME = os.environ.get("CLUB_NAME", "Range Log")
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
COOKIE_NAME = "member"            # base64url JSON: name, arrows, companions
OLD_COOKIE_NAME = "member_name"   # plain name, used before companions existed
COOKIE_AGE = 365 * 24 * 3600
# Flag entries whose stated time differs from server receipt by more than this.
DRIFT_FLAG = timedelta(minutes=15)
KEYHOLDER_PIN = os.environ.get("KEYHOLDER_PIN", "")
MEMBER_PIN = os.environ.get("MEMBER_PIN", "")
# A closure may not be dated further ahead of the server clock than this.
CLOSE_FUTURE_SLACK = timedelta(minutes=15)
MAX_OPEN = timedelta(hours=float(os.environ.get("MAX_OPEN_HOURS", 3)))
RANGE_LABELS = {"outdoor": "Outdoor", "indoor": "Indoor", "both": "Both ranges"}
# Closing checklist shown on the Close range page (reference only, nothing is ticked or stored).
CLOSING_CHECKLIST = {
    "outdoor": [
        "Flags away",
        "Path rope away",
        "Bosses away",
        "Trolley away",
        "Both sheds locked",
        "Gate locked",
    ],
    "indoor": [
        "Bosses away",
        "Nets back",
        "Cupboard locked",
        "Heaters off in range",
        "Heaters off in ante-room",
        "Heaters off in pistol range",
        "Range lights off",
        "Range door locked",
        "Reception lights off",
        "Door locked",
    ],
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    name_key    TEXT NOT NULL,          -- lower-cased name for matching
    action      TEXT NOT NULL CHECK (action IN ('in', 'out')),
    event_time  TEXT NOT NULL,          -- local time as entered: YYYY-MM-DDTHH:MM
    received_at TEXT NOT NULL,          -- server local time when POST arrived
    ip          TEXT
);
CREATE INDEX IF NOT EXISTS idx_entries_event ON entries(event_time);
CREATE INDEX IF NOT EXISTS idx_entries_name ON entries(name_key, event_time);
CREATE TABLE IF NOT EXISTS closures (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    closed_at     TEXT NOT NULL,        -- closing time as entered: YYYY-MM-DDTHH:MM
    received_at   TEXT NOT NULL,        -- server local time when POST arrived
    closed_by     TEXT NOT NULL,
    closed_by_key TEXT NOT NULL,
    signed_out    INTEGER NOT NULL,     -- how many people this closure signed out
    ip            TEXT
);
CREATE INDEX IF NOT EXISTS idx_closures_at ON closures(closed_at);
CREATE TABLE IF NOT EXISTS juniors (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT NOT NULL,
    name_key  TEXT NOT NULL UNIQUE,     -- lower-cased normalised name
    active    INTEGER NOT NULL DEFAULT 1,
    notes     TEXT
);
CREATE TABLE IF NOT EXISTS junior_guardians (
    junior_id     INTEGER NOT NULL REFERENCES juniors(id),
    guardian_name TEXT NOT NULL,
    guardian_key  TEXT NOT NULL,
    PRIMARY KEY (junior_id, guardian_key)
);
"""


def _secret_key():
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, "secret_key")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
        os.chmod(path, 0o600)
    with open(path) as f:
        return f.read().strip()


app = Flask(__name__)
app.config.update(
    SECRET_KEY=_secret_key(),
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_HTTPONLY=True,
    PERMANENT_SESSION_LIFETIME=timedelta(days=365),
)


# ---------- db ----------

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    try:
        with conn:
            conn.executescript(SCHEMA)
            # Columns added after the first release; migrate older DBs in place.
            # ADD COLUMN with a DEFAULT fills existing rows, so pre-ranges data becomes 'outdoor'.
            added = [("entries", "closure_id", "INTEGER REFERENCES closures(id)"),
                     ("entries", "arrows", "INTEGER"),          # arrows carried, sign-ins only
                     ("entries", "submitted_by", "TEXT"),       # who pressed the button (group sign-ins)
                     ("entries", "guardian", "TEXT"),           # juniors: guardian chosen at sign-in
                     ("entries", "guardian_absent", "INTEGER"), # juniors: 1 = chosen guardian not present / none registered
                     ("entries", "range", "TEXT NOT NULL DEFAULT 'outdoor'"),    # 'outdoor' | 'indoor'
                     ("entries", "guest_of", "TEXT"),           # guests: host member's name
                     ("closures", "range", "TEXT NOT NULL DEFAULT 'outdoor'")]   # 'outdoor' | 'indoor' | 'both'
            for table, col, ddl in added:
                cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                if col in cols:
                    continue
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                except sqlite3.OperationalError as e:   # another worker got there first
                    if "duplicate column" not in str(e):
                        raise
    finally:
        conn.close()


init_db()


# ---------- helpers ----------

def now_local():
    return datetime.now().replace(second=0, microsecond=0)


def parse_event_time(raw):
    """Accept datetime-local value (YYYY-MM-DDTHH:MM[:SS]); None if invalid."""
    try:
        return datetime.fromisoformat((raw or "").strip()).replace(second=0, microsecond=0, tzinfo=None)
    except ValueError:
        return None


def fmt_iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M")


def last_entry(name_key):
    return db().execute(
        "SELECT * FROM entries WHERE name_key = ? ORDER BY event_time DESC, id DESC LIMIT 1",
        (name_key,),
    ).fetchone()


def insert_entry(conn, name, key, action, event, received, ip, **extra):
    cols = {"name": name, "name_key": key, "action": action, "event_time": fmt_iso(event),
            "received_at": received.isoformat(timespec="seconds"), "ip": ip, **extra}
    conn.execute(f"INSERT INTO entries ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                 list(cols.values()))


def client_ip():
    return request.headers.get("X-Forwarded-For", request.remote_addr)


def latest_per_person():
    return db().execute(
        "SELECT * FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY name_key ORDER BY event_time DESC, id DESC) AS rn"
        " FROM entries) WHERE rn = 1"
    ).fetchall()


def current_presence():
    """(present, missing_signout) - see usage.presence."""
    return usage.presence(latest_per_person(), datetime.now())


def juniors_map():
    """Active juniors and their approved guardians: {junior_key: {"name", "guardians": {key: name}}}."""
    out = {}
    for r in db().execute(
            "SELECT j.name_key, j.name, g.guardian_key, g.guardian_name FROM juniors j"
            " LEFT JOIN junior_guardians g ON g.junior_id = j.id WHERE j.active = 1"):
        j = out.setdefault(r["name_key"], {"name": r["name"], "guardians": {}})
        if r["guardian_key"]:
            j["guardians"][r["guardian_key"]] = r["guardian_name"]
    return out


def present_rows_with_supervision():
    """Present-now rows as dicts, with junior/guardian/unsupervised info added."""
    present, missing = current_presence()
    J = juniors_map()
    unsup = set()   # a guardian only supervises on the same range
    for rg in RANGES:
        unsup |= supervision.unsupervised_now({r["name_key"] for r in present if r["range"] == rg}, J)
    rows = []
    for r in present:
        d = dict(r)
        d["guest"] = is_guest_key(r["name_key"])
        d["junior"] = r["name_key"] in J
        d["no_guardians"] = d["junior"] and not J[r["name_key"]]["guardians"]
        d["unsupervised"] = r["name_key"] in unsup
        rows.append(d)
    return rows, missing


def usage_days(start, end, rng=None):
    """Daily usage dicts for start..end, each with the junior 'unsupervised' periods.
    rng: 'outdoor' / 'indoor' for one range, None for both (occupied = either range in use).
    Loads a margin either side so sessions crossing midnight and long-open sign-ins pair correctly."""
    rows = db().execute(
        "SELECT * FROM entries WHERE event_time >= ? AND event_time < ? ORDER BY event_time, id",
        ((start - timedelta(days=2)).isoformat(), (end + timedelta(days=2)).isoformat()),
    ).fetchall()
    if rng:
        rows = [r for r in rows if r["range"] == rng]
    now = datetime.now()
    sessions, unmatched = usage.build_sessions(rows, now, max_open=MAX_OPEN)
    # Supervision is worked out per range: a guardian on the other range doesn't count.
    per_range = [usage.build_sessions([r for r in rows if r["range"] == rg], now, max_open=MAX_OPEN)[0]
                 for rg in ([rng] if rng else RANGES)]
    J = juniors_map()
    days, d = [], start
    while d <= end:
        u = usage.day_usage(sessions, unmatched, d)
        u["unsupervised"] = sorted((t for s in per_range for t in supervision.unsupervised_intervals(s, J, d)),
                                   key=lambda t: (t[1], t[0]))
        u["unsup_seconds"] = int(sum((b - a).total_seconds() for _, a, b in u["unsupervised"]))
        days.append(u)
        d += timedelta(days=1)
    return days


@app.template_filter("hm")
def hm(iso):
    return iso[11:16]


@app.template_filter("nice")
def nice(iso):
    dt = datetime.fromisoformat(iso)
    if dt.date() == date.today():
        return f"{dt:%H:%M} today"
    if dt.date() == date.today() - timedelta(days=1):
        return f"{dt:%H:%M} yesterday"
    return f"{dt:%H:%M} on {dt:%a %d %b %Y}"


@app.template_filter("dur")
def dur(seconds):
    return usage.fmt_duration(seconds)


@app.template_filter("hours")
def hours(h):
    return f"{h:g} h"


# ---------- member page ----------

def load_member_state():
    st = members.load_state(request.cookies.get(COOKIE_NAME))
    if not st["name"]:   # fall back to the pre-companions cookie
        st["name"] = clean_name(request.cookies.get(OLD_COOKIE_NAME, ""))
    return st


def save_member_state(resp, state):
    resp.set_cookie(COOKIE_NAME, members.dump_state(state), max_age=COOKIE_AGE, samesite="Lax",
                    httponly=True, secure=request.is_secure)
    if OLD_COOKIE_NAME in request.cookies:
        resp.delete_cookie(OLD_COOKIE_NAME)
    return resp


def form_state():
    """Member state as posted: main name/arrows plus companion rows (and the 'Add person' box,
    which counts as a ticked companion). Returns (state, raw_main_arrows, raw_companion_arrows)."""
    f = request.form
    name = clean_name(f.get("name"))
    rows, raw_arrows, raw_guardians = [], {}, {name.lower(): f.get("g_main", "")}
    for i in range(COMPANIONS_MAX * 2):
        cname = clean_name(f.get(f"c{i}_name"))
        if cname:
            rows.append({"name": cname, "arrows": f.get(f"c{i}_arrows", ""), "checked": bool(f.get(f"c{i}_on"))})
            raw_arrows.setdefault(cname.lower(), f.get(f"c{i}_arrows", ""))
            raw_guardians.setdefault(cname.lower(), f.get(f"c{i}_guardian", ""))
    add = clean_name(f.get("add_name"))
    if add:
        rows.append({"name": add, "arrows": f.get("add_arrows", ""), "checked": True})
        raw_arrows.setdefault(add.lower(), f.get("add_arrows", ""))
    comps = members.normalise_companions(name, rows)
    # Keep the last remembered arrow counts where the form left them blank/invalid.
    prev = load_member_state()
    prev_arrows = {c["name"].lower(): c["arrows"] for c in prev["companions"]}
    for c in comps:
        if c["arrows"] is None:
            c["arrows"] = prev_arrows.get(c["name"].lower())
    arrows = parse_arrows(f.get("arrows"))
    state = {"name": name, "arrows": prev["arrows"] if arrows is None else arrows, "companions": comps,
             "guardians": dict(prev["guardians"]), "range": clean_range(f.get("range") or prev["range"])}
    return state, f.get("arrows", ""), raw_arrows, raw_guardians


@app.get("/")
def index():
    st = load_member_state()
    name = clean_name(request.args.get("name")) or st["name"]
    action = request.args.get("action")
    if action not in ("in", "out"):
        action = None
    people = [name] + [c["name"] for c in st["companions"]] if name else []
    statuses = [(p, e) for p in people if (e := last_entry(p.lower()))]
    present, _ = current_presence()
    J = juniors_map()
    group_keys = {name.lower()} | {c["name"].lower() for c in st["companions"] if c["checked"]}
    # Juniors' guardian choice: only guardians on the range this phone has selected count as "on range".
    present_keys = {r["name_key"] for r in present if r["range"] == st["range"]}
    display = {r["name_key"]: r["name"] for r in present}
    display.update({p.lower(): p for p in people})
    host_keys = {p.lower() for p in people}
    # All guests on the range; the ones this phone's group brought get a "sign out with me" tick box.
    guests_on = [dict(r, mine=(r["guest_of"] or "").lower() in host_keys)
                 for r in present if is_guest_key(r["name_key"])]

    def gsel(person):
        key = person.lower()
        if key not in J:
            return None
        opts, default = supervision.guardian_options(key, J, present_keys, group_keys, name.lower(),
                                                     st["guardians"].get(key), display)
        return {"options": opts, "default": default}
    since = {r["name_key"]: r["event_time"][11:16] for r in present}
    # Arrows = what each person started with. Anyone on the range gets their current count prefilled,
    # so a range move keeps it unless they type a different number.
    cur = {r["name_key"]: r["arrows"] for r in present if r["arrows"] is not None}
    companions = [dict(c, gsel=gsel(c["name"]), since=since.get(c["name"].lower()),
                       arrows=cur.get(c["name"].lower(), c["arrows"])) for c in st["companions"]]
    main_arrows = cur.get(name.lower(), st["arrows"]) if name else st["arrows"]
    return render_template(
        "index.html",
        club=CLUB_NAME,
        name=name,
        arrows="" if main_arrows is None else main_arrows,
        companions=companions,
        main_gsel=gsel(name) if name else None,
        main_since=since.get(name.lower()) if name else None,
        can_add=len(st["companions"]) < COMPANIONS_MAX,
        manage=request.args.get("manage") == "1",
        action=action,
        statuses=statuses,
        present_count=len(present),
        range_counts=[(RANGE_LABELS[rg], sum(r["range"] == rg for r in present)) for rg in RANGES],
        ranges=[(rg, RANGE_LABELS[rg]) for rg in RANGES],
        selected_range=st["range"],
        guests_on=guests_on,
        guest_rows=range(GUESTS_MAX),
        server_now=fmt_iso(now_local()),
        name_max=NAME_MAX,
        arrows_max=ARROWS_MAX,
    )


# ---------- members' PIN ----------

# endpoint -> page to return to after the PIN. Admin uses its own password, not this.
PIN_GATED = {"index": "index", "log": "index", "close_range": "index", "on_range": "on_range"}


def member_pin_ok():
    return members.member_pin_ok(session.get("member_pin"), MEMBER_PIN, app.secret_key)


@app.before_request
def require_member_pin():
    """Sign-in page, sign-in/out/close POSTs and the who's-on list all need MEMBER_PIN (if set).
    Keeps bots and passers-by from typing random names in."""
    nxt = PIN_GATED.get(request.endpoint)
    if nxt and not member_pin_ok():
        return render_template("pin.html", club=CLUB_NAME, error=None, next=nxt), \
            403 if request.method == "POST" else 200


@app.post("/pin")
def member_pin():
    """Check MEMBER_PIN; on success remember it in the signed session for ~a year."""
    nxt = request.form.get("next")
    if nxt not in PIN_GATED.values():
        nxt = "index"
    if not MEMBER_PIN:
        return redirect(url_for(nxt))
    if hmac.compare_digest(request.form.get("pin", "").strip().encode(), MEMBER_PIN.encode()):
        session.permanent = True
        session["member_pin"] = members.member_pin_token(MEMBER_PIN, app.secret_key)
        return redirect(url_for(nxt))
    time.sleep(1)   # cheap brake on guessing
    return render_template("pin.html", club=CLUB_NAME, next=nxt, error="Wrong PIN. Ask a committee member."), 403


@app.get("/on-range")
def on_range():
    """Who is on the range now (today's open sign-ins only), grouped by range."""
    present, _ = present_rows_with_supervision()
    groups = []
    for rg in RANGES:
        people = [{"name": r["name"], "arrows": r["arrows"], "since": r["event_time"], "junior": r["junior"],
                   "guardian": r["guardian"], "unsupervised": r["unsupervised"], "no_guardians": r["no_guardians"],
                   "host": r["guest_of"] if r["guest"] else None}
                  for r in present if r["range"] == rg]
        groups.append({"label": RANGE_LABELS[rg], "people": people})
    return render_template("on_range.html", club=CLUB_NAME, groups=groups, total=len(present),
                           checked_at=now_local().strftime("%H:%M"))


def form_guests(group_keys):
    """Guest rows from the sign-in form. Returns ([(guest name, arrows or None)], error or None)."""
    guests, seen = [], set(group_keys)
    for i in range(GUESTS_MAX):
        gname = clean_name(request.form.get(f"guest{i}_name"))
        if not gname:
            continue
        if gname.lower() in seen:
            return [], f"{gname} is already listed. Nothing was saved."
        seen.add(gname.lower())
        guests.append((gname, parse_arrows(request.form.get(f"guest{i}_arrows", ""))))
    return guests, None


def sign_out_guest(state, gkey):
    """Sign one guest out on their own. Allowed for the host's group or any member on the range
    (e.g. the guest stayed on after the host left). The guest stays attributed to the original host;
    submitted_by records who signed them out."""
    name = state["name"]
    present = {p["name_key"]: p for p in current_presence()[0]}
    host_keys = {name.lower()} | {c["name"].lower() for c in state["companions"]}
    r = present.get(gkey)
    if not name:
        flash("Enter your name to sign a guest out.", "error")
        return save_member_state(redirect(url_for("index")), state)
    if not r or not is_guest_key(gkey):
        flash("That guest isn't on the range.", "error")
        return save_member_state(redirect(url_for("index")), state)
    if (r["guest_of"] or "").lower() not in host_keys and name.lower() not in present:
        flash("Only their host or a member on the range can sign a guest out.", "error")
        return save_member_state(redirect(url_for("index")), state)
    received = now_local()
    event = max(parse_event_time(request.form.get("event_time")) or received,
                datetime.fromisoformat(r["event_time"]))
    conn = db()
    with conn:
        insert_entry(conn, r["name"], gkey, "out", event, received, client_ip(), submitted_by=name,
                     range=r["range"], guest_of=r["guest_of"])
    flash(f"Signed out guest {r['name']} at {event:%H:%M}", "ok")
    return save_member_state(redirect(url_for("index")), state)


@app.post("/log")
def log():
    state, raw_main_arrows, raw_comp_arrows, raw_guardians = form_state()
    op = request.form.get("op", "")
    action = request.form.get("action")

    # Add / remove a companion: edits the cookie only, writes nothing to the DB.
    if op.startswith("remove:"):
        idx = op.split(":", 1)[1]
        if idx.isdigit() and int(idx) < len(state["companions"]):
            state["companions"].pop(int(idx))
        return save_member_state(redirect(url_for("index", manage=1)), state)
    if op.startswith("guest_out:"):
        return sign_out_guest(state, op.split(":", 1)[1])
    if op == "add" or action not in ("in", "out"):
        return save_member_state(redirect(url_for("index", manage=1 if op == "add" and clean_name(request.form.get("add_name")) else None)), state)

    def fail(msg):
        flash(msg, "error")
        return save_member_state(redirect(url_for("index")), state)

    name = state["name"]
    if not name:
        return fail("Please enter your name.")
    rng = state["range"]
    # Ticked people. The phone owner has a tick box too once there are companions (main_tick marks
    # that it was shown); without companions the owner is always included.
    owner_on = not request.form.get("main_tick") or bool(request.form.get("main_on"))
    # Arrows are validated from what was actually posted (not the remembered fallback).
    ticked = ([(name, parse_arrows(raw_main_arrows))] if owner_on else []) + [
        (c["name"], parse_arrows(raw_comp_arrows.get(c["name"].lower(), "")))
        for c in state["companions"] if c["checked"]]
    present_now = current_presence()[0]
    present_map = {r["name_key"]: r for r in present_now}
    ticked_guests = set(request.form.getlist("guest_leave"))
    leaving_guests = [] if action == "in" else [
        r for r in present_now if is_guest_key(r["name_key"]) and r["name_key"] in ticked_guests]

    # Each person is handled on their own. Sign-in: already on THIS range -> skipped (original sign-in,
    # arrows kept); on the OTHER range -> moved (old session closed at the sign-in time, new one opened
    # here, and their guests on the range move with them); not on -> signed in.
    # Sign-out only applies to people currently signed in.
    guests, skipped, open_in, moving, moving_guests = [], [], {}, {}, []
    if action == "in":
        def on_here(key):
            return key in present_map and present_map[key]["range"] == rng
        group = [(n, a) for n, a in ticked if not on_here(n.lower())]
        moving = {n.lower(): present_map[n.lower()] for n, _ in group if n.lower() in present_map}
        # Moving with the arrows box left blank: keep the count they started with.
        group = [(n, moving[n.lower()]["arrows"] if a is None and n.lower() in moving else a) for n, a in group]
        skipped = [f"{n} (on since {present_map[n.lower()]['event_time'][11:16]})"
                   for n, _ in ticked if on_here(n.lower())]
        guests, err = form_guests([n.lower() for n, _ in ticked])
        if err:
            return fail(err)
        skipped += [f"guest {n}" for n, _ in guests if on_here(guest_key(n))]
        guests = [(n, a) for n, a in guests if not on_here(guest_key(n))]
        new_guest_keys = {guest_key(n) for n, _ in guests}
        moving_guests = [r for r in present_now if is_guest_key(r["name_key"]) and r["range"] != rng
                         and (r["guest_of"] or "").lower() in moving and r["name_key"] not in new_guest_keys]
        if not group and not guests:
            return fail(("Already signed in: " + ", ".join(skipped) + ". " if skipped else "Tick who is signing in. ")
                        + "Nothing was saved.")
        bad = [n for n, a in group + guests if a is None]
        if bad:
            return fail(f"Enter the number of arrows (0–{ARROWS_MAX}) for: " + ", ".join(bad) + ". Nothing was saved.")
    else:
        # A sign-in left open from an earlier day can still be signed out (back-dated).
        for n, _ in ticked:
            e = present_map.get(n.lower()) or last_entry(n.lower())
            if e and e["action"] == "in":
                open_in[n.lower()] = e
        group = [(n, a) for n, a in ticked if n.lower() in open_in]
        skipped = [n for n, _ in ticked if n.lower() not in open_in]
        if not group and not leaving_guests:
            return fail(("Not signed in: " + ", ".join(skipped) + ". " if skipped else "Tick who is signing out. ")
                        + "Nothing was saved.")
    group_keys = [n.lower() for n, _ in group]

    # Junior rule: allow, but warn and flag (never block a sign-in or sign-out for it).
    J = juniors_map()
    display = {r["name_key"]: r["name"] for r in present_now}
    display.update({n.lower(): n for n, _ in group})
    checks, warnings = {}, []
    if action == "in":
        here = {r["name_key"] for r in present_now if r["range"] == rng}
        checks = supervision.check_signin(group_keys, raw_guardians, J, here, display)
        errors = [c["error"] for c in checks.values() if c["error"]]
        if errors:
            return fail(" ".join(errors) + " Nothing was saved.")
        for k, c in checks.items():
            jname = display.get(k, J[k]["name"])
            if c["no_guardians"]:
                warnings.append(f"⚠ {jname} has no guardians registered. Please tell a committee member.")
            elif c["absent"]:
                warnings.append(f"⚠ {jname}'s guardian {c['guardian']} is not signed in.")
            if c["guardian"]:
                state["guardians"][k] = c["guardian"]
    else:
        for rg in RANGES:
            here = {r["name_key"] for r in present_now if r["range"] == rg}
            for k in supervision.orphaned_by_signout(set(group_keys) & here, here, J):
                warnings.append(f"⚠ {display.get(k, J[k]['name'])} is still on the range with no guardian present.")

    received = now_local()
    event = parse_event_time(request.form.get("event_time")) or received
    ip = client_ip()
    # Guests ticked "sign out with me" (ticked by default for the group's own guests) leave too.
    # Unticked guests stay on, still attributed to their host.
    conn = db()
    with conn:   # whole group in one transaction
        # Moving range: close the old session at the sign-in time (never before it started).
        movers = list(moving.values()) + moving_guests + [present_map[guest_key(n)] for n, _ in guests
                                                          if guest_key(n) in present_map]
        for p in movers:
            insert_entry(conn, p["name"], p["name_key"], "out", max(event, datetime.fromisoformat(p["event_time"])),
                         received, ip, submitted_by=name, range=p["range"], guest_of=p["guest_of"])
        for p in moving_guests:
            insert_entry(conn, p["name"], p["name_key"], "in", event, received, ip, arrows=p["arrows"],
                         submitted_by=name, range=rng, guest_of=p["guest_of"])
        for n, a in group:
            c = checks.get(n.lower())
            insert_entry(conn, n, n.lower(), action, event, received, ip,
                         arrows=a if action == "in" else None, submitted_by=name,
                         guardian=c["guardian"] if c else None,
                         guardian_absent=(1 if c["absent"] else 0) if c else None,
                         range=rng if action == "in" else open_in[n.lower()]["range"])
        for n, a in guests:
            insert_entry(conn, n, guest_key(n), "in", event, received, ip, arrows=a, submitted_by=name,
                         range=rng, guest_of=name)
        for r in leaving_guests:
            insert_entry(conn, r["name"], r["name_key"], "out", max(event, datetime.fromisoformat(r["event_time"])),
                         received, ip, submitted_by=name, range=r["range"], guest_of=r["guest_of"])

    when = f"{event:%H:%M}" if event.date() == received.date() else f"{event:%H:%M} on {event:%d %b %Y}"
    if action == "in":
        moved = movers
        new = [(n, a) for n, a in group if n.lower() not in moving]
        new_guests = [(n, a) for n, a in guests if guest_key(n) not in present_map]
        who = ", ".join(f"{n} ({a} arrow{'' if a == 1 else 's'})" for n, a in new)
        if new_guests:
            who += ("; guests: " if who else "Guests: ") + ", ".join(f"{n} ({a} arrow{'' if a == 1 else 's'})" for n, a in new_guests)
        if who:
            flash(f"Signed in ({RANGE_LABELS[rng].lower()}): {who} at {when}", "ok")
        if moved:
            flash(f"Moved to {RANGE_LABELS[rng].lower()} at {when}: " + ", ".join(
                f"{p['name']} (was {p['range']} since {p['event_time'][11:16]})" for p in moved), "ok")
        if skipped:
            flash("Already signed in, left as they were: " + ", ".join(skipped), "warn")
    else:
        if group:
            flash(f"Signed out: {', '.join(n for n, _ in group)} at {when}", "ok")
        if skipped:
            flash("Not signed in, so not signed out: " + ", ".join(skipped), "warn")
        if leaving_guests:
            flash("Guests signed out with you: " + ", ".join(r["name"] for r in leaving_guests), "ok")
    for w in warnings:
        flash(w, "warn")
    return save_member_state(redirect(url_for("index")), state)


@app.post("/forget")
def forget():
    resp = redirect(url_for("index"))
    resp.delete_cookie(COOKIE_NAME)
    resp.delete_cookie(OLD_COOKIE_NAME)
    return resp


# ---------- close range ----------

CLOSE_SCOPES = RANGES + ("both",)


def close_form():
    """Validate the close-range form. Returns (name, close_time, override, error).
    No explicit time: now rounded down to 15 min. Explicit HH:MM: snapped to 15 min."""
    name = clean_name(request.form.get("name"))
    now = now_local()
    override = (request.form.get("close_at") or "").strip()[:5]
    close_time = usage.round_down_15(now)
    if override:
        try:
            close_time = usage.snap_15(datetime.combine(now.date(), datetime.strptime(override, "%H:%M").time()))
        except ValueError:
            return name, close_time, override, "Enter the closing time as HH:MM."
    if not name:
        return name, close_time, override, "Enter your name to close the range."
    if close_time - now > CLOSE_FUTURE_SLACK:
        return name, close_time, override, "Closing time can't be in the future."
    return name, close_time, override, None


def todays_latest(day):
    """Latest record per person among people with entries on `day` (enough for to_close)."""
    return [r for r in latest_per_person() if r["event_time"][:10] == day.isoformat()]


@app.post("/close")
def close_range():
    name, close_time, override, error = close_form()
    if error and not name:
        flash(error, "error")
        return redirect(url_for("index"))
    now = now_local()
    # Everyone on the range now; nobody is signed out before their own sign-in.
    present = usage.to_close(todays_latest(now.date()), now)
    scope = request.form.get("scope")
    if scope not in CLOSE_SCOPES:   # default: the range the closer is on, else the one they selected
        mine = next((r for r in present if r["name_key"] == name.lower()), None)
        scope = mine["range"] if mine else clean_range(request.form.get("range"))
    targets = [dict(r, out_time=usage.close_out_time(datetime.fromisoformat(r["event_time"]), close_time))
               for r in present if scope == "both" or r["range"] == scope]
    page = dict(club=CLUB_NAME, name=name, close_time=close_time, override=override, scope=scope,
                targets=targets, need_pin=bool(KEYHOLDER_PIN), error=error, default_time=not override,
                checklists=[(RANGE_LABELS[rg], CLOSING_CHECKLIST[rg]) for rg in RANGES],
                scopes=[(s, RANGE_LABELS[s], sum(1 for r in present if s == "both" or r["range"] == s))
                        for s in CLOSE_SCOPES])

    if error or request.form.get("confirm") != "1":
        # Step 1 (and "Update list"): show who will be signed out. Nothing is written.
        return render_template("close.html", **page), 400 if error else 200

    if KEYHOLDER_PIN and not hmac.compare_digest(request.form.get("pin", "").encode(), KEYHOLDER_PIN.encode()):
        return render_template("close.html", **dict(page, need_pin=True, error="Wrong PIN.")), 403

    received = now_local()
    ip = client_ip()
    conn = db()
    with conn:   # one transaction
        cur = conn.execute(
            "INSERT INTO closures (closed_at, received_at, closed_by, closed_by_key, signed_out, ip, range)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (fmt_iso(close_time), received.isoformat(timespec="seconds"), name, name.lower(), len(targets), ip, scope),
        )
        for t in targets:
            insert_entry(conn, t["name"], t["name_key"], "out", t["out_time"], received, ip,
                         closure_id=cur.lastrowid, range=t["range"], guest_of=t["guest_of"])
    what = "Both ranges" if scope == "both" else f"{RANGE_LABELS[scope]} range"
    if targets:
        flash(f"{what} closed by {name} at {close_time:%H:%M}. Signed out: "
              + ", ".join(t["name"] for t in targets), "ok")
    else:
        flash(f"{what} closed by {name} at {close_time:%H:%M} — nobody was signed in", "ok")
    st = load_member_state()
    st["name"] = name
    return save_member_state(redirect(url_for("index")), st)


# ---------- admin ----------

def admin_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not ADMIN_PASSWORD:
            return Response("Admin disabled: set ADMIN_PASSWORD.", 503)
        auth = request.authorization
        ok = (auth is not None and auth.type == "basic"
              and hmac.compare_digest((auth.username or "").encode(), ADMIN_USER.encode())
              and hmac.compare_digest((auth.password or "").encode(), ADMIN_PASSWORD.encode()))
        if not ok:
            return Response("Login required.", 401, {"WWW-Authenticate": 'Basic realm="Range admin"'})
        return f(*args, **kwargs)
    return wrapper


def filtered_entries():
    today = date.today()
    start = request.args.get("from") or (today - timedelta(days=30)).isoformat()
    end = request.args.get("to") or today.isoformat()
    name = clean_name(request.args.get("name"))
    try:
        date.fromisoformat(start)
        date.fromisoformat(end)
    except ValueError:
        start, end = (today - timedelta(days=30)).isoformat(), today.isoformat()
    sql = ("SELECT e.*, c.closed_by FROM entries e LEFT JOIN closures c ON c.id = e.closure_id"
           " WHERE substr(e.event_time, 1, 10) BETWEEN ? AND ?")
    params = [start, end]
    if name:
        sql += " AND e.name_key LIKE ?"
        params.append(f"%{name.lower()}%")
    sql += " ORDER BY e.event_time DESC, e.id DESC"
    return db().execute(sql, params).fetchall(), {"from": start, "to": end, "name": name}


def drift_flag(row):
    ev = datetime.fromisoformat(row["event_time"])
    rx = datetime.fromisoformat(row["received_at"])
    return abs(ev - rx) > DRIFT_FLAG


def arg_date(key, default):
    try:
        return date.fromisoformat(request.args.get(key, ""))
    except ValueError:
        return default


def usage_range_args():
    """from/to for usage tables. Default: 1 Jan this year .. today. ?year=YYYY shortcut."""
    today = date.today()
    year = request.args.get("year", "")
    if year.isdigit() and len(year) == 4:
        start, end = date(int(year), 1, 1), date(int(year), 12, 31)
    else:
        start = arg_date("from", date(today.year, 1, 1))
        end = arg_date("to", today)
    end = min(end, today)
    if start > end:
        start = end
    if (end - start).days > 3 * 366:    # keep it cheap
        start = end - timedelta(days=3 * 366)
    return start, end


def usage_range_filter():
    """?range=outdoor|indoor for one range; anything else = both."""
    rng = request.args.get("range")
    return rng if rng in RANGES else None


def csv_response(header, rows, fname):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    for r in rows:
        # Prefix formula-like text so Excel doesn't execute it.
        w.writerow(["'" + c if isinstance(c, str) and c and c[0] in "=+-@" else c for c in r])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


def flags_text(d):
    out = []
    if d["estimated"]:
        out.append("estimated (missing sign-out: " + ", ".join(d["estimated"]) + ")")
    if d["unmatched"]:
        out.append("sign-out without sign-in: " + ", ".join(d["unmatched"]))
    if d.get("ongoing"):
        out.append("in progress: " + ", ".join(d["ongoing"]))
    return "; ".join(out)


def closures_between(start, end):
    return db().execute(
        "SELECT * FROM closures WHERE substr(closed_at, 1, 10) BETWEEN ? AND ? ORDER BY closed_at DESC, id DESC",
        (start, end),
    ).fetchall()


@app.get("/admin")
@admin_required
def admin():
    rows, filters = filtered_entries()
    present, missing = present_rows_with_supervision()
    day = arg_date("day", date.today())
    return render_template(
        "admin.html",
        club=CLUB_NAME,
        rows=rows,
        junior_keys=set(juniors_map()),
        filters=filters,
        present=present,
        missing=missing,
        day=usage_days(day, day)[0],
        day_closures=list(reversed(closures_between(day.isoformat(), day.isoformat()))),
        closures=closures_between(filters["from"], filters["to"]),
        max_open_h=f"{MAX_OPEN.total_seconds() / 3600:g}",
        drift=drift_flag,
        flags_text=flags_text,
    )


@app.get("/admin/usage")
@admin_required
def admin_usage():
    start, end = usage_range_args()
    rng = usage_range_filter()
    days = usage_days(start, end, rng)
    return render_template(
        "usage.html",
        club=CLUB_NAME,
        start=start,
        end=end,
        rng=rng,
        ranges=[(rg, RANGE_LABELS[rg]) for rg in RANGES],
        range_label=RANGE_LABELS[rng] if rng else "Both ranges",
        days=[d for d in reversed(days) if d["members"] or d["guests"] or d["unmatched"]],
        months=list(reversed(usage.monthly(days))),
        max_open_h=f"{MAX_OPEN.total_seconds() / 3600:g}",
        flags_text=flags_text,
        this_year=date.today().year,
    )


@app.get("/admin/export.csv")
@admin_required
def export_csv():
    rows, filters = filtered_entries()
    junior_keys = set(juniors_map())
    return csv_response(
        ["id", "name", "action", "event_time", "received_at", "ip", "arrows", "submitted_by",
         "source", "closure_id", "closed_by", "junior", "guardian", "guardian_absent", "range", "guest_of"],
        [[r["id"], r["name"], r["action"], r["event_time"], r["received_at"], r["ip"],
          "" if r["arrows"] is None else r["arrows"], r["submitted_by"] or "",
          "closure" if r["closure_id"] else "member", r["closure_id"] or "", r["closed_by"] or "",
          "yes" if r["name_key"] in junior_keys else "", r["guardian"] or "",
          "" if r["guardian_absent"] is None else r["guardian_absent"], r["range"], r["guest_of"] or ""]
         for r in reversed(rows)],
        f"range-log_{filters['from']}_{filters['to']}.csv",
    )


@app.get("/admin/closures.csv")
@admin_required
def export_closures():
    _, filters = filtered_entries()
    rows = closures_between(filters["from"], filters["to"])
    return csv_response(
        ["id", "closed_at", "received_at", "closed_by", "signed_out", "range", "ip"],
        [[r["id"], r["closed_at"], r["received_at"], r["closed_by"], r["signed_out"], r["range"], r["ip"]]
         for r in reversed(rows)],
        f"range-closures_{filters['from']}_{filters['to']}.csv",
    )


@app.get("/admin/usage-daily.csv")
@admin_required
def export_daily():
    start, end = usage_range_args()
    rng = usage_range_filter()
    days = usage_days(start, end, rng)
    return csv_response(
        ["date", "range", "rounded_hours", "raw_minutes", "members", "guests", "guests_with_host", "periods",
         "flags", "unsupervised_junior_minutes", "unsupervised_junior_periods"],
        [[d["date"].isoformat(), rng or "both", d["rounded_hours"], d["raw_seconds"] // 60, d["members"],
          len(d["guests"]), "; ".join(f"{gname} (guest of {host})" for gname, host in d["guests"]),
          " ".join(f"{a:%H:%M}-{'24:00' if b.date() > d['date'] else f'{b:%H:%M}'}" for a, b in d["periods"]),
          flags_text(d), d["unsup_seconds"] // 60,
          "; ".join(f"{n} {a:%H:%M}-{'24:00' if b.date() > d['date'] else f'{b:%H:%M}'}" for n, a, b in d["unsupervised"])]
         for d in days],
        f"range-usage-daily_{rng or 'both'}_{start}_{end}.csv",
    )


@app.get("/admin/usage-monthly.csv")
@admin_required
def export_monthly():
    start, end = usage_range_args()
    rng = usage_range_filter()
    months = usage.monthly(usage_days(start, end, rng))
    return csv_response(
        ["month", "range", "hours", "days_used", "members", "guest_visits", "includes_estimated",
         "includes_unmatched_signout", "days_with_unsupervised_juniors"],
        [[m["month"], rng or "both", m["hours"], m["days_used"], m["members"], m["guest_visits"],
          "yes" if m["estimated"] else "", "yes" if m["unmatched"] else "", m["unsupervised_days"]] for m in months],
        f"range-usage-monthly_{rng or 'both'}_{start}_{end}.csv",
    )


# ---------- admin: juniors and guardians ----------

def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def csrf_ok():
    return hmac.compare_digest(request.form.get("csrf", "").encode(), session.get("csrf", "").encode()) \
        and bool(session.get("csrf"))


@app.get("/admin/juniors")
@admin_required
def admin_juniors():
    juniors = [dict(r) for r in db().execute("SELECT * FROM juniors ORDER BY active DESC, name COLLATE NOCASE")]
    gs = {}
    for r in db().execute("SELECT * FROM junior_guardians ORDER BY guardian_name COLLATE NOCASE"):
        gs.setdefault(r["junior_id"], []).append(r)
    for j in juniors:
        j["guardians"] = gs.get(j["id"], [])
    return render_template("juniors.html", club=CLUB_NAME, juniors=juniors, csrf=csrf_token(), name_max=NAME_MAX)


@app.post("/admin/juniors")
@admin_required
def admin_juniors_post():
    if not csrf_ok():
        return Response("Form expired or invalid (CSRF). Go back, reload the page and try again.", 400)
    f, conn, op = request.form, db(), request.form.get("op", "")
    jid = f.get("junior_id", "")
    junior = conn.execute("SELECT * FROM juniors WHERE id = ?", (jid,)).fetchone() if jid.isdigit() else None
    with conn:
        if op == "add_junior":
            name = clean_name(f.get("name"))
            notes = (f.get("notes") or "").strip()[:200]
            if not name:
                flash("Enter the junior's name.", "error")
            else:
                existing = conn.execute("SELECT * FROM juniors WHERE name_key = ?", (name.lower(),)).fetchone()
                if existing:
                    conn.execute("UPDATE juniors SET active = 1, name = ?, notes = COALESCE(NULLIF(?, ''), notes)"
                                 " WHERE id = ?", (name, notes, existing["id"]))
                    flash(f"{name} is already on the list (now active).", "ok")
                else:
                    conn.execute("INSERT INTO juniors (name, name_key, notes) VALUES (?, ?, ?)",
                                 (name, name.lower(), notes))
                    flash(f"Added junior {name}. Now add their guardians.", "ok")
        elif op == "set_active" and junior:
            active = 1 if f.get("active") == "1" else 0
            conn.execute("UPDATE juniors SET active = ? WHERE id = ?", (active, junior["id"]))
            flash(f"{junior['name']} {'reactivated' if active else 'deactivated'}.", "ok")
        elif op == "add_guardian" and junior:
            g = clean_name(f.get("guardian"))
            if not g:
                flash("Enter the guardian's name.", "error")
            elif g.lower() == junior["name_key"]:
                flash("A junior can't be their own guardian.", "error")
            else:
                conn.execute("INSERT OR IGNORE INTO junior_guardians (junior_id, guardian_name, guardian_key)"
                             " VALUES (?, ?, ?)", (junior["id"], g, g.lower()))
                flash(f"{g} is now a guardian for {junior['name']}.", "ok")
        elif op == "remove_guardian" and junior:
            gk = clean_name(f.get("guardian_key")).lower()
            conn.execute("DELETE FROM junior_guardians WHERE junior_id = ? AND guardian_key = ?", (junior["id"], gk))
            flash(f"Guardian removed from {junior['name']}.", "ok")
        else:
            flash("Nothing changed.", "error")
    return redirect(url_for("admin_juniors") + (f"#j{junior['id']}" if junior else ""))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=bool(os.environ.get("FLASK_DEBUG")))
