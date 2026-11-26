"""Pure logic: who is present, sign-in/out pairing, daily range usage. No Flask, no DB.

Events are dicts (or sqlite Rows) with keys: name, name_key, action ('in'/'out'),
event_time (ISO 'YYYY-MM-DDTHH:MM'), id. All times are naive local datetimes.

Rules (also shown in the admin UI):
- A session is a sign-in followed by that person's next sign-out.
- Sign-in with no sign-out ("missing sign-out"):
    * if it started today (relative to `now`): the person is still present; the
      session runs to `now` ("ongoing").
    * otherwise it is closed at the EARLIEST of: start + max_open, midnight at the
      end of the start day, or that person's next sign-in. Flagged as estimated.
- Sign-in followed by another sign-in: the first is treated as a missing sign-out (above).
- A sign-out more than max_span after the open sign-in is not paired with it:
  the sign-in becomes a missing sign-out and the sign-out is unmatched.
- Sign-out with no open sign-in ("unmatched"): ignored for duration, flagged.
- Sessions crossing midnight are split across days.
- Daily usage = length of the UNION of everyone's sessions on that day,
  rounded to the nearest 0.5 h, half-up (1h15 -> 1.5 h, 1h14 -> 1.0 h).
- Guests (name_key starting 'guest:', `guest_of` = host) occupy the range like anyone
  else but are counted separately from members and listed with their host.
- Range closure time: default = now rounded DOWN to the quarter hour; an explicit time is
  snapped to the nearest 15 min (7 min down, 8 min up). Anyone whose sign-in is at or
  after the closing time is signed out at the next 15-min mark strictly after their
  sign-in (19:40 -> 19:45, 19:45 -> 20:00), so no session is zero length.
"""
from dataclasses import dataclass
from datetime import datetime, time, timedelta

GUEST_PREFIX = "guest:"   # same as members.GUEST_PREFIX (kept here so usage stays dependency-free)
DEFAULT_MAX_OPEN = timedelta(hours=3)
DEFAULT_MAX_SPAN = timedelta(hours=24)


@dataclass
class Session:
    name_key: str
    name: str
    start: datetime
    end: datetime
    kind: str  # 'closed' | 'missing' | 'ongoing'
    host: str = ""  # guests: the member who brought them


def _host(ev):
    return (ev["guest_of"] if "guest_of" in _keys(ev) else None) or ""


def _dt(ev):
    return datetime.fromisoformat(ev["event_time"])


def _midnight_after(dt):
    return datetime.combine(dt.date() + timedelta(days=1), time())


def _sort_key(ev):
    return (ev["event_time"], ev["id"] if "id" in _keys(ev) else 0)


def _keys(ev):
    return ev.keys() if hasattr(ev, "keys") else ()


def build_sessions(events, now, max_open=DEFAULT_MAX_OPEN, max_span=DEFAULT_MAX_SPAN):
    """Pair events into sessions. Returns (sessions, unmatched_out_events)."""
    by_person = {}
    for ev in sorted(events, key=_sort_key):
        by_person.setdefault(ev["name_key"], []).append(ev)

    sessions, unmatched = [], []

    def close_missing(ev, start, next_in=None):
        end = min(start + max_open, _midnight_after(start))
        if next_in is not None:
            end = min(end, next_in)
        sessions.append(Session(ev["name_key"], ev["name"], start, end, "missing", _host(ev)))

    for evs in by_person.values():
        open_ev = None
        for ev in evs:
            t = _dt(ev)
            if ev["action"] == "in":
                if open_ev is not None:
                    close_missing(open_ev, _dt(open_ev), next_in=t)
                open_ev = ev
            else:  # out
                if open_ev is None:
                    unmatched.append(ev)
                    continue
                start = _dt(open_ev)
                if t - start > max_span:
                    close_missing(open_ev, start)
                    unmatched.append(ev)
                else:
                    sessions.append(Session(ev["name_key"], open_ev["name"], start, t, "closed", _host(open_ev)))
                open_ev = None
        if open_ev is not None:
            start = _dt(open_ev)
            if start.date() == now.date():
                sessions.append(Session(open_ev["name_key"], open_ev["name"], start, max(start, now), "ongoing",
                                        _host(open_ev)))
            else:
                close_missing(open_ev, start)
    return sessions, unmatched


def merge_intervals(intervals):
    """Union of (start, end) intervals -> sorted, non-overlapping list. Touching intervals merge."""
    merged = []
    for s, e in sorted(i for i in intervals if i[1] > i[0]):
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def round_half_hour(seconds):
    """Nearest 0.5 h, half-up. Returns hours as float."""
    return int((seconds + 900) // 1800) / 2


def day_usage(sessions, unmatched, day):
    """Usage for one calendar day from already-built sessions."""
    d0 = datetime.combine(day, time())
    d1 = d0 + timedelta(days=1)
    clipped, members, guests, estimated, ongoing = [], set(), {}, set(), set()
    for s in sessions:
        overlaps = s.start < d1 and s.end > d0
        zero_len_in_day = s.start == s.end and d0 <= s.start < d1
        if not (overlaps or zero_len_in_day):
            continue
        if s.name_key.startswith(GUEST_PREFIX):
            guests.setdefault(s.name_key, (s.name, s.host))
        else:
            members.add(s.name_key)
        if s.kind == "missing":
            estimated.add(s.name)
        elif s.kind == "ongoing":
            ongoing.add(s.name)
        if overlaps:
            clipped.append((max(s.start, d0), min(s.end, d1)))
    periods = merge_intervals(clipped)
    raw = sum((e - s).total_seconds() for s, e in periods)
    unmatched_names = sorted({ev["name"] for ev in unmatched if _dt(ev).date() == day})
    return {
        "date": day,
        "periods": periods,
        "raw_seconds": int(raw),
        "rounded_hours": round_half_hour(raw),
        "members": len(members),
        "member_keys": members,
        "guests": sorted(guests.values(), key=lambda g: (g[1].lower(), g[0].lower())),  # [(guest, host)]
        "estimated": sorted(estimated),
        "ongoing": sorted(ongoing),
        "unmatched": unmatched_names,
    }


def usage_range(events, start_day, end_day, now, **kw):
    """One day_usage dict per day, start_day..end_day inclusive.
    `events` should include at least max_span of history before start_day."""
    sessions, unmatched = build_sessions(events, now, **kw)
    out, d = [], start_day
    while d <= end_day:
        out.append(day_usage(sessions, unmatched, d))
        d += timedelta(days=1)
    return out


def monthly(days):
    """Aggregate day_usage dicts into one row per month (YYYY-MM).
    hours = sum of the days' ROUNDED hours, so it matches the daily table exactly."""
    months = {}
    for d in days:
        key = d["date"].strftime("%Y-%m")
        m = months.setdefault(key, {"month": key, "hours": 0.0, "days_used": 0,
                                    "member_keys": set(), "estimated": False, "unmatched": False,
                                    "unsupervised_days": 0, "guest_visits": 0})
        m["hours"] += d["rounded_hours"]
        if d["raw_seconds"] > 0:
            m["days_used"] += 1
        m["member_keys"] |= d["member_keys"]
        m["estimated"] |= bool(d["estimated"])
        m["unmatched"] |= bool(d["unmatched"])
        m["unsupervised_days"] += 1 if d.get("unsupervised") else 0
        m["guest_visits"] += len(d.get("guests", ()))
    for m in months.values():
        m["members"] = len(m["member_keys"])
    return [months[k] for k in sorted(months)]


def presence(events, now):
    """Latest record per person. Returns (present, missing_signout), each a list of
    the person's latest 'in' event. present = signed in today with no later sign-out;
    missing_signout = latest record is a sign-in from a previous day."""
    latest = {}
    for ev in sorted(events, key=_sort_key):
        latest[ev["name_key"]] = ev
    present, missing = [], []
    for ev in latest.values():
        if ev["action"] != "in":
            continue
        (present if _dt(ev).date() == now.date() else missing).append(ev)
    present.sort(key=_sort_key)
    missing.sort(key=_sort_key, reverse=True)
    return present, missing


def to_close(events, close_time):
    """Who a range closure at `close_time` signs out: people whose latest record is a
    sign-in on the closure's date at or before `close_time`. Stale sign-ins from earlier
    days are left alone (they stay missing/estimated), as are people whose sign-in is
    after the closing time or who already have a later sign-out."""
    present, _ = presence(events, close_time)
    return [ev for ev in present if _dt(ev) <= close_time]


def round_down_15(t):
    """Default closing time: t rounded DOWN to :00/:15/:30/:45."""
    return t.replace(minute=t.minute - t.minute % 15, second=0, microsecond=0)


def snap_15(t):
    """Explicit closing time: nearest :00/:15/:30/:45 (up to 7 min down, 8+ min up).
    Never moves to the next day: 23:53 -> 23:45, not 00:00."""
    t = t.replace(second=0, microsecond=0)
    base = t.replace(minute=t.minute - t.minute % 15)
    out = base + timedelta(minutes=15) if t.minute % 15 >= 8 else base
    return out if out.date() == t.date() else base


def close_out_time(signin_time, close_time):
    """Sign-out time a closure gives one person: the closing time, unless that is at or
    before their sign-in, then the next 15-min mark strictly after the sign-in."""
    if close_time > signin_time:
        return close_time
    t = signin_time.replace(second=0, microsecond=0)
    return t.replace(minute=t.minute - t.minute % 15) + timedelta(minutes=15)


def fmt_duration(seconds):
    h, m = divmod(int(seconds) // 60, 60)
    return f"{h}h {m:02d}m"
