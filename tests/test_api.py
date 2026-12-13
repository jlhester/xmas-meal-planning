"""API, validation and gap-checker tests. Run: python3 -m unittest discover -s tests"""

import json
import os
from contextlib import closing
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

os.environ["QUIET"] = "1"
# Tests use the committed, fictional example family and menu, never the private family.json / seed.json.
_APP = Path(__file__).resolve().parent.parent / "app"
os.environ["FAMILY_FILE"] = str(_APP / "family.example.json")
os.environ["SEED_FILE"] = str(_APP / "seed.example.json")
os.environ["INITIAL_DB"] = str(_APP / "no-such-initial.db")  # never start tests from a private snapshot
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import plan  # noqa: E402
from server import make_server, open_store  # noqa: E402


def new_item(**over):
    item = {
        "name": "Fruit salad",
        "serve_date": "2026-12-25",
        "meal": "brunch",
        "category": "side",
        "tags": ["fruit"],
        "steps": [{"date": "2026-12-24", "time_of_day": "evening", "location": "Next door", "description": "Chop"}],
    }
    item.update(over)
    return item


class ServerCase(unittest.TestCase):
    base_path = ""
    password = ""
    admin_password = "santa"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = open_store(os.path.join(self.tmp.name, "t.db"))
        self.srv = make_server(self.store, "127.0.0.1", 0, self.base_path, self.password, self.admin_password)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.root = f"http://127.0.0.1:{self.srv.server_address[1]}{self.base_path}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def call(self, method, path, body=None, person="Avery", headers=None, raw=False):
        h = {"Content-Type": "application/json", **(headers or {})}
        if person:
            h["X-Person"] = person
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.root + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req) as r:
                payload = r.read()
                return r.status, (payload if raw else json.loads(payload or b"null"))
        except urllib.error.HTTPError as e:
            payload = e.read()
            e.close()
            try:
                return e.code, json.loads(payload)
            except json.JSONDecodeError:
                return e.code, payload

    def admin_cookie(self, password="santa"):
        req = urllib.request.Request(self.root + "/api/admin/login", data=json.dumps({"password": password}).encode(),
                                     method="POST", headers={"Content-Type": "application/json", "X-Person": "Avery"})
        with urllib.request.urlopen(req) as r:
            return r.headers["Set-Cookie"].split(";")[0]

    def plan(self):
        return self.call("GET", "/api/plan")[1]

    def find(self, name, date=None):
        for i in self.plan()["items"]:
            if i["name"] == name and (date is None or i["serve_date"] == date):
                return i
        raise AssertionError(f"{name} not found")


class TestSeedAndRead(ServerCase):
    def test_seed_loaded(self):
        p = self.plan()
        self.assertEqual([d["date"] for d in p["days"]], ["2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25"])
        self.assertGreater(len(p["items"]), 25)
        self.assertEqual(p["history"], [])  # seeding is not logged
        self.assertIn("household", p["settings"])
        self.assertIn("Finley", p["config"]["people"])

    def test_every_cook_has_a_distinct_colour(self):
        cfg = self.plan()["config"]
        self.assertEqual(sorted(cfg["personColors"]), sorted(cfg["people"]))
        self.assertEqual(len(set(cfg["personColors"].values())), len(cfg["people"]))

    def test_index_and_static(self):
        status, body = self.call("GET", "/", raw=True)
        self.assertEqual(status, 200)
        self.assertIn(b"<!DOCTYPE html>", body)
        self.assertEqual(self.call("GET", "/static/app.js", raw=True)[0], 200)
        self.assertEqual(self.call("GET", "/static/../server.py", raw=True)[0], 404)

    def test_advance_flag(self):
        cookies = self.find("Christmas sugar cookies")
        self.assertTrue(all(s["advance"] for s in cookies["steps"]))
        tortillas = self.find("Tortillas")  # morning of the 24th, for dinner on the 24th
        self.assertTrue(tortillas["steps"][0]["advance"])
        queso = self.find("Chips and queso")  # morning of the 24th, for brunch on the 24th
        self.assertFalse(queso["steps"][0]["advance"])


class TestWrites(ServerCase):
    def test_add_edit_delete(self):
        status, item = self.call("POST", "/api/items", new_item(rc="Devon"))
        self.assertEqual(status, 201)
        self.assertEqual(item["rc"], "Devon")
        self.assertEqual(item["steps"][0]["location"], "Next door")

        edited = dict(new_item(name="Fruit salad (big)"), steps=item["steps"] + [
            {"date": "2026-12-25", "time_of_day": "morning", "location": "Main house", "oven_minutes": 10, "oven_temp_f": 350}])
        status, item2 = self.call("PUT", f"/api/items/{item['id']}", edited, person="Harper")
        self.assertEqual(status, 200)
        self.assertEqual(item2["name"], "Fruit salad (big)")
        self.assertEqual(len(item2["steps"]), 2)

        admin = self.admin_cookie()
        status, _ = self.call("DELETE", f"/api/items/{item['id']}", person="Indy", headers={"Cookie": admin})
        self.assertEqual(status, 200)
        self.assertEqual(self.call("DELETE", f"/api/items/{item['id']}", person="Indy", headers={"Cookie": admin})[0], 404)
        actions = [(h["person"], h["action"]) for h in self.plan()["history"]]
        self.assertEqual(actions, [("Indy", "delete"), ("Harper", "edit"), ("Avery", "add")])

    def test_validation_lists_every_problem(self):
        bad = {"name": " ", "serve_date": "2026-12-31", "meal": "lunch", "category": "soup", "rc": "Santa",
               "recipe_url": "javascript:alert(1)", "tags": ["meat"],
               "steps": [{"date": "2026-12-26", "time_of_day": "noonish", "location": "Moon", "oven_minutes": 30}]}
        status, body = self.call("POST", "/api/items", bad)
        self.assertEqual(status, 400)
        text = " | ".join(body["errors"])
        for fragment in ("Name is required", "Serve date", "Meal", "Category", "Responsible cook", "Recipe link",
                         "tags", "time of day", "location", "both oven time and oven temperature"):
            self.assertIn(fragment, text)

    def test_prep_after_serve_rejected(self):
        status, body = self.call("POST", "/api/items", new_item(steps=[{"date": "2026-12-25", "time_of_day": "evening", "location": "Main house"}], serve_date="2026-12-24"))
        self.assertEqual(status, 400)
        self.assertIn("after the serve date", body["errors"][0])

    def test_steps_required(self):
        status, body = self.call("POST", "/api/items", new_item(steps=[]))
        self.assertEqual(status, 400)

    def test_view_only_and_unknown_people_rejected(self):
        for person in (None, "view-only", "Santa"):
            status, body = self.call("POST", "/api/items", new_item(), person=person)
            self.assertEqual(status, 400, person)
            self.assertIn("Pick who you are", body["errors"][0])

    def test_json_content_type_required(self):
        status, _ = self.call("POST", "/api/items", new_item(), headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 400)

    def test_add_day(self):
        self.assertEqual(self.call("POST", "/api/days", {"date": "2026-12-26", "label": "Boxing Day"})[0], 201)
        self.assertEqual(self.call("POST", "/api/days", {"date": "2026-12-26"})[0], 409)
        self.assertEqual(self.call("POST", "/api/days", {"date": "2026-02-30"})[0], 400)
        self.assertIn("2026-12-26", [d["date"] for d in self.plan()["days"]])


class TestRemoval(ServerCase):
    def test_suggest_and_keep(self):
        toffee = self.find("Toffee")
        self.assertIsNone(toffee["removal_by"])
        status, item = self.call("POST", f"/api/items/{toffee['id']}/suggest-removal", {"reason": "Too much candy"}, person="Harper")
        self.assertEqual((status, item["removal_by"], item["removal_reason"]), (200, "Harper", "Too much candy"))
        info = [w for w in self.plan()["warnings"] if w["kind"] == "removal"]
        self.assertEqual([w["message"] for w in info], ["Harper suggests removing Toffee: Too much candy"])
        # editing the dish keeps the suggestion
        edited = {k: toffee[k] for k in ("name", "serve_date", "meal", "category", "rc", "recipe_url", "notes", "tags", "allergens", "steps")}
        edited["name"] = "Toffee (almond-free)"
        self.assertEqual(self.call("PUT", f"/api/items/{toffee['id']}", edited)[1]["removal_by"], "Harper")
        status, item = self.call("POST", f"/api/items/{toffee['id']}/keep", {}, person="Gray")
        self.assertEqual((status, item["removal_by"]), (200, None))
        self.assertEqual(self.call("POST", f"/api/items/{toffee['id']}/keep", {}, person="Gray")[0], 409)
        summaries = [h["summary"] for h in self.plan()["history"]]
        self.assertIn("suggested removing Toffee: Too much candy", summaries)
        self.assertIn("kept Toffee (almond-free) (removal suggested by Harper)", summaries)

    def test_view_only_cannot_suggest(self):
        toffee = self.find("Toffee")
        self.assertEqual(self.call("POST", f"/api/items/{toffee['id']}/suggest-removal", {}, person="view-only")[0], 400)

    def test_only_admin_can_delete(self):
        toffee = self.find("Toffee")
        # picking the name "Avery" is not enough
        status, body = self.call("DELETE", f"/api/items/{toffee['id']}", person="Avery")
        self.assertEqual(status, 403)
        self.assertIn("Only Avery can delete", body["errors"][0])
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.admin_cookie("wrong")
        self.assertEqual(cm.exception.code, 403)
        cm.exception.close()
        self.assertEqual(self.call("DELETE", f"/api/items/{toffee['id']}", person="Avery", headers={"Cookie": "xmas2026_admin=forged"})[0], 403)
        self.assertFalse(self.plan()["isAdmin"])
        admin = self.admin_cookie()
        self.assertTrue(self.call("GET", "/api/plan", headers={"Cookie": admin})[1]["isAdmin"])
        self.assertEqual(self.call("DELETE", f"/api/items/{toffee['id']}", person="Avery", headers={"Cookie": admin})[0], 200)


class TestPrepDone(ServerCase):
    def test_tick_untick_and_keep_through_edit(self):
        pancakes = self.find("Pancakes")
        first, second = pancakes["steps"]
        status, item = self.call("POST", f"/api/steps/{first['id']}/done", {"done": True}, person="Casey")
        self.assertEqual(status, 200)
        self.assertEqual([s["done_by"] for s in item["steps"]], ["Casey", None])
        self.assertTrue(item["steps"][0]["done_at"])
        # edit the dish (client sends step ids back): the tick survives, a brand-new step starts unticked
        edited = {k: item[k] for k in ("name", "serve_date", "meal", "category", "rc", "recipe_url", "notes", "tags", "allergens")}
        edited["steps"] = [dict(s) for s in item["steps"]] + [{"date": "2026-12-24", "time_of_day": "morning", "location": "Main house", "description": "Warm in oven", "oven_minutes": 10, "oven_temp_f": 300}]
        edited["steps"][1]["description"] = "Defrost overnight"
        status, item = self.call("PUT", f"/api/items/{pancakes['id']}", edited)
        self.assertEqual(status, 200)
        self.assertEqual([s["done_by"] for s in item["steps"]], ["Casey", None, None])
        # untick
        status, item = self.call("POST", f"/api/steps/{item['steps'][0]['id']}/done", {"done": False}, person="Devon")
        self.assertEqual([s["done_by"] for s in item["steps"]], [None, None, None])
        summaries = [h["summary"] for h in self.plan()["history"]]
        self.assertIn("finished prep: Pancakes (Make a big batch and freeze)", summaries)
        self.assertIn("un-ticked prep: Pancakes (Make a big batch and freeze)", summaries)

    def test_step_done_rules(self):
        step = self.find("Pancakes")["steps"][0]
        self.assertEqual(self.call("POST", f"/api/steps/{step['id']}/done", {"done": True}, person="view-only")[0], 400)
        self.assertEqual(self.call("POST", "/api/steps/99999/done", {"done": True})[0], 404)
        # a step id from another dish is ignored on edit (no tick smuggled in)
        self.call("POST", f"/api/steps/{step['id']}/done", {"done": True})
        toffee = self.find("Toffee")
        edited = {k: toffee[k] for k in ("name", "serve_date", "meal", "category", "rc", "recipe_url", "notes", "tags", "allergens")}
        edited["steps"] = [dict(toffee["steps"][0], id=step["id"])]
        self.assertEqual(self.call("PUT", f"/api/items/{toffee['id']}", edited)[1]["steps"][0]["done_by"], None)


class TestDeleteStep(ServerCase):
    def test_anyone_can_delete_a_step_but_not_the_last(self):
        cookies = self.find("Christmas sugar cookies")
        self.assertEqual(len(cookies["steps"]), 3)
        decorate = cookies["steps"][2]["id"]
        status, item = self.call("DELETE", f"/api/steps/{decorate}", person="Indy")  # no admin cookie needed
        self.assertEqual(status, 200)
        self.assertEqual(len(item["steps"]), 2)
        self.assertIn("deleted a prep step from Christmas sugar cookies: Decorate cookies",
                      self.plan()["history"][0]["summary"])
        self.assertEqual(self.call("DELETE", f"/api/steps/{decorate}", person="Indy")[0], 404)
        self.call("DELETE", f"/api/steps/{item['steps'][1]['id']}", person="Indy")
        status, body = self.call("DELETE", f"/api/steps/{item['steps'][0]['id']}", person="Indy")
        self.assertEqual(status, 409)
        self.assertIn("needs at least one prep step", body["errors"][0])

    def test_view_only_cannot_delete_steps(self):
        step = self.find("Pancakes")["steps"][0]
        self.assertEqual(self.call("DELETE", f"/api/steps/{step['id']}", person="view-only")[0], 400)


class TestHardening(ServerCase):
    password = "jingle"

    def post_login(self, pw, headers=None):
        req = urllib.request.Request(self.root + "/login", data=f"password={pw}".encode(), method="POST", headers=headers or {})
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        try:
            with urllib.request.build_opener(NoRedirect).open(req) as r:
                return r.status, dict(r.headers)
        except urllib.error.HTTPError as e:
            e.read(); e.close()
            return e.code, dict(e.headers)

    def test_security_headers_and_robots(self):
        with urllib.request.urlopen(self.root + "/robots.txt") as r:
            self.assertEqual(r.read(), b"User-agent: *\nDisallow: /\n")
            for h in ("Content-Security-Policy", "X-Frame-Options", "Referrer-Policy", "X-Robots-Tag"):
                self.assertIn(h, r.headers)
            self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])
            self.assertNotIn("Python", r.headers["Server"])

    def test_login_rate_limited_per_client(self):
        for _ in range(10):
            self.assertEqual(self.post_login("guess")[0], 401)
        # now locked: even the right passphrase is refused for this client
        self.assertEqual(self.post_login("jingle")[0], 429)
        # admin login shares the same limiter
        status, body = self.call("POST", "/api/admin/login", {"password": "x"})
        self.assertIn(status, (401, 429))

    def test_client_ip_header_separates_clients(self):
        os.environ["CLIENT_IP_HEADER"] = "Fly-Client-IP"
        try:
            self.srv.RequestHandlerClass.app.ip_header = "Fly-Client-IP"
            for _ in range(10):
                self.post_login("guess", {"Fly-Client-IP": "203.0.113.5"})
            self.assertEqual(self.post_login("jingle", {"Fly-Client-IP": "203.0.113.5"})[0], 429)
            self.assertEqual(self.post_login("jingle", {"Fly-Client-IP": "198.51.100.7"})[0], 303)
        finally:
            del os.environ["CLIENT_IP_HEADER"]

    def cloudflare_mode(self):
        app = self.srv.RequestHandlerClass.app
        app.ip_header, app.cloudflare_only = "Fly-Client-IP", True

    def test_cloudflare_only_refuses_direct_requests(self):
        self.cloudflare_mode()
        cf = {"Fly-Client-IP": "104.16.1.2", "CF-Connecting-IP": "203.0.113.9"}
        for headers in ({"Fly-Client-IP": "203.0.113.9"}, {"Fly-Client-IP": "203.0.113.9", "CF-Connecting-IP": "1.2.3.4"}, {}):
            req = urllib.request.Request(self.root + "/login", headers=headers)
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req)
            self.assertEqual(e.exception.code, 403, headers)
            e.exception.close()
        self.assertEqual(self.post_login("jingle", {"Fly-Client-IP": "203.0.113.9"})[0], 403)
        status, _ = self.call("PUT", "/api/items/1", {}, headers={"Fly-Client-IP": "203.0.113.9"})
        self.assertEqual(status, 403)
        # Fly's health checks and monitors still get through
        with urllib.request.urlopen(self.root + "/api/health") as r:
            self.assertEqual(r.status, 200)
        # via Cloudflare (IPv4 and IPv6 edges) it works
        req = urllib.request.Request(self.root + "/login", headers=cf)
        with urllib.request.urlopen(req) as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(r.headers["Cache-Control"], "private, no-cache")
        self.assertEqual(self.post_login("jingle", {"Fly-Client-IP": "2606:4700::1", "CF-Connecting-IP": "203.0.113.9"})[0], 303)

    def test_cloudflare_visitor_ip_used_for_rate_limit(self):
        self.cloudflare_mode()
        edge = "162.158.4.4"  # same Cloudflare edge, different visitors
        for _ in range(10):
            self.post_login("guess", {"Fly-Client-IP": edge, "CF-Connecting-IP": "203.0.113.5"})
        self.assertEqual(self.post_login("jingle", {"Fly-Client-IP": edge, "CF-Connecting-IP": "203.0.113.5"})[0], 429)
        self.assertEqual(self.post_login("jingle", {"Fly-Client-IP": edge, "CF-Connecting-IP": "198.51.100.7"})[0], 303)

    def test_cf_header_ignored_when_not_in_cloudflare_mode(self):
        self.srv.RequestHandlerClass.app.ip_header = "Fly-Client-IP"
        for n in range(10):  # rotating a fake CF-Connecting-IP must not dodge the per-client limit
            self.post_login("guess", {"Fly-Client-IP": "203.0.113.5", "CF-Connecting-IP": f"10.9.9.{n}"})
        self.assertEqual(self.post_login("jingle", {"Fly-Client-IP": "203.0.113.5", "CF-Connecting-IP": "10.9.9.99"})[0], 429)

    def test_global_limit(self):
        limiter = self.srv.RequestHandlerClass.app.limiter
        for n in range(100):
            limiter.failed(f"10.0.0.{n}")
        self.assertEqual(self.post_login("jingle", {})[0], 429)

    def test_secure_cookie_flag(self):
        app = self.srv.RequestHandlerClass.app
        self.assertNotIn("Secure", self.post_login("jingle")[1]["Set-Cookie"])
        app.cookie_secure = True
        self.assertIn("; Secure", self.post_login("jingle")[1]["Set-Cookie"])


class TestInitialDb(unittest.TestCase):
    def test_first_start_copies_initial_db_then_never_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = open_store(os.path.join(tmp, "src.db"))
            src.add_item(new_item(name="Only in the snapshot"), "Avery")
            snap = os.path.join(tmp, "initial.db")
            import sqlite3
            with sqlite3.connect(os.path.join(tmp, "src.db")) as a, sqlite3.connect(snap) as b:
                a.backup(b)
            target = os.path.join(tmp, "live.db")
            names = [i["name"] for i in open_store(target, snap).items()]
            self.assertIn("Only in the snapshot", names)
            # a later start with an existing DB ignores the snapshot (and doesn't re-seed)
            live = open_store(target, snap)
            live.add_item(new_item(name="Added live"), "Indy")
            self.assertIn("Added live", [i["name"] for i in open_store(target, snap).items()])


class TestFamilyConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved_env = {k: os.environ.get(k) for k in ("FAMILY_FILE", "SEED_FILE")}

    def tearDown(self):
        for k, v in self.saved_env.items():
            os.environ[k] = v
        self.tmp.cleanup()

    def family_file(self, **over):
        fam = json.loads((_APP / "family.example.json").read_text())
        fam.update(over)
        path = os.path.join(self.tmp.name, "family.json")
        Path(path).write_text(json.dumps(fam))
        return path

    def test_file_is_saved_and_used_after_it_is_gone(self):
        import config
        people = json.loads((_APP / "family.example.json").read_text())["people"] + ["Zed"]
        os.environ["FAMILY_FILE"] = self.family_file(people=people, title="Test feast")
        db = os.path.join(self.tmp.name, "x.db")
        open_store(db)
        self.assertEqual(config.PEOPLE, people)
        # later start where the family file is gone (e.g. a deploy built from git): the DB copy is used,
        # even with require_family (production)
        os.environ["FAMILY_FILE"] = os.path.join(self.tmp.name, "missing.json")
        open_store(db, require_family=True)
        self.assertEqual((config.PEOPLE, config.TITLE), (people, "Test feast"))
        self.assertEqual(config.PERSON_COLORS["Avery"], config.PALETTE[0])
        self.assertEqual(config.PERSON_COLORS["Zed"], config.OVERFLOW_COLOR)  # 10th cook: grey, not a new hue

    def test_production_refuses_example_data(self):
        from server import StartupError
        os.environ["FAMILY_FILE"] = os.path.join(self.tmp.name, "missing.json")
        with self.assertRaises(StartupError):
            open_store(os.path.join(self.tmp.name, "y.db"), require_family=True)

    def test_invalid_family_rejected(self):
        import config
        for bad in ({"admin": "Nobody"}, {"people": []}, {"people": ["A", "A"], "admin": "A"},
                    {"locations": []}, {"colors": {"Stranger": "#000"}}):
            os.environ["FAMILY_FILE"] = self.family_file(**bad)
            with self.assertRaises(config.FamilyConfigError, msg=bad):
                open_store(os.path.join(self.tmp.name, f"z{len(str(bad))}.db"))


class TestActivityLegacy(unittest.TestCase):
    def test_changes_from_before_the_log_still_listed_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = open_store(os.path.join(tmp, "a.db"))
            store.add_item(new_item(name="Old"), "Avery")
            import sqlite3
            with closing(sqlite3.connect(os.path.join(tmp, "a.db"))) as c:  # simulate a pre-log database
                c.execute("DELETE FROM audit"); c.commit()
            store.add_item(new_item(name="New"), "Blake")
            details = [e["detail"] for e in store.activity()["events"] if e["kind"] == "change"]
            self.assertEqual(len([d for d in details if "Old" in d]), 1)
            self.assertTrue(details.index(next(d for d in details if "New" in d)) < details.index(next(d for d in details if "Old" in d)))


class TestActivityLog(ServerCase):
    password = "jingle"
    UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1"

    def request(self, method, path, body=None, headers=None, form=None):
        h = {"User-Agent": self.UA, **(headers or {})}
        data = None
        if form is not None:
            data = form.encode()
        elif body is not None:
            data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
        req = urllib.request.Request(self.root + path, data=data, method=method, headers=h)
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        try:
            with urllib.request.build_opener(NoRedirect).open(req) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            body = e.read(); e.close()
            return e.code, e.headers, body

    def sign_in(self):
        status, headers, _ = self.request("POST", "/login", form="password=jingle")
        self.assertEqual(status, 303)
        cookies = [c.split(";")[0] for c in headers.get_all("Set-Cookie")]
        self.assertTrue(any(c.startswith("xmas2026_device=") for c in cookies), cookies)
        return "; ".join(cookies)

    def activity(self, cookie):
        status, _, body = self.request("GET", "/api/activity", headers={"Cookie": cookie})
        return status, json.loads(body)

    def test_signins_names_changes_and_refusals_are_logged(self):
        self.request("POST", "/login", form="password=wrong")
        cookie = self.sign_in()
        device = [c.split("=", 1)[1] for c in cookie.split("; ") if c.startswith("xmas2026_device=")][0]
        h = {"Cookie": cookie}
        self.request("GET", "/", headers=h)
        self.request("POST", "/api/whoami", {"person": "Blake"}, headers=h)
        self.request("POST", "/api/whoami", {"person": "Blake"}, headers=h)  # unchanged: not logged twice
        status, _, body = self.request("POST", "/api/items", new_item(name="Logged dish"), headers={**h, "X-Person": "Blake"})
        self.assertEqual(status, 201)
        item_id = json.loads(body)["id"]
        self.assertEqual(self.request("DELETE", f"/api/items/{item_id}", headers={**h, "X-Person": "Blake"})[0], 403)

        # the log is admin-only
        self.assertEqual(self.activity(cookie)[0], 403)
        status, hdrs, _ = self.request("POST", "/api/admin/login", {"password": "santa"}, headers={**h, "X-Person": "Avery"})
        admin_cookie = cookie + "; " + hdrs["Set-Cookie"].split(";")[0]
        status, log = self.activity(admin_cookie)
        self.assertEqual(status, 200)
        kinds = [e["kind"] for e in reversed(log["events"])]
        self.assertEqual(kinds[:6], ["signin-failed", "signin", "visit", "picked-name", "change", "delete-refused"])
        for k in ("signin-failed", "signin", "visit", "picked-name", "change", "delete-refused", "admin-unlock"):
            self.assertIn(k, kinds)
        self.assertEqual(kinds.count("picked-name"), 1)
        change = next(e for e in log["events"] if e["kind"] == "change")
        self.assertEqual((change["person"], change["device"]), ("Blake", device))
        self.assertIn("Logged dish", change["detail"])
        dev = next(d for d in log["devices"] if d["id"] == device)
        self.assertEqual((dev["label"], dev["person"]), ("iPhone · Safari", "Blake"))
        # everyone's history feed doesn't expose devices or addresses
        status, _, body = self.request("GET", "/api/plan", headers=h)
        self.assertNotIn("device", json.loads(body)["history"][0])
        self.assertNotIn("ip", json.loads(body)["history"][0])

    def test_lockout_logged_once_per_window(self):
        for _ in range(10):
            self.request("POST", "/login", form="password=wrong")
        for _ in range(5):
            self.assertEqual(self.request("POST", "/login", form="password=jingle")[0], 429)
        events = self.store.activity()["events"]
        self.assertEqual(sum(e["kind"] == "signin-locked" for e in events), 1)
        self.assertEqual(sum(e["kind"] == "signin-failed" for e in events), 10)

    def test_forged_device_cookie_ignored(self):
        cookie = self.sign_in()
        auth = [c for c in cookie.split("; ") if c.startswith("xmas2026_auth=")][0]
        status, headers, _ = self.request("GET", "/", headers={"Cookie": auth + "; xmas2026_device=<script>"})
        self.assertEqual(status, 200)
        self.assertRegex(headers["Set-Cookie"], r"xmas2026_device=[0-9a-f]{16};")


class TestRemovedAllergen(ServerCase):
    def test_plan_still_loads_when_a_dish_has_an_allergen_no_longer_listed(self):
        status, item = self.call("POST", "/api/items", new_item(name="Old flag", allergens=["egg"]))
        self.assertEqual(status, 201)
        import sqlite3
        with closing(sqlite3.connect(self.store.path)) as c:
            c.execute("UPDATE items SET allergens = ? WHERE id = ?", ('["retired-allergen"]', item["id"])); c.commit()
        status, plan_ = self.call("GET", "/api/plan")
        self.assertEqual(status, 200)
        self.assertTrue(any("retired-allergen" in w["message"] for w in plan_["warnings"] if w.get("item_id") == item["id"]))


class TestNoAdminPassword(ServerCase):
    admin_password = ""

    def test_delete_disabled(self):
        toffee = self.find("Toffee")
        self.assertFalse(self.plan()["adminEnabled"])
        status, body = self.call("POST", "/api/admin/login", {"password": ""})
        self.assertEqual(status, 403)
        self.assertIn("ADMIN_PASSWORD", body["errors"][0])
        self.assertEqual(self.call("DELETE", f"/api/items/{toffee['id']}", headers={"Cookie": "xmas2026_admin="})[0], 403)


class TestClaims(ServerCase):
    def test_claim_flow(self):
        beans = self.find("Refried beans")
        self.assertIsNone(beans["rc"])
        status, item = self.call("POST", f"/api/items/{beans['id']}/claim", {}, person="Casey")
        self.assertEqual((status, item["rc"]), (200, "Casey"))
        # someone else cannot claim it without force
        status, body = self.call("POST", f"/api/items/{beans['id']}/claim", {}, person="Devon")
        self.assertEqual(status, 409)
        self.assertIn("Casey", body["errors"][0])
        # nor unclaim it
        self.assertEqual(self.call("POST", f"/api/items/{beans['id']}/unclaim", {}, person="Devon")[0], 409)
        # but can take over with force
        status, item = self.call("POST", f"/api/items/{beans['id']}/claim", {"force": True}, person="Devon")
        self.assertEqual(item["rc"], "Devon")
        status, item = self.call("POST", f"/api/items/{beans['id']}/unclaim", {}, person="Devon")
        self.assertIsNone(item["rc"])
        summaries = [h["summary"] for h in self.plan()["history"]]
        self.assertIn("claimed Refried beans (taking over from Casey)", summaries)


class TestGaps(ServerCase):
    def kinds(self, date, meal=None):
        return {w["kind"] for w in self.plan()["warnings"] if w["day"] == date and (meal is None or w["meal"] == meal)}

    def test_seed_gaps(self):
        # 22nd and 23rd are eating out (seeded), so no missing-component warnings
        for d in ("2026-12-22", "2026-12-23"):
            self.assertEqual(self.kinds(d), set(), d)
        # Christmas Eve brunch: pancakes (main), coquito (drink), but no fruit
        self.assertIn("no-fruit", self.kinds("2026-12-24", "brunch"))
        self.assertNotIn("no-main", self.kinds("2026-12-24", "brunch"))
        # Christmas Eve dinner has no dessert
        self.assertIn("no-dessert", self.kinds("2026-12-24", "dinner"))
        # Christmas dinner has no drinks
        self.assertIn("no-drink", self.kinds("2026-12-25", "dinner"))
        self.assertNotIn("no-vegetable", self.kinds("2026-12-25", "dinner"))

    def test_gap_clears_when_item_added(self):
        self.assertIn("no-fruit", self.kinds("2026-12-25", "brunch"))
        self.call("POST", "/api/items", new_item())
        self.assertNotIn("no-fruit", self.kinds("2026-12-25", "brunch"))

    def test_restaurant_toggle(self):
        seeded = {(m["date"], m["meal"]) for m in self.plan()["mealInfo"]}
        self.assertEqual(seeded, {(d, m) for d in ("2026-12-22", "2026-12-23") for m in ("brunch", "dinner")})
        # back to cooking at home: the empty-meal warning returns
        self.assertEqual(self.call("PUT", "/api/meals/2026-12-22/dinner", {"restaurant": False})[0], 200)
        self.assertIn("empty-meal", self.kinds("2026-12-22", "dinner"))
        # eating out again, with details; editing keeps one row
        for place in ("Uchi", "Odd Duck"):
            status, _ = self.call("PUT", "/api/meals/2026-12-22/dinner", {"restaurant": True, "place": place, "time": "6:30 pm"})
            self.assertEqual(status, 200)
        info = [m for m in self.plan()["mealInfo"] if m["date"] == "2026-12-22" and m["meal"] == "dinner"]
        self.assertEqual([(m["place"], m["time"]) for m in info], [("Odd Duck", "6:30 pm")])
        self.assertEqual(self.kinds("2026-12-22", "dinner"), set())
        # Christmas Day brunch has dishes but is missing fruit: eating out silences that too
        self.assertIn("no-fruit", self.kinds("2026-12-25", "brunch"))
        self.call("PUT", "/api/meals/2026-12-25/brunch", {"restaurant": True})
        self.assertEqual({k for k in self.kinds("2026-12-25", "brunch") if k.startswith(("no-", "empty"))}, set())
        summaries = [h["summary"] for h in self.plan()["history"]]
        self.assertIn("set 2026-12-22 dinner to eating out at Odd Duck", summaries)
        self.assertIn("set 2026-12-22 dinner back to cooking at home", summaries)

    def test_restaurant_validation(self):
        self.assertEqual(self.call("PUT", "/api/meals/2026-12-30/dinner", {"restaurant": True})[0], 400)
        self.assertEqual(self.call("PUT", "/api/meals/2026-12-22/lunch", {"restaurant": True})[0], 400)
        self.assertEqual(self.call("PUT", "/api/meals/2026-12-22/dinner", {"restaurant": True, "place": "x" * 200})[0], 400)
        self.assertEqual(self.call("PUT", "/api/meals/2026-12-22/dinner", {"restaurant": False}, person="view-only")[0], 400)

    def test_info_warnings(self):
        kinds = {w["kind"] for w in self.plan()["warnings"]}
        self.assertTrue({"unclaimed", "allergen", "oven-temp"} <= kinds)

    def test_oven_busy(self):
        steps = [{"date": "2026-12-25", "time_of_day": "morning", "location": "Next door", "oven_minutes": 250, "oven_temp_f": 325}]
        self.call("POST", "/api/items", new_item(name="Turkey", category="main", steps=steps))
        busy = [w for w in self.plan()["warnings"] if w["kind"] == "oven-busy"]
        self.assertTrue(any("Next door" in w["message"] for w in busy))

    def test_is_advance_step_rules(self):
        dinner = {"serve_date": "2026-12-24", "meal": "dinner"}
        brunch = {"serve_date": "2026-12-24", "meal": "brunch"}
        self.assertTrue(plan.is_advance_step(brunch, {"date": "2026-12-23", "time_of_day": "evening"}))
        self.assertTrue(plan.is_advance_step(dinner, {"date": "2026-12-24", "time_of_day": "midday"}))
        self.assertFalse(plan.is_advance_step(dinner, {"date": "2026-12-24", "time_of_day": "afternoon"}))
        self.assertFalse(plan.is_advance_step(brunch, {"date": "2026-12-24", "time_of_day": "morning"}))


class TestBasePath(ServerCase):
    base_path = "/christmas2026"

    def test_prefix(self):
        self.assertEqual(self.call("GET", "/api/plan")[0], 200)
        self.assertEqual(self.call("GET", "/static/style.css", raw=True)[0], 200)

    def test_bare_prefix_redirects_to_slash(self):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(NoRedirect)
        with self.assertRaises(urllib.error.HTTPError) as cm:
            opener.open(self.root)
        self.assertEqual(cm.exception.code, 303)
        self.assertEqual(cm.exception.headers["Location"], "/christmas2026/")

    def test_proxy_that_strips_prefix_still_works(self):
        root = f"http://127.0.0.1:{self.srv.server_address[1]}"
        with urllib.request.urlopen(root + "/api/plan") as r:
            self.assertEqual(r.status, 200)


class TestPassword(ServerCase):
    password = "jingle"

    def test_locked_until_login(self):
        self.assertEqual(self.call("GET", "/api/plan")[0], 401)
        self.assertEqual(self.call("POST", "/api/items", new_item())[0], 401)
        self.assertEqual(self.call("GET", "/api/health")[0], 200)
        self.assertEqual(self.call("GET", "/static/style.css", raw=True)[0], 200)

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(NoRedirect)
        def login(pw):
            req = urllib.request.Request(self.root + "/login", data=f"password={pw}".encode(), method="POST")
            try:
                opener.open(req)
            except urllib.error.HTTPError as e:
                return e
        self.assertEqual(login("wrong").code, 401)
        ok = login("jingle")
        self.assertEqual(ok.code, 303)
        cookie = ok.headers["Set-Cookie"].split(";")[0]
        self.assertIn("HttpOnly", ok.headers["Set-Cookie"])
        self.assertEqual(self.call("GET", "/api/plan", headers={"Cookie": cookie})[0], 200)
        self.assertEqual(self.call("GET", "/api/plan", headers={"Cookie": "xmas2026_auth=forged"})[0], 401)


if __name__ == "__main__":
    unittest.main()
