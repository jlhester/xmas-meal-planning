"""SQLite storage: schema, validation, and the read/write operations the API needs."""

import datetime as dt
import json
import re
import sqlite3
import threading
from contextlib import closing, contextmanager

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS days (
    date  TEXT PRIMARY KEY,
    label TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS items (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    serve_date  TEXT NOT NULL REFERENCES days(date),
    meal        TEXT NOT NULL,
    category    TEXT NOT NULL,
    rc          TEXT,
    recipe_url  TEXT NOT NULL DEFAULT '',
    notes       TEXT NOT NULL DEFAULT '',
    tags        TEXT NOT NULL DEFAULT '[]',
    allergens   TEXT NOT NULL DEFAULT '[]',
    created_by  TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL,
    removal_by     TEXT,
    removal_reason TEXT NOT NULL DEFAULT '',
    removal_at     TEXT
);
CREATE TABLE IF NOT EXISTS steps (
    id           INTEGER PRIMARY KEY,
    item_id      INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    position     INTEGER NOT NULL,
    date         TEXT NOT NULL,
    time_of_day  TEXT NOT NULL DEFAULT 'anytime',
    location     TEXT NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    oven_minutes INTEGER,
    oven_temp_f  INTEGER,
    done_by      TEXT,
    done_at      TEXT
);
CREATE TABLE IF NOT EXISTS history (
    id      INTEGER PRIMARY KEY,
    at      TEXT NOT NULL,
    person  TEXT NOT NULL,
    action  TEXT NOT NULL,
    item_id INTEGER,
    summary TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meal_info (
    date       TEXT NOT NULL,
    meal       TEXT NOT NULL,
    restaurant INTEGER NOT NULL DEFAULT 0,
    place      TEXT NOT NULL DEFAULT '',
    time       TEXT NOT NULL DEFAULT '',
    notes      TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (date, meal)
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
-- Activity log for the admin: sign-ins, name picks, visits, refused actions. Changes themselves are in history
-- (with device and ip). A device is one browser, identified by a random cookie set at sign-in.
CREATE TABLE IF NOT EXISTS audit (
    id     INTEGER PRIMARY KEY,
    at     TEXT NOT NULL,
    kind   TEXT NOT NULL,
    device TEXT,
    ip     TEXT,
    person TEXT,
    detail TEXT NOT NULL DEFAULT '',
    history_id INTEGER
);
CREATE TABLE IF NOT EXISTS devices (
    id         TEXT PRIMARY KEY,
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL,
    last_visit TEXT,
    user_agent TEXT NOT NULL DEFAULT '',
    ip         TEXT,
    person     TEXT
);
"""

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ValidationError(Exception):
    def __init__(self, errors):
        super().__init__("; ".join(errors))
        self.errors = errors


class Conflict(Exception):
    pass


class NotFound(Exception):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


class Store:
    """All database access. One connection per call; a lock serialises writes."""

    def __init__(self, path):
        self.path = path
        self._write_lock = threading.Lock()
        with self._conn() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
            # Migrate databases created before "suggest removal" existed.
            cols = {r["name"] for r in c.execute("PRAGMA table_info(items)")}
            for col, ddl in (("removal_by", "TEXT"), ("removal_reason", "TEXT NOT NULL DEFAULT ''"), ("removal_at", "TEXT")):
                if col not in cols:
                    c.execute(f"ALTER TABLE items ADD COLUMN {col} {ddl}")
            step_cols = {r["name"] for r in c.execute("PRAGMA table_info(steps)")}
            for col in ("done_by", "done_at"):
                if col not in step_cols:
                    c.execute(f"ALTER TABLE steps ADD COLUMN {col} TEXT")
            hist_cols = {r["name"] for r in c.execute("PRAGMA table_info(history)")}
            for col in ("device", "ip"):
                if col not in hist_cols:
                    c.execute(f"ALTER TABLE history ADD COLUMN {col} TEXT")
            audit_cols = {r["name"] for r in c.execute("PRAGMA table_info(audit)")}
            if "history_id" not in audit_cols:
                c.execute("ALTER TABLE audit ADD COLUMN history_id INTEGER")
        # Who is making the current request (set per request thread by the server), stamped on history rows.
        self.ctx = threading.local()

    @contextmanager
    def _conn(self):
        """A connection that commits on success, rolls back on error, and is always closed."""
        with closing(sqlite3.connect(self.path, timeout=10)) as c:
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA synchronous=NORMAL")
            with c:
                yield c

    # ---------- reads ----------

    def is_empty(self):
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM days").fetchone()[0] == 0

    def days(self):
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT date, label FROM days ORDER BY date")]

    def settings(self):
        with self._conn() as c:
            return {r["key"]: json.loads(r["value"]) for r in c.execute("SELECT key, value FROM settings")}

    def save_setting(self, key, value):
        with self._write_lock, self._conn() as c:
            c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))

    def items(self):
        with self._conn() as c:
            items = [self._item_row(r) for r in c.execute("SELECT * FROM items ORDER BY serve_date, meal, id")]
            by_id = {i["id"]: i for i in items}
            for s in c.execute("SELECT * FROM steps ORDER BY item_id, position"):
                by_id[s["item_id"]]["steps"].append(self._step_row(s))
        return items

    def item(self, item_id):
        for i in self.items():
            if i["id"] == item_id:
                return i
        raise NotFound(f"no item {item_id}")

    def meal_info(self):
        """Per-meal settings; currently only 'eating out at a restaurant'. Missing rows mean cooking at home."""
        with self._conn() as c:
            rows = c.execute("SELECT date, meal, restaurant, place, time, notes FROM meal_info WHERE restaurant = 1 ORDER BY date, meal")
            return [dict(r, restaurant=True) for r in rows]

    def history(self, limit=50):
        """Recent changes for everyone to see (without device or address)."""
        with self._conn() as c:
            rows = c.execute("SELECT id, at, person, action, item_id, summary FROM history ORDER BY id DESC LIMIT ?", (limit,))
            return [dict(r) for r in rows]

    # ---------- activity log (admin only) ----------

    def set_context(self, device=None, ip=None):
        self.ctx.device, self.ctx.ip = device, ip

    def audit(self, kind, device=None, ip=None, person=None, detail=""):
        with self._write_lock, self._conn() as c:
            c.execute("INSERT INTO audit (at, kind, device, ip, person, detail) VALUES (?, ?, ?, ?, ?, ?)",
                      (now(), kind, device, ip, person, detail or ""))

    def touch_device(self, device, user_agent="", ip=None, person=None, visit_gap_hours=6):
        """Record that a device was seen. Returns (previous person, is_new_visit): a visit is the first sighting
        after `visit_gap_hours` without one. `person` None leaves the stored name unchanged."""
        at = now()
        with self._write_lock, self._conn() as c:
            row = c.execute("SELECT person, last_visit FROM devices WHERE id = ?", (device,)).fetchone()
            if row is None:
                c.execute("INSERT INTO devices (id, first_seen, last_seen, last_visit, user_agent, ip, person) VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (device, at, at, at, (user_agent or "")[:300], ip, person))
                return None, True
            last_visit = row["last_visit"]
            new_visit = not last_visit or (dt.datetime.fromisoformat(at) - dt.datetime.fromisoformat(last_visit)).total_seconds() > visit_gap_hours * 3600
            c.execute("UPDATE devices SET last_seen = ?, ip = ?, user_agent = CASE WHEN ? != '' THEN ? ELSE user_agent END, "
                      "person = COALESCE(?, person), last_visit = CASE WHEN ? THEN ? ELSE last_visit END WHERE id = ?",
                      (at, ip, user_agent or "", (user_agent or "")[:300], person, new_visit, at, device))
            return row["person"], new_visit

    def activity(self, limit=500):
        """Sign-ins, visits, name picks and changes, newest first, plus every device seen."""
        with self._conn() as c:
            # Changes are written to audit too (in the same transaction), so audit order is the true order.
            # Changes from before the activity log existed come from history alone, after everything newer.
            events = [dict(r) for r in c.execute(
                "SELECT at, kind, device, ip, person, detail FROM audit ORDER BY id DESC LIMIT ?", (limit,))]
            if len(events) < limit:
                events += [dict(r) for r in c.execute(
                    "SELECT at, 'change' AS kind, device, ip, person, summary AS detail FROM history "
                    "WHERE id NOT IN (SELECT history_id FROM audit WHERE history_id IS NOT NULL) "
                    "ORDER BY id DESC LIMIT ?", (limit - len(events),))]
            devices = [dict(r) for r in c.execute("SELECT * FROM devices ORDER BY last_seen DESC")]
        return {"events": events, "devices": devices}

    @staticmethod
    def _item_row(r):
        d = dict(r)
        d["tags"] = json.loads(d["tags"])
        d["allergens"] = json.loads(d["allergens"])
        d["steps"] = []
        return d

    @staticmethod
    def _step_row(r):
        d = dict(r)
        del d["item_id"]
        return d

    # ---------- validation ----------

    def validate_item(self, data, strict=True):
        """Return a cleaned copy of an item payload or raise ValidationError listing every problem."""
        errors = []
        day_dates = {d["date"] for d in self.days()}

        def text(key, maxlen=500):
            v = data.get(key) or ""
            if not isinstance(v, str):
                errors.append(f"{key} must be text")
                return ""
            v = v.strip()
            if len(v) > maxlen:
                errors.append(f"{key} is too long (max {maxlen} characters)")
            return v

        out = {
            "name": text("name", 120),
            "serve_date": text("serve_date", 10),
            "meal": text("meal", 20),
            "category": text("category", 20),
            "recipe_url": text("recipe_url", 1000),
            "notes": text("notes", 2000),
        }
        rc = data.get("rc") or None
        if not out["name"]:
            errors.append("Name is required")
        if out["serve_date"] not in day_dates:
            errors.append("Serve date must be one of the planned days")
        if out["meal"] not in config.MEAL_IDS:
            errors.append("Meal must be brunch or dinner")
        if out["category"] not in config.CATEGORY_IDS:
            errors.append("Category must be one of " + ", ".join(config.CATEGORY_IDS))
        if rc is not None and rc not in config.PEOPLE:
            errors.append("Responsible cook must be one of the family members")
        out["rc"] = rc
        if out["recipe_url"] and not re.match(r"^https?://\S+$", out["recipe_url"]):
            errors.append("Recipe link must start with http:// or https://")

        def id_list(key, allowed):
            v = data.get(key) or []
            if not isinstance(v, list) or any(x not in allowed for x in v):
                errors.append(f"{key} must be a list drawn from: " + ", ".join(allowed))
                return []
            return sorted(set(v), key=allowed.index)

        out["tags"] = id_list("tags", config.TAGS)
        out["allergens"] = id_list("allergens", config.ALLERGEN_IDS)

        steps = data.get("steps")
        if not isinstance(steps, list) or not steps:
            errors.append("At least one prep step (date and location) is required")
            steps = []
        out["steps"] = []
        for n, s in enumerate(steps, 1):
            if not isinstance(s, dict):
                errors.append(f"Prep step {n} is malformed")
                continue
            sid = s.get("id")
            step = {
                # id of an existing step, so editing a dish keeps that step's "done" tick
                "id": sid if isinstance(sid, int) and not isinstance(sid, bool) else None,
                "date": str(s.get("date") or "").strip(),
                "time_of_day": str(s.get("time_of_day") or "anytime").strip(),
                "location": str(s.get("location") or "").strip(),
                "description": str(s.get("description") or "").strip()[:300],
            }
            if not DATE_RE.match(step["date"]):
                errors.append(f"Prep step {n}: date is required")
            elif DATE_RE.match(out["serve_date"]) and step["date"] > out["serve_date"]:
                errors.append(f"Prep step {n}: prep date is after the serve date")
            if step["time_of_day"] not in config.TIMES_OF_DAY:
                errors.append(f"Prep step {n}: time of day must be one of " + ", ".join(config.TIMES_OF_DAY))
            if step["location"] not in config.LOCATIONS:
                errors.append(f"Prep step {n}: location must be " + " or ".join(config.LOCATIONS))
            for key, lo, hi, label in (("oven_minutes", 1, 1440, "oven minutes"), ("oven_temp_f", 100, 600, "oven temperature")):
                v = s.get(key)
                if v in (None, ""):
                    step[key] = None
                    continue
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    errors.append(f"Prep step {n}: {label} must be a whole number")
                    v = None
                if v is not None and not lo <= v <= hi:
                    errors.append(f"Prep step {n}: {label} must be between {lo} and {hi}")
                step[key] = v
            if strict and (step["oven_minutes"] is None) != (step["oven_temp_f"] is None):
                errors.append(f"Prep step {n}: give both oven time and oven temperature, or neither")
            out["steps"].append(step)

        if errors:
            raise ValidationError(errors)
        return out

    @staticmethod
    def validate_person(person):
        if person not in config.PEOPLE:
            raise ValidationError(["Pick who you are (not view-only) before making changes"])
        return person

    # ---------- writes ----------

    def _log(self, c, person, action, item_id, summary):
        at, device, ip = now(), getattr(self.ctx, "device", None), getattr(self.ctx, "ip", None)
        cur = c.execute(
            "INSERT INTO history (at, person, action, item_id, summary, device, ip) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (at, person, action, item_id, summary, device, ip),
        )
        c.execute("INSERT INTO audit (at, kind, device, ip, person, detail, history_id) VALUES (?, 'change', ?, ?, ?, ?, ?)",
                  (at, device, ip, person, summary, cur.lastrowid))

    def _write_steps(self, c, item_id, steps, done=None):
        """Replace an item's steps. `done` maps old step id -> (done_by, done_at) to carry ticks over."""
        done = done or {}
        c.execute("DELETE FROM steps WHERE item_id = ?", (item_id,))
        for pos, s in enumerate(steps):
            done_by, done_at = done.get(s.get("id"), (None, None))
            c.execute(
                "INSERT INTO steps (item_id, position, date, time_of_day, location, description, oven_minutes, oven_temp_f, done_by, done_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (item_id, pos, s["date"], s["time_of_day"], s["location"], s["description"], s["oven_minutes"], s["oven_temp_f"],
                 done_by, done_at),
            )

    def add_item(self, data, person, strict=True, log=True):
        item = self.validate_item(data, strict=strict)
        with self._write_lock, self._conn() as c:
            cur = c.execute(
                "INSERT INTO items (name, serve_date, meal, category, rc, recipe_url, notes, tags, allergens, created_by, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (item["name"], item["serve_date"], item["meal"], item["category"], item["rc"], item["recipe_url"],
                 item["notes"], json.dumps(item["tags"]), json.dumps(item["allergens"]), person, now()),
            )
            item_id = cur.lastrowid
            self._write_steps(c, item_id, item["steps"])
            if log:
                self._log(c, person, "add", item_id, f"added {item['name']} ({item['serve_date']} {item['meal']})")
        return self.item(item_id)

    def update_item(self, item_id, data, person):
        old = self.item(item_id)
        item = self.validate_item(data)
        with self._write_lock, self._conn() as c:
            c.execute(
                "UPDATE items SET name=?, serve_date=?, meal=?, category=?, rc=?, recipe_url=?, notes=?, tags=?, allergens=?, updated_at=?"
                " WHERE id=?",
                (item["name"], item["serve_date"], item["meal"], item["category"], item["rc"], item["recipe_url"],
                 item["notes"], json.dumps(item["tags"]), json.dumps(item["allergens"]), now(), item_id),
            )
            done = {s["id"]: (s["done_by"], s["done_at"]) for s in old["steps"] if s["done_by"]}
            self._write_steps(c, item_id, item["steps"], done)
            self._log(c, person, "edit", item_id, f"edited {old['name']}")
        return self.item(item_id)

    def delete_item(self, item_id, person):
        old = self.item(item_id)
        with self._write_lock, self._conn() as c:
            c.execute("DELETE FROM items WHERE id = ?", (item_id,))
            self._log(c, person, "delete", item_id, f"deleted {old['name']} ({old['serve_date']} {old['meal']})")

    def set_step_done(self, step_id, done, person):
        with self._write_lock, self._conn() as c:
            row = c.execute(
                "SELECT s.item_id, s.description, s.done_by, i.name FROM steps s JOIN items i ON i.id = s.item_id WHERE s.id = ?",
                (step_id,),
            ).fetchone()
            if not row:
                raise NotFound(f"no prep step {step_id}")
            what = f"{row['name']}" + (f" ({row['description']})" if row["description"] else "")
            if done:
                c.execute("UPDATE steps SET done_by = ?, done_at = ? WHERE id = ?", (person, now(), step_id))
                self._log(c, person, "prep-done", row["item_id"], f"finished prep: {what}")
            else:
                c.execute("UPDATE steps SET done_by = NULL, done_at = NULL WHERE id = ?", (step_id,))
                self._log(c, person, "prep-undone", row["item_id"], f"un-ticked prep: {what}")
        return self.item(row["item_id"])

    def delete_step(self, step_id, person):
        """Anyone may delete a prep step, but a dish must keep at least one (it holds the prep date and house)."""
        with self._write_lock, self._conn() as c:
            row = c.execute(
                "SELECT s.item_id, s.date, s.description, i.name FROM steps s JOIN items i ON i.id = s.item_id WHERE s.id = ?",
                (step_id,),
            ).fetchone()
            if not row:
                raise NotFound(f"no prep step {step_id}")
            left = c.execute("SELECT COUNT(*) FROM steps WHERE item_id = ?", (row["item_id"],)).fetchone()[0]
            if left <= 1:
                raise Conflict(f"{row['name']} needs at least one prep step. Edit the dish to change it instead")
            c.execute("DELETE FROM steps WHERE id = ?", (step_id,))
            what = row["description"] or f"step on {row['date']}"
            self._log(c, person, "delete-step", row["item_id"], f"deleted a prep step from {row['name']}: {what}")
        return self.item(row["item_id"])

    def suggest_removal(self, item_id, person, reason=""):
        reason = (reason or "").strip() if isinstance(reason, str) else ""
        if len(reason) > 300:
            raise ValidationError(["Reason is too long (max 300 characters)"])
        old = self.item(item_id)
        with self._write_lock, self._conn() as c:
            c.execute("UPDATE items SET removal_by = ?, removal_reason = ?, removal_at = ?, updated_at = ? WHERE id = ?",
                      (person, reason, now(), now(), item_id))
            self._log(c, person, "suggest-removal", item_id,
                      f"suggested removing {old['name']}" + (f": {reason}" if reason else ""))
        return self.item(item_id)

    def keep(self, item_id, person):
        old = self.item(item_id)
        if not old["removal_by"]:
            raise Conflict(f"Nobody has suggested removing {old['name']}")
        with self._write_lock, self._conn() as c:
            c.execute("UPDATE items SET removal_by = NULL, removal_reason = '', removal_at = NULL, updated_at = ? WHERE id = ?",
                      (now(), item_id))
            self._log(c, person, "keep", item_id, f"kept {old['name']} (removal suggested by {old['removal_by']})")
        return self.item(item_id)

    def claim(self, item_id, person, force=False):
        with self._write_lock, self._conn() as c:
            row = c.execute("SELECT name, rc FROM items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                raise NotFound(f"no item {item_id}")
            if row["rc"] and row["rc"] != person and not force:
                raise Conflict(f"{row['name']} is already claimed by {row['rc']}")
            c.execute("UPDATE items SET rc = ?, updated_at = ? WHERE id = ?", (person, now(), item_id))
            extra = f" (taking over from {row['rc']})" if row["rc"] and row["rc"] != person else ""
            self._log(c, person, "claim", item_id, f"claimed {row['name']}{extra}")
        return self.item(item_id)

    def unclaim(self, item_id, person):
        with self._write_lock, self._conn() as c:
            row = c.execute("SELECT name, rc FROM items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                raise NotFound(f"no item {item_id}")
            if row["rc"] != person:
                raise Conflict(f"Only {row['rc'] or 'the responsible cook'} can unclaim {row['name']}")
            c.execute("UPDATE items SET rc = NULL, updated_at = ? WHERE id = ?", (now(), item_id))
            self._log(c, person, "unclaim", item_id, f"unclaimed {row['name']}")
        return self.item(item_id)

    def set_restaurant(self, date, meal, data, person, log=True):
        """Mark a meal as eating out (data['restaurant'] true) or back to cooking at home (false)."""
        errors = []
        if date not in {d["date"] for d in self.days()}:
            errors.append("That day isn't on the plan")
        if meal not in config.MEAL_IDS:
            errors.append("Meal must be brunch or dinner")
        fields = {}
        for key, maxlen in (("place", 120), ("time", 60), ("notes", 500)):
            v = data.get(key) or ""
            if not isinstance(v, str):
                errors.append(f"{key} must be text")
                v = ""
            v = v.strip()
            if len(v) > maxlen:
                errors.append(f"{key} is too long (max {maxlen} characters)")
            fields[key] = v
        if errors:
            raise ValidationError(errors)
        meal_name = {m["id"]: m["label"] for m in config.MEALS}[meal].lower()
        with self._write_lock, self._conn() as c:
            if data.get("restaurant"):
                c.execute(
                    "INSERT INTO meal_info (date, meal, restaurant, place, time, notes, updated_at) VALUES (?, ?, 1, ?, ?, ?, ?)"
                    " ON CONFLICT (date, meal) DO UPDATE SET restaurant = 1, place = excluded.place, time = excluded.time,"
                    " notes = excluded.notes, updated_at = excluded.updated_at",
                    (date, meal, fields["place"], fields["time"], fields["notes"], now()),
                )
                where = f" at {fields['place']}" if fields["place"] else ""
                summary = f"set {date} {meal_name} to eating out{where}"
            else:
                c.execute("DELETE FROM meal_info WHERE date = ? AND meal = ?", (date, meal))
                summary = f"set {date} {meal_name} back to cooking at home"
            if log:
                self._log(c, person, "restaurant", None, summary)

    def add_day(self, date, label, person):
        if not DATE_RE.match(date or ""):
            raise ValidationError(["Date must look like 2026-12-26"])
        try:
            dt.date.fromisoformat(date)
        except ValueError:
            raise ValidationError(["That is not a real date"])
        with self._write_lock, self._conn() as c:
            if c.execute("SELECT 1 FROM days WHERE date = ?", (date,)).fetchone():
                raise Conflict(f"{date} is already on the plan")
            c.execute("INSERT INTO days (date, label) VALUES (?, ?)", (date, (label or "").strip()[:60]))
            self._log(c, person, "add-day", None, f"added day {date}")

    def load_seed(self, seed):
        with self._write_lock, self._conn() as c:
            for d in seed["days"]:
                c.execute("INSERT OR IGNORE INTO days (date, label) VALUES (?, ?)", (d["date"], d.get("label", "")))
            for k, v in seed.get("settings", {}).items():
                c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (k, json.dumps(v)))
        for m in seed.get("restaurants", []):
            self.set_restaurant(m["date"], m["meal"], dict(m, restaurant=True), "seed", log=False)
        for item in seed["items"]:
            self.add_item(item, "seed", strict=False, log=False)
