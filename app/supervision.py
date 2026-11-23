"""Pure logic for the junior/guardian rule. No Flask, no DB.

`juniors` is a dict built from the admin list (active juniors only):
    {junior_key: {"name": "Sam", "guardians": {guardian_key: "Jez", ...}}}
Keys are lower-cased normalised names (members.clean_name(...).lower()).

Rules:
- At sign-in a junior picks one guardian from their approved list. If that guardian is
  neither on the range nor in the same submission, the sign-in is still recorded but
  flagged "guardian absent" and the member is warned.
- While on the range a junior is supervised if ANY of their approved guardians is on
  the range. A junior with no guardians registered is never supervised.
- Historical reports use the CURRENT guardian list (not a snapshot taken at sign-in).
"""
from datetime import datetime, time, timedelta

from usage import merge_intervals


def guardian_options(junior_key, juniors, present_keys, group_keys, main_key, remembered=None, display=None):
    """Options for a junior's guardian <select>.
    display: {key: name as the member typed it}, preferred over the admin list's spelling.
    Returns (options, default) where options = [(guardian_name, label), ...]."""
    display = display or {}
    j = juniors.get(junior_key)
    if not j:
        return [], ""
    opts = []
    for gkey, gname in sorted(j["guardians"].items(), key=lambda kv: kv[1].lower()):
        if gkey == junior_key:
            continue
        gname = display.get(gkey, gname)
        if gkey in group_keys:
            label = f"{gname} (with you)" if gkey != main_key else f"{gname} (you)"
        elif gkey in present_keys:
            label = f"{gname} (on range)"
        else:
            label = f"{gname} (not here)"
        opts.append((gname, label))
    names = {g.lower(): g for g, _ in opts}
    default = ""
    if main_key in names and main_key != junior_key:
        default = names[main_key]
    elif remembered and remembered.lower() in names:
        default = names[remembered.lower()]
    else:
        here = [g for g in names if g in present_keys or g in group_keys]
        if len(here) == 1:
            default = names[here[0]]
    return opts, default


def check_signin(group, choices, juniors, present_keys, display=None):
    """Validate guardian choices for a sign-in submission.

    group: list of person keys being signed in. choices: {junior_key: chosen name or ""}.
    present_keys: keys on the range before this submission.
    Returns {junior_key: {"guardian": name|None, "absent": bool, "no_guardians": bool,
                          "error": str|None}} for each junior in the group."""
    group_set = set(group)
    display = display or {}
    out = {}
    for key in group:
        j = juniors.get(key)
        if not j:
            continue
        approved = {g: display.get(g, n) for g, n in j["guardians"].items() if g != key}
        if not approved:
            out[key] = {"guardian": None, "absent": True, "no_guardians": True, "error": None}
            continue
        choice = (choices.get(key) or "").strip().lower()
        if choice not in approved:
            out[key] = {"guardian": None, "absent": False, "no_guardians": False,
                        "error": f"Choose which guardian {display.get(key, j['name'])} is with."}
            continue
        here = choice in present_keys or (choice in group_set and choice != key)
        out[key] = {"guardian": approved[choice], "absent": not here, "no_guardians": False, "error": None}
    return out


def is_supervised(junior_key, juniors, present_keys):
    j = juniors.get(junior_key)
    if not j:
        return True   # not a junior
    return any(g in present_keys for g in j["guardians"] if g != junior_key)


def unsupervised_now(present_keys, juniors):
    """Junior keys on the range with none of their approved guardians present."""
    return {k for k in present_keys if k in juniors and not is_supervised(k, juniors, present_keys)}


def orphaned_by_signout(leaving_keys, present_keys, juniors):
    """Juniors still on the range who lose their last present guardian because
    `leaving_keys` sign out. Returns sorted junior keys."""
    leaving = set(leaving_keys)
    after = set(present_keys) - leaving
    out = []
    for k in after:
        j = juniors.get(k)
        if not j:
            continue
        gs = set(j["guardians"]) - {k}
        if gs & leaving and not gs & after:
            out.append(k)
    return sorted(out)


def subtract_intervals(base, remove):
    """base minus union(remove). Both lists of (start, end). Returns sorted list."""
    cut = merge_intervals(remove)
    out = []
    for s, e in merge_intervals(base):
        cur = s
        for rs, re_ in cut:
            if re_ <= cur or rs >= e:
                continue
            if rs > cur:
                out.append((cur, rs))
            cur = max(cur, re_)
            if cur >= e:
                break
        if cur < e:
            out.append((cur, e))
    return out


def unsupervised_intervals(sessions, juniors, day):
    """Periods on `day` when a junior was on the range with none of their approved
    guardians present. sessions: usage.build_sessions output.
    Returns [(junior_name, start, end), ...] sorted by start."""
    d0 = datetime.combine(day, time())
    d1 = d0 + timedelta(days=1)
    by_key = {}
    for s in sessions:
        if s.start < d1 and s.end > d0:
            by_key.setdefault(s.name_key, []).append((max(s.start, d0), min(s.end, d1), s.name))
    out = []
    for jkey, j in juniors.items():
        mine = by_key.get(jkey)
        if not mine:
            continue
        cover = [(a, b) for g in j["guardians"] if g != jkey for a, b, _ in by_key.get(g, [])]
        name = mine[-1][2]
        for a, b in subtract_intervals([(a, b) for a, b, _ in mine], cover):
            out.append((name, a, b))
    return sorted(out, key=lambda t: (t[1], t[0]))
