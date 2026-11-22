# Range sign-in log

Members scan a QR code on the wall, type their name (remembered on their phone for a year), and tap **Sign in** or **Sign out**. The time defaults to now from the phone's clock and can be edited if someone forgot. Admins get who is on the range now, missing sign-outs, daily and monthly range-usage hours, and CSV exports.

Python 3 + Flask + SQLite. One file of app code (`app.py`), one file of pure calculation logic (`usage.py`), plus templates.

## Run locally

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
ADMIN_PASSWORD=changeme .venv/bin/python app.py
```

Open http://localhost:5000 (members) and http://localhost:5000/admin (user `admin`, the password you set). To try it from your phone on the same wifi, use `http://<your-pc-ip>:5000`.

Run the tests: `.venv/bin/python -m unittest -v test_usage`

## Environment variables

| Var | Default | Purpose |
|---|---|---|
| `ADMIN_PASSWORD` | unset | Required for `/admin`. If unset, admin returns 503. |
| `ADMIN_USER` | `admin` | Basic-auth username. |
| `DB_PATH` | `./rangelog.db` | SQLite file. Back this up. |
| `SECRET_KEY` | generated | Signs the flash-message cookie. If unset, a random key is generated and saved as `secret_key` next to the DB. |
| `CLUB_NAME` | `Range Log` | Page heading. |
| `KEYHOLDER_PIN` | unset | If set, **Close range** requires this PIN. If unset, any member can close the range. |
| `MAX_OPEN_HOURS` | `3` | How long a sign-in that was never signed out is assumed to last for usage figures. |
| `TZ` | system | The server's timezone. "Today", "who's on now" and the default date are worked out in server-local time, so set this to the club's timezone (e.g. `TZ=Europe/London`). |
| `PORT` | `5000` | Dev server port only. |

## Pages

- `/`: the member page. `?name=Jez` pre-fills the name. `?action=in` or `?action=out` highlights a button. Opening the page never creates a record: you have to press a button (POST). After submitting you are redirected back with a confirmation such as "Signed in: Jez at 14:32". It also shows "N people on the range" or "Range empty". Names are only shown on the admin pages.
- **Close range** (a small button at the bottom of the member page, kept separate from Sign in/out): signs out everyone on the range at the time in the date/time field, and records who closed up. A confirmation page lists who will be signed out ("This will sign out: Alice, Bob") and asks for the PIN if `KEYHOLDER_PIN` is set. Nothing is written until you confirm. The closer is signed out too if they were signed in. If nobody is present, the closure is still recorded as proof the range was checked and locked. The closing time must be today and can't be in the future.
- `/admin`: who is on the range now, missing sign-outs, the usage for one chosen day (occupied periods, actual and rounded hours), and all entries with date and name filters plus CSV.
- `/admin/usage`: usage by month and by day for a date range (defaults to this year; there are year buttons). CSV: `/admin/usage-daily.csv`, `/admin/usage-monthly.csv`, both taking `?from=YYYY-MM-DD&to=YYYY-MM-DD` or `?year=YYYY`.

## How the figures are calculated

All calculations use the time the member entered, not the time the server received the entry. Both are stored. In the admin entries list, ⚑ marks entries where the two differ by more than 15 minutes.

- **Present now**: the person's most recent entry is a sign-in from today. A sign-in from an earlier day with no sign-out goes under **Missing sign-out** instead.
- **Daily usage**: the total time at least one person was on the range. Overlapping visits are counted once, so it is not the sum of everyone's visits. Rounded to the nearest 0.5 h, with halves rounding up: 1h15 becomes 1.5 h, 1h14 becomes 1.0 h.
- **Missing sign-out**: the visit is ended at whichever comes first: `MAX_OPEN_HOURS` after sign-in, midnight, or that person's next sign-in. The day is flagged as estimated. A sign-in from today with no sign-out counts up to the current time and is shown as "in progress".
- **Sign-out with no sign-in**: ignored when adding up hours, but flagged. A sign-out more than 24 h after the open sign-in is treated the same way, and that sign-in counts as a missing sign-out.
- **Range closure**: a closure at time T signs out everyone whose latest entry is a sign-in from that day at or before T. People who signed in after T are not signed out by it, and anyone signing in after a closure is present again as normal. Stale sign-ins from earlier days are left alone and stay as estimated missing sign-outs. Closure sign-outs count as normal sign-outs, so the day is not marked as estimated. They are marked "range closed by X" in the entries list and `source=closure` in the CSV. The closures themselves are listed on `/admin` (CSV: `/admin/closures.csv`).
- **Visits over midnight** are split between the two days.
- **Monthly hours**: the sum of that month's rounded daily figures, so the monthly total matches the daily table exactly. Days used means days with any usage. Members means distinct names. Months containing estimated sign-outs are flagged.
- Names are matched case-insensitively, after trimming and collapsing spaces.

## Make the QR code

```
.venv/bin/python make_qr.py https://your-range-url.example/ qr.png
```

Print `qr.png` and put it on the wall. You can bake in a parameter if you like, e.g. `https://.../?action=in` for a QR code by the door.

## Production

Members' phones must be able to reach the app, so it has to live somewhere other than a laptop that goes home. Options:

1. **Cheap VPS** (about £4/month) with a domain and HTTPS. Run gunicorn behind Caddy, which handles HTTPS automatically. This is the most reliable option.
   - `ADMIN_PASSWORD=... SECRET_KEY=... TZ=Europe/London DB_PATH=/srv/rangelog/rangelog.db .venv/bin/gunicorn -w 2 -b 127.0.0.1:8000 app:app`
   - Caddyfile: `range.example.org { reverse_proxy 127.0.0.1:8000 }`
   - Run gunicorn as a systemd service so it restarts on reboot.
2. **PythonAnywhere free tier**: create a Flask web app pointing at `app.py`, and set the env vars in the WSGI file. You get HTTPS on `yourname.pythonanywhere.com`. SQLite works fine at club scale.
3. **Raspberry Pi on the club wifi**: only works for members who are on that wifi, and you'll need a fixed IP. There is no HTTPS unless you set it up. Fine if everyone uses the club wifi.

Use HTTPS anywhere public. Basic auth sends the admin password with every request.

**Back up `rangelog.db`.** These are safety records. A daily `sqlite3 rangelog.db ".backup backup-$(date +%F).db"` from cron is enough.

## Caveats

- **There is no identity check.** Anyone can type any name, including someone else's. This is a sign-in book, not access control. Name spelling matters: "Jez" and "Jeremy" count as two people.
- Times can be edited, so people can back-date entries. That is deliberate, for members who forget. Back-dated entries are flagged ⚑ in admin.
- Records cannot be edited or deleted through the app. To correct something, add the missing sign-out, or edit the DB with `sqlite3`.
- `KEYHOLDER_PIN` is a deterrent against accidental or casual closing, not real security: there is no rate limit on guessing it.
- The member page has no CSRF token. The worst a hostile site could do is add a fake entry, and cookies are SameSite=Lax. The admin pages are read-only. Existing databases are migrated automatically on start-up (a `closures` table and an `entries.closure_id` column are added).
