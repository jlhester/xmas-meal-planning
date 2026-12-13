# Christmas 2026 meal planner

A small shared site for the family's 22–25 December menus: who's cooking what, what needs prepping when
and at which house, and what each meal is still missing. See [SPEC.md](SPEC.md) for the full spec and
checkpoints.

- **Zero dependencies**: Python 3.11+ standard library + SQLite. A vanilla-JS frontend with no build step.
- One process and one database file. First start seeds the plan from `app/seed.json` (transcribed from the
  family's planning note).

## Your family's data (kept out of git)

Names, houses, allergies and the starting menu are private and never committed:

| File | Holds | Committed example |
|---|---|---|
| `app/family.json` | title, people, admin, houses, allergen list, household info | `app/family.example.json` |
| `app/seed.json` | the starting menu (days, dishes, eating-out meals) | `app/seed.example.json` |
| `app/initial.db` | optional snapshot of an existing database (`deploy/snapshot-db.sh`) | none |

Copy the examples to start your own. Without them the app runs on the fictional example family. On first
start the family config is saved into the database, so later starts work without the file (a present file
always wins). The menu, claims, ticks and history only ever live in the database.

## Run it locally

```sh
python3 app/server.py                       # http://localhost:8025/, DB at ./data/xmas.db
PORT=8099 DB_PATH=/tmp/x.db python3 app/server.py
BASE_PATH=/christmas2026 python3 app/server.py   # http://localhost:8025/christmas2026/
SITE_PASSWORD=jingle python3 app/server.py       # asks for a passphrase once per browser
```

To start over from the seed, stop the server and delete the DB file (`data/xmas.db` plus any `-wal`/`-shm`
files next to it).

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8025` | listen port |
| `HOST` | `0.0.0.0` | listen address |
| `DB_PATH` | `./data/xmas.db` | SQLite file (seeded when empty) |
| `BASE_PATH` | empty | path prefix, for example `/christmas2026`, when served under a sub-path |
| `SITE_PASSWORD` | empty | shared family passphrase; empty = open |
| `FAMILY_FILE` | `app/family.json` | family config (falls back to the DB copy, then the example) |
| `SEED_FILE` | `app/seed.json` | starting menu for an empty database (falls back to the example) |
| `REQUIRE_FAMILY` | empty | `1` = refuse to start on example data (set in `fly.toml`) |
| `CLOUDFLARE_ONLY` | empty | `1` = serve only requests from Cloudflare's edge; visitor IP from `CF-Connecting-IP` |
| `INITIAL_DB` | `app/initial.db` | snapshot to start an empty volume from |
| `COOKIE_SECURE` | empty | `1` = HTTPS-only cookies (set in `fly.toml`) |
| `CLIENT_IP_HEADER` | empty | real-client-IP header for login rate limiting (`Fly-Client-IP` on Fly) |
| `ADMIN_PASSWORD` | empty | the admin's passphrase for deleting dishes; empty = nobody can delete |

## Tests

```sh
python3 -m unittest discover -s tests                                         # API, validation, gap checker, prefix, passphrase
uv run --no-project --with playwright python tests/e2e.py /tmp/xmas-shots      # browser flows + screenshots (uses installed Chrome)
```

## How it works

- **Activity log (admin only)**: the *Activity* tab, shown when the admin's name is picked and unlocked with
  `ADMIN_PASSWORD`, lists sign-ins, wrong passphrases, lockouts (once per address per 15 minutes), admin unlocks,
  name picks, visits (once per device per 6 hours) and every change, each with the device (a random id cookie
  set at sign-in, shown as e.g. "iPhone · Safari #3f2a") and address. It's stored in the database (`audit`,
  `devices` tables), since Fly keeps server logs only briefly. The shared passphrase means it shows which
  *device* did what, not proof of who; the sign-in page says that activity is logged. The everyone-visible
  "Recent changes" list doesn't include devices or addresses.
- **Day headings stay visible**: each day's heading sticks under the header while scrolling through that day.
- **Roles**: people pick their name (or view-only) in the browser. There are no accounts. Writes carry an
  `X-Person` header and the server rejects writes from view-only or unknown names.
- **Prep section**: a step is listed under a day's Prep when it's for a later meal: a later day, or that
  evening's dinner when the step is in the morning or midday (`app/plan.py: is_advance_step`).
- **Gap checker** (`app/plan.py: check`): brunch needs a main, a drink and fruit; dinner needs a main, a
  side, a vegetable and a drink (dessert is a softer note). It also lists unclaimed dishes, allergen flags,
  oven steps without a temperature, and more than 4 hours of oven time at one house on one day.
- **Removing dishes**: anyone signed in can *Suggest removal* (optional reason). The card is struck through,
  listed under Needs attention, and anyone can *Keep it*. Only the admin (from the family config) sees *Remove* / *Delete*, and the server
  also requires the admin cookie from `ADMIN_PASSWORD` (entered once per device), because picking the name
  the admin's name proves nothing.
- **Prep done**: `POST api/steps/<id>/done` with `{done}` records who ticked a step and when. Steps are rewritten
  on every edit, so the edit form sends each step's `id` and the server carries ticks over by id (only ids that
  belonged to that dish).
- **Deleting prep steps**: `DELETE api/steps/<id>`. Anyone signed in may do this, except for a dish's last step
  (409). Deleting a whole dish still needs the admin cookie.
- **Views**: Menu (cards), Summary (a compact table per day), Prep schedule (every step in time order).
- **Eating out**: `PUT api/meals/<date>/<brunch|dinner>` with `{restaurant, place, time, notes}`. Those meals skip
  the gap checks. Seeded for the 22nd and 23rd in `seed.json` under `restaurants`.
- Vocabularies (people, houses, categories, allergens) are in `app/config.py`. Household info (headcount,
  arrivals, allergy list) is in `app/seed.json` under `settings`.
- The page refreshes every 30 s while visible, so other people's claims show up.

## Hosting on Fly.io (chosen)

Public on the internet, away from the home network. Fly runs the Dockerfile as is, keeps the SQLite file on a
persistent volume (snapshotted daily), and serves HTTPS. Config: `fly.toml` (Ashburn, Virginia region, one small machine
that sleeps when idle). Never scale past one machine: SQLite lives on one volume.

First time:
```sh
curl -L https://fly.io/install.sh | sh          # installs flyctl to ~/.fly/bin
fly auth login
fly apps create xmas-meal-planner-2026                # name must be unique on Fly; match fly.toml
fly volumes create xmas_data -r iad -s 1 -a xmas-meal-planner-2026
fly secrets set SITE_PASSWORD='…' ADMIN_PASSWORD='…'   # type these yourself; never commit them
deploy/snapshot-db.sh /path/to/current/xmas.db   # optional: start from existing data instead of the seed
fly deploy --ha=false                         # one machine only (SQLite)
```
**Do the first deploy from a checkout that has `app/family.json`** (and `app/seed.json` or `app/initial.db`):
`fly deploy` uploads the local folder, private files included. `REQUIRE_FAMILY=1` makes the app refuse to start
otherwise. After that the family config lives in the database on the volume, so deploys built from git (Fly's
GitHub integration, which only sees committed files) are safe.
Then open `https://xmas-meal-planner-2026.fly.dev/`.

Custom domain (`christmas2026.<domain>`, DNS at Cloudflare): `fly certs add christmas2026.<domain>`, then add
the DNS records it prints in Cloudflare as **DNS only** (grey cloud). The specific record overrides the
`*` wildcard that points at the tailnet. `fly certs show christmas2026.<domain>` shows when the certificate is ready.

Updating: `fly deploy --ha=false`. Data stays on the volume (`initial.db` is only used when the volume has no DB yet).
Backups: Fly keeps daily volume snapshots (`fly volumes snapshots list`); `deploy/backup-from-fly.sh` pulls a
consistent copy to `./backups/`. Monitoring: an Uptime Kuma HTTP monitor on `/api/health` (no passphrase needed).
After the holidays: `fly scale count 0` (keeps the volume) or `fly apps destroy` (deletes everything; back up first).

**Cloudflare proxy (orange cloud) in front.** Absorbs floods before they reach Fly (Fly bills egress) and
allows Cloudflare Access later. In this order:
1. Cloudflare DNS (DNS only): the `_acme-challenge.christmas2026` CNAME and `_fly-ownership.christmas2026` TXT that
   `fly certs setup christmas2026.<domain>` prints, so Fly can renew the certificate behind the proxy.
2. SSL/TLS mode **Full (strict)** (anything weaker loops or sends traffic to Fly unencrypted).
3. Switch the A/AAAA records to Proxied; check `curl -sI https://christmas2026.<domain>/api/health` shows `cf-ray`.
4. Set `CLOUDFLARE_ONLY = "1"` in `fly.toml` and `fly deploy --ha=false`. The app then serves only requests from
   Cloudflare's published ranges (the `fly.dev` address gets 403, except `/api/health`), and takes the visitor's
   address from `CF-Connecting-IP` only on those requests, so it can't be faked for the login limiter.
   Ranges are built in (`CLOUDFLARE_IPS` env overrides; source https://www.cloudflare.com/ips/).
Responses send `Cache-Control: private, no-cache`, so Cloudflare never caches pages or data. Leave Rocket Loader off
(it injects scripts the content policy blocks). Later, Cloudflare Access (Zero Trust → Access → application for the
hostname, "emails" allow list, one-time PIN) can sit in front with no app changes.

## Hosting at home instead (not chosen): how to do it safely

The image also runs under Docker Compose (`deploy/docker-compose.snippet.yml`, data in `/srv/appdata/xmas2026`,
which the homeserver's nightly restic job already backs up). A break-in at home would reach the LAN, the NAS
and the other containers, so if this is ever exposed from home:
1. **No open ports**: Cloudflare Tunnel (`cloudflared`), outbound only.
2. **Cloudflare Access** in front, so unauthenticated traffic never reaches the house (biggest single win).
3. **Isolate the container**: its own `internal` Docker network shared only with `cloudflared` (not
   `media-stack`), `read_only: true`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, memory and pids
   limits, only its own data folder mounted.
4. Strongest: a separate small box on its own VLAN with firewall rules that block it from the main LAN.
