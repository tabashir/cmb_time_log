# Range sign-in log

Members scan a QR code on the wall, type their name (remembered on their phone for a year), and tap **Sign in** or **Sign out**. The time defaults to now from the phone's clock and can be edited if someone forgot. Admins get who is on the range now, missing sign-outs, daily and monthly range-usage hours, and CSV exports.

Python 3 + Flask + SQLite. One file of app code (`app/app.py`), one file of pure calculation logic (`app/usage.py`), plus templates.

## Layout

| Path | What |
|---|---|
| `app/` | The application, copied into the image at `/app`. |
| `rootfs/` | Copied verbatim to `/` in the image. Holds `usr/local/bin/entrypoint.sh`, which fixes `/db` ownership, drops root and starts gunicorn. |
| `db/` | Data folder: `rangelog.db` and the generated `secret_key`. Bind-mounted at `/db` in the container and used directly by local runs. The contents are gitignored. |
| `Dockerfile`, `compose.yaml`, `.env.example` | Docker setup. Not copied into the image. |

## Run with Docker

```
cp .env.example .env
docker compose up -d --build
```

Edit `.env` first: at least `ADMIN_PASSWORD`. Then open http://localhost:8000 (change the port with `HOST_PORT`). The data lives in `./db` on the host, so the container can be deleted and rebuilt freely.

- Logs: `docker compose logs -f`
- Stop: `docker compose down`
- Tests in the container: `docker compose exec rangelog python -m unittest -v test_usage test_members test_supervision test_app`
- Status: `docker compose ps` shows the healthcheck result (an HTTP GET of `/` every 30 s).
- File ownership: the container starts as root only long enough to create `/db` and chown its contents to `PUID:PGID` (default `1000:1000`). It then runs gunicorn as that user. Set `PUID`/`PGID` in `.env` to your host user (`id -u` / `id -g`) so the files in `./db` are yours.
- Timezone: the image includes tzdata, and `TZ` (default `Europe/London`) controls what "today" and "on the range now" mean. Set it to the club's timezone.

## Run locally (no Docker)

```
cd app
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
ADMIN_PASSWORD=changeme .venv/bin/python app.py
```

Open http://localhost:5000 (members) and http://localhost:5000/admin (user `admin`, the password you set). Data goes in `../db` (the project's `db/`) unless `DATA_DIR` is set. To try it from your phone on the same wifi, use `http://<your-pc-ip>:5000`.

Run the tests (from `app/`): `.venv/bin/python -m unittest -v test_usage test_members test_supervision test_app`

## Environment variables

| Var | Default | Purpose |
|---|---|---|
| `ADMIN_PASSWORD` | unset | Required for `/admin`. If unset, admin returns 503. |
| `ADMIN_USER` | `admin` | Basic-auth username. |
| `DATA_DIR` | `<project>/db` (`/db` in Docker) | Folder for the DB and the generated `secret_key`. |
| `DB_PATH` | `$DATA_DIR/rangelog.db` | SQLite file. Back this up. |
| `SECRET_KEY` | generated | Signs the flash-message cookie. If unset, a random key is generated and saved as `$DATA_DIR/secret_key`. |
| `CLUB_NAME` | `Range Log` | Page heading. |
| `KEYHOLDER_PIN` | unset | If set, **Close range** requires this PIN. If unset, any member can close the range. |
| `MEMBER_PIN` | unset | If set, the sign-in page, every sign-in/out/close POST and the "who's on the range" list (`/on-range`) ask for this PIN once per phone. A signed cookie then keeps it unlocked for about a year, and changing the PIN locks every phone out again. Admin keeps its own password. If unset, everything member-facing is open to anyone with the link. |
| `MAX_OPEN_HOURS` | `3` | How long a sign-in that was never signed out is assumed to last for usage figures. |
| `TZ` | system | The server's timezone. "Today", "who's on now" and the default date are worked out in server-local time, so set this to the club's timezone (e.g. `TZ=Europe/London`). |
| `PORT` | `5000` | Dev server port only (`python app.py`). |
| `HOST_PORT` | `8000` | Docker only: host port mapped to the container's 8000. |
| `PUID` / `PGID` | `1000` | Docker only: the user and group the app runs as, and the owner of files in `./db`. |

## Pages

- `/`: the member page. `?name=Jez` pre-fills the name. `?action=in` or `?action=out` highlights a button. Opening the page never creates a record: you have to press a button (POST). After submitting you are redirected back with a confirmation such as "Signed in: Jez at 14:32". It also shows "N people on the range" or "Range empty". Names are only shown on the admin pages.
- **Arrows**: signing in records how many arrows each person **started with**, so they can be accounted for at the end. It's a per-person count and is never added up. A whole number from 0 to 99 (0 for a spectator or a child who isn't shooting). The server checks it. If any count is missing or invalid, the whole submission is rejected and nothing is saved. Sign-outs don't need a count. Anyone already on the range has their current count prefilled; when they move range the new session keeps that count unless they type a different number (a blank box also keeps it).
- **Companions** (family who usually come along): open **Add or remove people**, type a name (and arrows) and tap **Add**. Each remembered companion then gets a row in the main list: tap anywhere on the row to tick or untick them, and there is an arrows box beside it. Sign in and Sign out apply to you plus everyone ticked. That creates one entry per person, all at the same time and in one transaction, each recording who submitted it. A name left in the "Add person" box when you press Sign in is included too. You can have up to 5 companions. Names are cleaned up the same way as the main name, and duplicates (including your own name) are dropped. Add and remove are ordinary form posts, so they work without JavaScript, and they only change the cookie, never the log. Untick someone to sign the others in or out without them.
- **The remember-me cookie** (`member`) holds your name, your arrow count, and each companion's name, arrow count and last tick state, so the boxes are pre-ticked as last time. It is base64 JSON of about 1 KB at most, lasts 1 year, and is HttpOnly and SameSite=Lax. A broken or oversized cookie is ignored and you start fresh. An old `member_name` cookie from before this feature is still read for the name.
- **See who** (next to the headcount, shown only when someone is on the range) opens `/on-range`. It is a read-only list of who is on the range now, with each person's starting arrow count and sign-in time and a headcount per range ("Outdoor: 3 people"). It uses the same rule as admin's present-now list, shows nothing else (no missing sign-outs, no admin data), and refreshes every 60 s. It is behind `MEMBER_PIN` if that is set.
- **Add or remove people** is a fold-out panel under the buttons. **Remove** there forgets someone on this phone only. To leave someone out for one visit, untick them in the main list instead.
- At the very bottom are small **Admin · Usage reports** links for the committee. They still need the admin password.
- **Indoor / outdoor**: members pick the range when signing in (remembered on the phone; companions and guests share it). Signing in on the other range from the one you're on means you've moved: your session there is closed at that time and a new one opened on the new range, and any guests on with you move too. Signing in again on the same range is ignored (your original time stays). "See who" lists each range separately. Data from before ranges existed is treated as outdoor.
- **Group sign-in/out** (also how members log archers without a smartphone): once a phone has companions, "With you today" lists the owner too, each with a tick box and "on since HH:MM" if they're on. Sign in and Sign out apply to ticked people only, so a companion can be signed in or out without the owner and vice versa. Sign in skips anyone already on that range (their original time and arrows stay) and moves anyone on the other range; Sign out skips anyone not signed in.
- **Guests**: open "Bringing a guest?" and type up to 3 guest names with arrows. They're signed in with you, on your range, recorded with you as host. When you sign out, your guests on the range are listed with a "sign out with me" box, ticked by default; untick a guest who is staying on. A guest left on stays attributed to you and can be signed out later by their host's group or any member on the range (recorded as who signed them out), or by Close range. Guests count towards occupied time in reports but are listed separately ("Guests (host)") rather than as members.
- **Close range** (a small button at the bottom of the member page, kept separate from Sign in/out): signs out everyone on the chosen range (default: the one the closer is on; or both), and records who closed up. Closing time defaults to now rounded **down** to 15 min; the closer can enter a different time, which is snapped to the nearest 15 min and can't be in the future. Anyone who signed in at or after the closing time is signed out at the next 15-min mark after their sign-in (never a zero-length visit). A confirmation page lists who will be signed out and asks for the PIN if `KEYHOLDER_PIN` is set. Nothing is written until you confirm. If nobody is present, the closure is still recorded as proof the range was checked and locked.
- `/admin`: who is on the range now (with each person's starting arrow count and a headcount, plus "signed in by X" for companions), missing sign-outs, the usage for one chosen day (occupied periods, actual and rounded hours), and all entries with date and name filters plus CSV.
- `/admin/usage`: usage by month and by day for a date range (defaults to this year; there are year buttons). CSV: `/admin/usage-daily.csv`, `/admin/usage-monthly.csv`, both taking `?from=YYYY-MM-DD&to=YYYY-MM-DD` or `?year=YYYY`.
- `/admin/juniors` (**Juniors & guardians**): add, deactivate or reactivate juniors, and add or remove each junior's approved guardians. Each change is a POST protected by a session CSRF token, and the page works on a phone.

## Juniors and guardians

Club rule: a junior must have one of their pre-agreed guardians on the range. The app allows sign-ins and sign-outs regardless, but warns and flags anything that breaks the rule. It never blocks.

- **Matching.** Anyone being signed in, whether the main user or a ticked companion, whose name matches an active junior on the admin list is treated as a junior. Names match ignoring case and extra spaces, so put names in the list the way members type them, with capitals.
- **At sign-in** a junior's row gets a "Guardian with them today" dropdown of their approved guardians. Each option is marked *(you)*, *(with you)*, *(on range)* or *(not here)*.
  - **Default choice:** the main user if they're an approved guardian, otherwise the junior's last choice on this phone (remembered in the cookie), otherwise the only approved guardian who is here.
  - **No choice made:** the submission is rejected with nothing saved.
  - **Chosen guardian absent:** if the chosen guardian is neither on the range nor in the same submission, the sign-in is still saved. The entry gets `guardian_absent=1` and the confirmation shows "⚠ Sam's guardian Jez is not signed in".
  - **No guardians registered:** the junior can still sign in, with a flag and a warning.
- **On the range**, a junior is supervised if *any* of their approved guardians is there, not just the one they chose. "See who" and admin's on-range list show the chosen guardian against each junior, plus "⚠ no guardian present" when none of their guardians is there.
- **Guardian signing out:** if that leaves one of their juniors with no approved guardian on the range, the sign-out confirmation adds "⚠ Sam is still on the range with no guardian present". The sign-out still goes through. Close range is unchanged and signs everyone out.
- **Reports:**
  - The entries list and CSV gain `junior`, `guardian` and `guardian_absent` columns.
  - The admin day view lists the periods when a junior was on the range with none of their guardians present. This uses the same pairing and capping rules as usage: the junior's time minus the combined time of all their guardians.
  - The daily table and CSV show unsupervised junior time.
  - The monthly table and CSV count the days that had any.
- **Historical evaluation uses the current guardian list.** No snapshot is taken at sign-in, so if you change a junior's guardians, past days are re-evaluated with the new list. Deactivating a junior removes them from all junior checks, including past days. Chosen guardians and the `guardian_absent` flag are stored on each entry and don't change.

## How the figures are calculated

All calculations use the time the member entered, not the time the server received the entry. Both are stored. In the admin entries list, ⚑ marks entries where the two differ by more than 15 minutes.

- **Present now**: the person's most recent entry is a sign-in from today. A sign-in from an earlier day with no sign-out goes under **Missing sign-out** instead.
- **Daily usage**: the total time at least one person was on the range. Overlapping visits are counted once, so it is not the sum of everyone's visits. Rounded to the nearest 0.5 h, with halves rounding up: 1h15 becomes 1.5 h, 1h14 becomes 1.0 h.
- **Missing sign-out**: the visit is ended at whichever comes first: `MAX_OPEN_HOURS` after sign-in, midnight, or that person's next sign-in. The day is flagged as estimated. A sign-in from today with no sign-out counts up to the current time and is shown as "in progress".
- **Sign-out with no sign-in**: ignored when adding up hours, but flagged. A sign-out more than 24 h after the open sign-in is treated the same way, and that sign-in counts as a missing sign-out.
- **Range closure**: a closure at time T signs out everyone whose latest entry is a sign-in from that day at or before T. People who signed in after T are not signed out by it, and anyone signing in after a closure is present again as normal. Stale sign-ins from earlier days are left alone and stay as estimated missing sign-outs. Closure sign-outs count as normal sign-outs, so the day is not marked as estimated. They are marked "range closed by X" in the entries list and `source=closure` in the CSV. The closures themselves are listed on `/admin` (CSV: `/admin/closures.csv`).
- **Visits over midnight** are split between the two days.
- **Monthly hours**: the sum of that month's rounded daily figures, so the monthly total matches the daily table exactly. Days used means days with any usage. Members means distinct names. Months containing estimated sign-outs are flagged.
- The entries list shows arrows and "(by X)" when someone else submitted the entry. The entries CSV has `arrows` and `submitted_by` columns.
- Names are matched case-insensitively, after trimming and collapsing spaces.

## Make the QR code

```
cd app && .venv/bin/python make_qr.py https://your-range-url.example/ qr.png
```

Print `qr.png` and put it on the wall. You can bake in a parameter if you like, e.g. `https://.../?action=in` for a QR code by the door.

## Production

Members' phones must be able to reach the app, so it has to live somewhere other than a laptop that goes home. Options:

1. **Cheap VPS** (about £4/month) with a domain and HTTPS. Run `docker compose up -d --build` behind Caddy, which handles HTTPS automatically. This is the most reliable option.
   - Set `HOST_PORT=127.0.0.1:8000` in `.env` so the app is reachable only through Caddy.
   - Caddyfile: `range.example.org { reverse_proxy 127.0.0.1:8000 }`
   - `restart: unless-stopped` brings the app back after a reboot.
   - Without Docker: `cd app && ADMIN_PASSWORD=... TZ=Europe/London .venv/bin/gunicorn --preload -w 2 -b 127.0.0.1:8000 app:app`, run as a systemd service.
2. **PythonAnywhere free tier**: create a Flask web app pointing at `app/app.py`, and set the env vars in the WSGI file. You get HTTPS on `yourname.pythonanywhere.com`. SQLite works fine at club scale.
3. **Raspberry Pi on the club wifi** (Docker works on a Pi too): only works for members who are on that wifi, and you'll need a fixed IP. There is no HTTPS unless you set it up. Fine if everyone uses the club wifi.

Use HTTPS anywhere public. Basic auth sends the admin password with every request.

**Back up `db/rangelog.db`.** These are safety records. A daily `sqlite3 db/rangelog.db ".backup backup-$(date +%F).db"` from cron is enough, and works while the app is running.

## Caveats

- **There is no identity check.** Anyone can type any name, including someone else's. This is a sign-in book, not access control. Name spelling matters: "Jez" and "Jeremy" count as two people.
- Times can be edited, so people can back-date entries. That is deliberate, for members who forget. Back-dated entries are flagged ⚑ in admin.
- Records cannot be edited or deleted through the app. To correct something, add the missing sign-out, or edit the DB with `sqlite3`.
- `KEYHOLDER_PIN` is a deterrent against accidental or casual closing, not real security: there is no rate limit on guessing it.
- The member page has no CSRF token. The worst a hostile site could do is add a fake entry, and cookies are SameSite=Lax. The admin pages are read-only. Existing databases are migrated automatically on start-up (a `closures` table and the `entries.closure_id`, `arrows` and `submitted_by` columns are added). Entries made before that have no arrow count.
