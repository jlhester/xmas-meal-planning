"""Family holiday meal planner: a stdlib-only HTTP server with a JSON API and a static frontend.

Environment:
  PORT           listen port (default 8025)
  HOST           listen address (default 0.0.0.0)
  DB_PATH        SQLite file (default ./data/xmas.db); seeded from seed.json when empty
  BASE_PATH      path prefix when served under a sub-path, for example /christmas2026 (default: none)
  SITE_PASSWORD  optional shared passphrase; when set, every page asks for it once per browser
  ADMIN_PASSWORD passphrase that unlocks deleting dishes (only the family config's admin); unset = nobody can delete
  FAMILY_FILE    family config (people, admin, houses, allergens, title); default app/family.json, saved into the DB
  SEED_FILE      starting menu for an empty DB; default app/seed.json
  REQUIRE_FAMILY 1 = refuse to start on example data (set in production)
  CLOUDFLARE_ONLY 1 = only serve requests from Cloudflare's edge; visitor IP from CF-Connecting-IP
  COOKIE_SECURE  1 = mark cookies Secure (HTTPS only); set this on any public deployment
  CLIENT_IP_HEADER  header holding the real client IP behind a proxy, for login rate limiting
                 (Fly-Client-IP on Fly.io, CF-Connecting-IP behind Cloudflare); unset = socket address
"""

import hashlib
import hmac
import html
import json
import mimetypes
import os
import re
import ipaddress
import secrets
import shutil
import signal
import sys
import threading
import time
from collections import defaultdict, deque
import urllib.parse
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import config
import plan
from db import Conflict, NotFound, Store, ValidationError

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
COOKIE = "xmas2026_auth"
COOKIE_DAYS = 60

# Sent with every response. style-src needs 'unsafe-inline' for the per-cook colour style attributes.
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


class LoginLimiter:
    """Failed passphrase attempts: at most `per_ip` per client and `total` overall within `window` seconds.
    While a limit is hit, even a correct passphrase is refused, so guessing can't continue."""

    def __init__(self, per_ip=10, total=100, window=15 * 60):
        self.per_ip, self.total, self.window = per_ip, total, window
        self.fails = defaultdict(deque)
        self.all = deque()
        self.lock = threading.Lock()

    def _trim(self, q, now):
        while q and q[0] <= now - self.window:
            q.popleft()

    def blocked_for(self, ip):
        """Seconds until this client may try again (0 = allowed)."""
        now = time.monotonic()
        with self.lock:
            q = self.fails[ip]
            self._trim(q, now)
            self._trim(self.all, now)
            waits = []
            if len(q) >= self.per_ip:
                waits.append(q[0] + self.window - now)
            if len(self.all) >= self.total:
                waits.append(self.all[0] + self.window - now)
            return max(waits, default=0)

    def failed(self, ip):
        now = time.monotonic()
        with self.lock:
            self.fails[ip].append(now)
            self.all.append(now)
ADMIN_COOKIE = "xmas2026_admin"
# A random id per browser, set at sign-in, so the activity log can tell devices apart.
DEVICE_COOKIE = "xmas2026_device"
DEVICE_RE = re.compile(r"[0-9a-f]{16}")


def device_label(ua):
    """A short, human description of a browser from its User-Agent, e.g. "iPhone · Safari"."""
    ua = ua or ""
    os_name = next((name for key, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                                           ("CrOS", "Chromebook"), ("Windows", "Windows"), ("Macintosh", "Mac"),
                                           ("Linux", "Linux")) if key in ua), "")
    browser = next((name for key, name in (("Edg/", "Edge"), ("SamsungBrowser", "Samsung Internet"), ("Firefox/", "Firefox"),
                                           ("FxiOS", "Firefox"), ("CriOS", "Chrome"), ("Chrome/", "Chrome"),
                                           ("Safari/", "Safari"), ("curl/", "curl")) if key in ua), "")
    return " · ".join(x for x in (os_name, browser) if x) or (ua[:40] or "unknown")
MAX_BODY = 64 * 1024

LOGIN_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · sign in</title><link rel="stylesheet" href="{base}/static/style.css"></head>
<body class="login"><form method="post" action="{base}/login" class="login-card">
<h1>{title}</h1><p>Enter the family passphrase.</p>{error}
<input type="password" name="password" autofocus required aria-label="Passphrase">
<button class="btn primary" type="submit">Come in</button>
<p class="notes">Sign-ins and changes are logged, so we can see who did what.</p></form></body></html>"""


def normalise_base(base):
    base = (base or "").strip().rstrip("/")
    if base and not base.startswith("/"):
        base = "/" + base
    return base


# Cloudflare's published edge ranges (https://www.cloudflare.com/ips/, fetched 2026-12-13). They change rarely;
# CLOUDFLARE_IPS (comma-separated CIDRs) overrides the list without a code change.
CLOUDFLARE_IPS = """
173.245.48.0/20 103.21.244.0/22 103.22.200.0/22 103.31.4.0/22 141.101.64.0/18 108.162.192.0/18 190.93.240.0/20
188.114.96.0/20 197.234.240.0/22 198.41.128.0/17 162.158.0.0/15 104.16.0.0/13 104.24.0.0/14 172.64.0.0/13
131.0.72.0/22 2400:cb00::/32 2606:4700::/32 2803:f800::/32 2405:b500::/32 2405:8100::/32 2a06:98c0::/29
2c0f:f248::/32
""".split()
# Reachable without coming through Cloudflare (Fly's own health checks, monitors).
CLOUDFLARE_EXEMPT = {"/api/health", "/robots.txt"}


def parse_networks(cidrs):
    return [ipaddress.ip_network(c.strip()) for c in cidrs if c.strip()]


def in_networks(ip, networks):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return any(addr in n for n in networks)


class App:
    def __init__(self, store, base_path="", password="", admin_password=""):
        self.store = store
        self.limiter = LoginLimiter()
        self.cookie_secure = os.environ.get("COOKIE_SECURE") == "1"
        self.ip_header = os.environ.get("CLIENT_IP_HEADER", "")
        # CLOUDFLARE_ONLY=1: serve only requests arriving from Cloudflare's edge (the domain is proxied), and take
        # the visitor's address from CF-Connecting-IP, which is trusted only on those requests.
        self.cloudflare_only = os.environ.get("CLOUDFLARE_ONLY") == "1"
        self.lockout_logged = {}  # ip -> time a lockout was last written to the activity log
        override = os.environ.get("CLOUDFLARE_IPS", "")
        self.cloudflare_nets = parse_networks(override.split(",") if override else CLOUDFLARE_IPS)
        self.base = normalise_base(base_path)
        self.password = password or ""
        self.token = hmac.new(self.password.encode(), b"christmas-2026", hashlib.sha256).hexdigest() if self.password else ""
        # Deleting dishes needs ADMIN_PASSWORD; with none configured, nobody can delete.
        self.admin_password = admin_password or ""
        self.admin_token = hmac.new(self.admin_password.encode(), b"christmas-2026-admin", hashlib.sha256).hexdigest() if self.admin_password else ""

    def plan_payload(self):
        days = self.store.days()
        items = plan.annotate(self.store.items())
        meal_info = self.store.meal_info()
        return {
            "config": config.as_dict(),
            "days": days,
            "items": items,
            "mealInfo": meal_info,
            "warnings": plan.check(days, items, meal_info),
            "history": self.store.history(30),
            # Household info comes from the active family config (not the DB's raw "family" copy).
            "settings": {**{k: v for k, v in self.store.settings().items() if k != "family"},
                         **({"household": config.HOUSEHOLD} if config.HOUSEHOLD else {})},
        }


class Handler(BaseHTTPRequestHandler):
    server_version = "xmas2026"
    sys_version = ""
    timeout = 30  # seconds a client may stall mid-request before the connection is dropped
    app: App  # set by make_server

    # ---------- plumbing ----------

    def log_message(self, fmt, *args):
        if os.environ.get("QUIET") != "1":
            sys.stderr.write("%s - %s\n" % (self._client_ip(), fmt % args))

    def handle_one_request(self):
        # A kept-alive connection (e.g. from Fly's proxy) can carry requests from different visitors.
        self._minted_device = self._new_device = None
        super().handle_one_request()

    def log_request(self, code="-", size="-"):
        if not urllib.parse.urlsplit(self.path).path.endswith("/api/health"):  # skip health checks and monitors
            super().log_request(code, size)

    def _send(self, status, body=b"", ctype="application/json", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith(("text/", "application/json", "application/javascript")) else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, no-cache")  # never cached by Cloudflare or other proxies
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if getattr(self, "_new_device", None):
            self.send_header("Set-Cookie", self._cookie(DEVICE_COOKIE, self._new_device, "Lax"))
            self._new_device = None
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status, errors):
        if isinstance(errors, str):
            errors = [errors]
        self._send(status, {"errors": errors})

    def _redirect(self, location, headers=None):
        self._send(HTTPStatus.SEE_OTHER, b"", "text/plain", {"Location": location, **(headers or {})})

    def _path(self):
        """The request path with BASE_PATH removed. None means 'redirect to add a trailing slash'."""
        path = urllib.parse.urlsplit(self.path).path
        base = self.app.base
        if base:
            if path == base:
                return None
            if path.startswith(base + "/"):
                path = path[len(base):]
        return path or "/"

    def _peer_ip(self):
        """The address that connected to us: the host's real-client header (Fly-Client-IP on Fly), else the socket."""
        return (self.app.ip_header and self.headers.get(self.app.ip_header, "").strip()) or self.client_address[0]

    def _from_cloudflare(self):
        return in_networks(self._peer_ip(), self.app.cloudflare_nets)

    def _client_ip(self):
        """The visitor's address, for login rate limiting. CF-Connecting-IP only counts on requests from Cloudflare."""
        if self.app.cloudflare_only and self._from_cloudflare():
            return self.headers.get("CF-Connecting-IP", "").strip() or self._peer_ip()
        return self._peer_ip()

    def _blocked_direct(self, path):
        """In CLOUDFLARE_ONLY mode, refuse requests that bypass Cloudflare (e.g. the fly.dev address)."""
        if not self.app.cloudflare_only or path in CLOUDFLARE_EXEMPT or self._from_cloudflare():
            return False
        self._send(403, "Please use the site's main address.\n", "text/plain")
        return True

    def _device(self):
        """This browser's device id, minting one (sent with the response) if it has none."""
        got = SimpleCookie(self.headers.get("Cookie", "")).get(DEVICE_COOKIE)
        if got and DEVICE_RE.fullmatch(got.value):
            return got.value
        if not getattr(self, "_minted_device", None):
            self._minted_device = self._new_device = secrets.token_hex(8)
        return self._minted_device

    def _audit(self, kind, person=None, detail="", device=None):
        """Write to the activity log, and a line to the server log (Fly keeps those only briefly)."""
        device = device or self._device()
        ip = self._client_ip()
        self.app.store.audit(kind, device, ip, person, detail)
        if os.environ.get("QUIET") != "1":
            sys.stderr.write(f"activity {kind} person={person or '-'} ip={ip} device={device} ({device_label(self.headers.get('User-Agent'))}){' ' + detail if detail else ''}\n")

    def _seen(self, person=None):
        """Note this device's visit; log a 'visit' the first time in a while. Returns the device's previous name."""
        device = self._device()
        previous, new_visit = self.app.store.touch_device(device, self.headers.get("User-Agent", ""), self._client_ip(), person)
        if new_visit:
            self._audit("visit", person or previous, device=device)
        return previous

    def _cookie(self, name, value, samesite):
        secure = "; Secure" if self.app.cookie_secure else ""
        return f"{name}={value}; Path={self.app.base or '/'}; Max-Age={60 * 60 * 24 * COOKIE_DAYS}; HttpOnly; SameSite={samesite}{secure}"

    def _too_many(self):
        """Minutes to wait if this client is rate limited, else 0."""
        wait = self.app.limiter.blocked_for(self._client_ip())
        return int(wait // 60) + 1 if wait else 0

    def _is_admin(self):
        if not self.app.admin_password:
            return False
        got = SimpleCookie(self.headers.get("Cookie", "")).get(ADMIN_COOKIE)
        return bool(got) and hmac.compare_digest(got.value, self.app.admin_token)

    def _admin_login(self):
        try:
            data = self._json()
        except ValidationError as e:
            return self._error(400, e.errors)
        if not self.app.admin_password:
            return self._error(403, "Deleting is turned off: no ADMIN_PASSWORD is set on the server")
        wait = self._too_many()
        if wait:
            self._audit_lockout()
            return self._error(429, f"Too many wrong passphrases. Try again in {wait} minute{'s' if wait > 1 else ''}")
        given = data.get("password") if isinstance(data.get("password"), str) else ""
        person = urllib.parse.unquote(self.headers.get("X-Person") or "") or None
        if not hmac.compare_digest(given.encode(), self.app.admin_password.encode()):
            self.app.limiter.failed(self._client_ip())
            self._audit("admin-failed", person)
            return self._error(403, "That admin passphrase didn't match")
        self._audit("admin-unlock", person)
        self._send(200, {"ok": True}, headers={"Set-Cookie": self._cookie(ADMIN_COOKIE, self.app.admin_token, "Strict")})

    def _audit_lockout(self):
        """Log a lockout once per address per limiter window, so a bot hammering away can't flood the log."""
        ip, at = self._client_ip(), time.monotonic()
        if at - self.app.lockout_logged.get(ip, -1e9) > self.app.limiter.window:
            self.app.lockout_logged[ip] = at
            self._audit("signin-locked")

    def _authed(self):
        if not self.app.password:
            return True
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        got = cookie.get(COOKIE)
        return bool(got) and hmac.compare_digest(got.value, self.app.token)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ValidationError(["Request too large"])
        return self.rfile.read(length) if length else b""

    def _json(self):
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            raise ValidationError(["Expected a JSON body"])
        try:
            data = json.loads(self._body() or b"{}")
        except json.JSONDecodeError:
            raise ValidationError(["Malformed JSON"])
        if not isinstance(data, dict):
            raise ValidationError(["Expected a JSON object"])
        return data

    def _person(self):
        return self.app.store.validate_person(urllib.parse.unquote(self.headers.get("X-Person") or ""))

    # ---------- routing ----------

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = self._path()
        if self._blocked_direct(path):
            return
        if path is None:
            return self._redirect(self.app.base + "/")
        if path == "/api/health":
            return self._send(200, {"ok": True})
        if path == "/robots.txt":
            return self._send(200, "User-agent: *\nDisallow: /\n", "text/plain")
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if path == "/login":
            return self._login_page()
        if not self._authed():
            if path.startswith("/api/"):
                return self._error(401, "Sign in first")
            return self._redirect(self.app.base + "/login")
        if path == "/":
            self._seen()
            return self._static("index.html")
        if path == "/api/activity":
            if not self._is_admin():
                return self._error(403, f"Only {config.ADMIN_PERSON} can see the activity log")
            data = self.app.store.activity()
            for d in data["devices"]:
                d["label"] = device_label(d.pop("user_agent"))
            return self._send(200, data)
        if path == "/api/plan":
            payload = self.app.plan_payload()
            payload["isAdmin"] = self._is_admin()
            payload["adminEnabled"] = bool(self.app.admin_password)
            return self._send(200, payload)
        self._error(404, "Not found")

    def do_POST(self):
        path = self._path()
        if self._blocked_direct(path):
            return
        if path == "/login":
            return self._login()
        self._write("POST", path)

    def do_PUT(self):
        if not self._blocked_direct(self._path()):
            self._write("PUT", self._path())

    def do_DELETE(self):
        if not self._blocked_direct(self._path()):
            self._write("DELETE", self._path())

    def _write(self, method, path):
        if path is None or not path.startswith("/api/"):
            return self._error(404, "Not found")
        if not self._authed():
            return self._error(401, "Sign in first")
        store = self.app.store
        if method == "POST" and path == "/api/admin/login":
            return self._admin_login()
        if method == "POST" and path == "/api/whoami":
            return self._whoami()
        store.set_context(self._device(), self._client_ip())
        try:
            person = self._person()
            self._seen(person)
            ms = re.fullmatch(r"/api/steps/(\d+)/done", path)
            if method == "POST" and ms:
                return self._send(200, store.set_step_done(int(ms.group(1)), bool(self._json().get("done")), person))
            md = re.fullmatch(r"/api/steps/(\d+)", path)
            if method == "DELETE" and md:
                return self._send(200, store.delete_step(int(md.group(1)), person))
            mm = re.fullmatch(r"/api/meals/(\d{4}-\d{2}-\d{2})/(\w+)", path)
            if method == "PUT" and mm:
                store.set_restaurant(mm.group(1), mm.group(2), self._json(), person)
                return self._send(200, {"ok": True})
            m = re.fullmatch(r"/api/items/(\d+)(?:/(claim|unclaim|suggest-removal|keep))?", path)
            if method == "POST" and path == "/api/items":
                return self._send(201, store.add_item(self._json(), person))
            if method == "POST" and path == "/api/days":
                data = self._json()
                store.add_day(data.get("date"), data.get("label"), person)
                return self._send(201, {"ok": True})
            if m:
                item_id, action = int(m.group(1)), m.group(2)
                if method == "PUT" and not action:
                    return self._send(200, store.update_item(item_id, self._json(), person))
                if method == "DELETE" and not action:
                    if not self._is_admin():
                        self._audit("delete-refused", person, f"tried to delete dish #{item_id}")
                        return self._error(403, f"Only {config.ADMIN_PERSON} can delete dishes. Use \"Suggest removal\" instead")
                    store.delete_item(item_id, person)
                    return self._send(200, {"ok": True})
                if method == "POST" and action == "claim":
                    force = bool(self._json().get("force"))
                    return self._send(200, store.claim(item_id, person, force))
                if method == "POST" and action == "suggest-removal":
                    return self._send(200, store.suggest_removal(item_id, person, self._json().get("reason")))
                if method == "POST" and action == "keep":
                    return self._send(200, store.keep(item_id, person))
                if method == "POST" and action == "unclaim":
                    return self._send(200, store.unclaim(item_id, person))
            return self._error(404, "Not found")
        except ValidationError as e:
            return self._error(400, e.errors)
        except Conflict as e:
            return self._error(409, str(e))
        except NotFound as e:
            return self._error(404, str(e))
        finally:
            store.set_context()

    def _whoami(self):
        """The page reports which name this device picked (or view-only); log it when it changes."""
        try:
            person = self._json().get("person")
        except ValidationError as e:
            return self._error(400, e.errors)
        if person != "view-only" and person not in config.PEOPLE:
            return self._error(400, "Unknown name")
        previous = self._seen(person)
        if previous != person:
            self._audit("picked-name", person, f"was {previous}" if previous else "")
        return self._send(200, {"ok": True})

    # ---------- pages ----------

    def _static(self, name):
        target = (STATIC / name).resolve()
        if STATIC not in target.parents or not target.is_file():
            return self._error(404, "Not found")
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self._send(200, target.read_bytes(), ctype)

    def _login_page(self, error="", status=None):
        err = f'<p class="error">{html.escape(error)}</p>' if error else ""
        self._send(status or (401 if error else 200), LOGIN_PAGE.format(base=html.escape(self.app.base), error=err, title=html.escape(config.TITLE)), "text/html")

    def _login(self):
        if not self.app.password:
            return self._redirect(self.app.base + "/")
        wait = self._too_many()
        if wait:
            self._audit_lockout()
            return self._login_page(f"Too many wrong tries. Please wait {wait} minute{'s' if wait > 1 else ''} and try again.", 429)
        form = urllib.parse.parse_qs(self._body().decode(errors="replace"))
        given = (form.get("password") or [""])[0]
        if not hmac.compare_digest(given.encode(), self.app.password.encode()):
            self.app.limiter.failed(self._client_ip())
            self._audit("signin-failed")
            return self._login_page("That passphrase didn't match.")
        self._audit("signin")
        self._seen()
        self._redirect(self.app.base + "/", {"Set-Cookie": self._cookie(COOKIE, self.app.token, "Lax")})


def make_server(store, host="0.0.0.0", port=8025, base_path="", password="", admin_password=""):
    handler = type("BoundHandler", (Handler,), {"app": App(store, base_path, password, admin_password)})
    return ThreadingHTTPServer((host, port), handler)


class StartupError(RuntimeError):
    pass


def _pick(env_name, private_name, example_name):
    """The file named by an env var, else the private (uncommitted) file, else the committed example."""
    if os.environ.get(env_name):
        return Path(os.environ[env_name]), False
    private = HERE / private_name
    return (private, False) if private.is_file() else (HERE / example_name, True)


def load_family(store, require=False):
    """Activate the family config. A family.json (or FAMILY_FILE) wins and is saved into the DB, so later
    starts without the file (for example a deploy built from git) keep using it. With neither a file nor a
    saved copy, use the example, unless `require` is set (production), in which case refuse to start."""
    path, is_example = _pick("FAMILY_FILE", "family.json", "family.example.json")
    saved = store.settings().get("family")
    if path.is_file() and not (is_example and saved):
        if is_example and require:
            raise StartupError("No family config: add app/family.json (or set FAMILY_FILE) for the first start")
        family = config.validate_family(json.loads(path.read_text()))
        if not is_example:
            store.save_setting("family", family)
        source = path.name
    elif saved:
        family, source = saved, "the database"
    else:
        raise StartupError("No family config found")
    config.apply_family(family)
    print(f"Family config from {source}{' (EXAMPLE DATA)' if is_example and source == path.name else ''}", file=sys.stderr)


def open_store(db_path, initial_db=None, require_family=False):
    """Open the database. On first start (no DB file yet) copy initial.db if one was shipped with the app
    (a snapshot of earlier data, made with deploy/snapshot-db.sh); otherwise seed from seed.json
    (or SEED_FILE, else the committed seed.example.json)."""
    if initial_db is None:
        initial_db = os.environ.get("INITIAL_DB") or HERE / "initial.db"
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    if not Path(db_path).exists() and Path(initial_db).is_file():
        shutil.copyfile(initial_db, db_path)
        print(f"Started {db_path} from {Path(initial_db).name}", file=sys.stderr)
    store = Store(db_path)
    load_family(store, require_family)
    if store.is_empty():
        seed_path, is_example = _pick("SEED_FILE", "seed.json", "seed.example.json")
        if is_example and require_family:
            raise StartupError("No seed: add app/seed.json or app/initial.db (or set SEED_FILE) for the first start")
        store.load_seed(json.loads(seed_path.read_text()))
        print(f"Seeded {db_path} from {seed_path.name}", file=sys.stderr)
    return store


def main():
    db_path = os.environ.get("DB_PATH", str(HERE.parent / "data" / "xmas.db"))
    port = int(os.environ.get("PORT", "8025"))
    host = os.environ.get("HOST", "0.0.0.0")
    base = os.environ.get("BASE_PATH", "")
    try:
        store = open_store(db_path, require_family=os.environ.get("REQUIRE_FAMILY") == "1")
    except (StartupError, config.FamilyConfigError) as e:
        sys.exit(f"Not starting: {e}")
    admin = os.environ.get("ADMIN_PASSWORD", "")
    srv = make_server(store, host, port, base, os.environ.get("SITE_PASSWORD", ""), admin)
    if not admin:
        print("Note: ADMIN_PASSWORD is not set, so nobody can delete dishes", file=sys.stderr)
    print(f"Serving on http://{host}:{port}{normalise_base(base)}/  (db: {db_path})", file=sys.stderr)
    # Exit promptly on `docker stop` (PID 1 ignores SIGTERM unless it is handled).
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
