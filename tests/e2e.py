"""Browser end-to-end test. Starts its own server on a throwaway DB and drives Chrome with Playwright.

Run:  uv run --no-project --with playwright python tests/e2e.py [screenshot-dir]
Uses the installed Google Chrome (channel="chrome"); no Playwright browser download needed.
"""

import os
import re
import sys
import tempfile
import threading
from pathlib import Path

os.environ["QUIET"] = "1"
# Tests use the committed, fictional example family and menu, never the private family.json / seed.json.
_APP = Path(__file__).resolve().parent.parent / "app"
os.environ["FAMILY_FILE"] = str(_APP / "family.example.json")
os.environ["SEED_FILE"] = str(_APP / "seed.example.json")
os.environ["INITIAL_DB"] = str(_APP / "no-such-initial.db")  # never start tests from a private snapshot
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

from playwright.sync_api import expect, sync_playwright  # noqa: E402

from server import make_server, open_store  # noqa: E402

SHOTS = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="xmas-shots-"))
SHOTS.mkdir(parents=True, exist_ok=True)
BASE = os.environ.get("E2E_BASE_PATH", "/christmas2026")


def card(page, name):
    return page.locator("article.card", has=page.locator("h5", has_text=name)).first


def meal(page, date, meal_id):
    return page.locator(f"#day-{date} .meal[data-meal='{meal_id}']")


def main():
    tmp = tempfile.TemporaryDirectory()
    store = open_store(os.path.join(tmp.name, "e2e.db"))
    srv = make_server(store, "127.0.0.1", 0, BASE, admin_password="santa")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}{BASE}"
    errors = []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        # The test deliberately sends one wrong admin passphrase; Chrome logs that 403 as a console error.
        page.on("console", lambda m: m.type == "error" and "status of 403" not in m.text and errors.append(m.text))
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: d.accept())  # confirm() for take-over and delete

        # 1. first visit: bare prefix redirects, role picker opens
        page.goto(url)
        expect(page.locator("#role-dialog")).to_be_visible()
        page.screenshot(path=SHOTS / "01-role-picker.png")
        page.locator("#role-grid button", has_text="Casey").click()
        expect(page.locator("#role-chip")).to_contain_text("Casey")
        print("ok  role picker")

        # 2. menu renders every day; gap checker shows missing pieces
        expect(page.locator("section.day")).to_have_count(4)
        expect(page.locator(".attention")).to_contain_text("missing pieces")
        expect(meal(page, "2026-12-25", "dinner").locator(".gaps")).to_contain_text("no drinks")
        expect(meal(page, "2026-12-24", "brunch").locator(".gaps")).to_contain_text("no fruit dish")
        expect(page.locator("#day-2026-12-22 .meal.prep")).to_contain_text("Christmas sugar cookies")
        # Tortillas (morning of the 24th for dinner that day) appear in that day's prep
        expect(page.locator("#day-2026-12-24 .meal.prep")).to_contain_text("Tortillas")
        # prep is chronological, and within a time slot the dish needed soonest comes first
        prep24 = page.locator("#day-2026-12-24 .meal.prep .step-item .step-main b").all_inner_texts()
        assert prep24[:3] == ["Tortillas", "Coconut pie", "Cranberry curd tart"], prep24
        page.screenshot(path=SHOTS / "02-menu-desktop.png", full_page=True)
        print("ok  menu + gaps")

        # 2b. eating out: the 22nd is seeded as restaurant meals; switch dinner home and back
        d22 = meal(page, "2026-12-22", "dinner")
        expect(d22.locator(".eating-out")).to_contain_text("Eating out")
        expect(d22).not_to_contain_text("No dinner planned")
        d22.get_by_role("button", name="Edit restaurant").click()
        page.locator("#meal-form input[name='place']").fill("Odd Duck")
        page.locator("#meal-form input[name='time']").fill("6:30 pm")
        page.locator("#meal-form").get_by_role("button", name="Save").click()
        expect(d22.locator(".eating-out")).to_contain_text("Eating out: Odd Duck")
        expect(d22.locator(".eating-out")).to_contain_text("6:30 pm")
        page.screenshot(path=SHOTS / "02b-eating-out.png")
        d22.get_by_role("button", name="Edit restaurant").click()
        page.get_by_role("button", name="Cook at home instead").click()
        expect(d22.locator(".gaps")).to_contain_text("No dinner planned yet")
        d22.get_by_role("button", name="🍽 Eating out").click()
        page.locator("#meal-form").get_by_role("button", name="Save").click()
        expect(d22.locator(".eating-out")).to_be_visible()
        print("ok  eating out")

        # 3. claim, Mine filter
        beans = card(page, "Refried beans")
        beans.get_by_role("button", name="Claim").click()
        expect(card(page, "Refried beans").locator(".rc")).to_contain_text("Casey")
        page.locator("[data-who='mine']").click()
        expect(page.locator("article.card")).to_have_count(1)
        expect(page.locator("#filter-cook")).to_have_value("rc:Casey")
        page.locator("[data-who='all']").click()
        print("ok  claim + mine filter")

        # 4. someone else takes over, then unclaims
        page.locator("#role-chip").click()
        page.locator("#role-grid button", has_text="Devon").click()
        card(page, "Refried beans").get_by_role("button", name="take over").click()
        expect(card(page, "Refried beans").locator(".rc")).to_contain_text("Devon")
        card(page, "Refried beans").get_by_role("button", name="Unclaim").click()
        expect(card(page, "Refried beans").locator(".rc")).to_have_text("Unclaimed")
        print("ok  take over + unclaim")

        # 5. add a dish: validation first, then a valid two-step dish
        meal(page, "2026-12-25", "brunch").get_by_role("button", name="+ Add").click()
        dlg = page.locator("#item-dialog")
        expect(dlg).to_be_visible()
        expect(dlg.locator("select[name='serve_date']")).to_have_value("2026-12-25")
        expect(dlg.locator("select[name='meal']")).to_have_value("brunch")
        dlg.get_by_role("button", name="Save dish").click()
        expect(page.locator("#form-errors")).to_contain_text("Name is required")
        expect(page.locator("#form-errors")).to_contain_text("Choose a category")
        dlg.locator("input[name='name']").fill("Fruit salad")
        dlg.locator("select[name='category']").select_option("side")
        dlg.get_by_label("Fruit dish").check()
        row1 = dlg.locator(".step-row").nth(0)
        row1.locator("[data-k='date']").fill("2026-12-24")
        row1.locator("[data-k='time_of_day']").select_option("evening")
        row1.locator("[data-k='location']").select_option("Next door")
        row1.locator("[data-k='description']").fill("Chop fruit")
        dlg.get_by_role("button", name="+ Add another prep step").click()
        row2 = dlg.locator(".step-row").nth(1)
        row2.locator("[data-k='date']").fill("2026-12-25")
        row2.locator("[data-k='oven_minutes']").fill("15")
        dlg.get_by_role("button", name="Save dish").click()
        expect(page.locator("#form-errors")).to_contain_text("Prep step 2: give both oven time")
        page.screenshot(path=SHOTS / "03-form-errors.png")
        row2.locator("[data-k='oven_temp_f']").fill("400")
        row2.locator("[data-k='description']").fill("Warm the pastry")
        dlg.get_by_role("button", name="Save dish").click()
        expect(dlg).to_be_hidden()
        salad = card(page, "Fruit salad")
        expect(salad.locator(".rc")).to_contain_text("Devon")  # defaults to the person adding it
        expect(salad).to_contain_text("15 min @ 400°F")
        expect(meal(page, "2026-12-25", "brunch")).not_to_contain_text("no fruit")
        # it also appears in the 24th's prep list
        expect(page.locator("#day-2026-12-24 .meal.prep")).to_contain_text("Fruit salad")
        print("ok  add dish with validation")

        # 6. location filter
        page.locator("#filter-location").select_option("Next door")
        names = sorted(page.locator("article.card h5").all_inner_texts())
        assert names == ["Crescent rolls", "Fruit salad"], names
        page.locator("#filter-location").select_option("all")
        print("ok  location filter")

        # 7. prep schedule view with oven summary, filtered to one day
        page.locator("[data-view='schedule']").click()
        page.locator("#filter-day").select_option("2026-12-24")
        expect(page.locator("section.day")).to_have_count(1)
        expect(page.locator(".oven-summary")).to_contain_text("Main house")
        sched = page.locator(".step-item .step-main b").all_inner_texts()
        morning = sched[:sched.index("Tortillas") + 1]
        assert morning[-1] == "Tortillas" and {"Charcuterie board", "Chips and queso", "Pancakes"} <= set(morning), sched
        page.screenshot(path=SHOTS / "04-schedule.png", full_page=True)
        page.locator("#filter-day").select_option("all")
        page.locator("[data-view='menu']").click()
        print("ok  schedule view")

        # 8. edit then delete
        salad.locator("[data-action='edit-item']").click()
        dlg.locator("input[name='name']").fill("Winter fruit salad")
        dlg.get_by_role("button", name="Save dish").click()
        expect(card(page, "Winter fruit salad")).to_be_visible()
        # Devon (not Avery) has no Delete button, but can suggest removal
        card(page, "Winter fruit salad").locator("[data-action='edit-item']").click()
        expect(dlg.get_by_role("button", name="Delete")).to_be_hidden()
        dlg.get_by_role("button", name="Cancel").click()
        card(page, "Winter fruit salad").get_by_role("button", name="Suggest removal").click()
        page.locator("#removal-form input[name='reason']").fill("We have the mango salsa")
        page.locator("#removal-form").get_by_role("button", name="Suggest removal").click()
        flagged = card(page, "Winter fruit salad")
        expect(flagged).to_have_class(re.compile("flagged"))
        expect(flagged.locator(".removal")).to_contain_text("Devon suggests removing this")
        expect(flagged.locator(".removal")).to_contain_text("We have the mango salsa")
        expect(flagged.get_by_role("button", name="Remove")).to_have_count(0)
        expect(page.locator(".attention")).to_contain_text("suggested for removal")
        page.screenshot(path=SHOTS / "08-removal-suggested.png")
        flagged.get_by_role("button", name="Keep it").click()
        expect(card(page, "Winter fruit salad")).not_to_have_class(re.compile("flagged"))
        card(page, "Winter fruit salad").get_by_role("button", name="Suggest removal").click()
        page.locator("#removal-form").get_by_role("button", name="Suggest removal").click()
        # Avery removes it: asks for the admin passphrase once
        page.locator("#role-chip").click()
        page.locator("#role-grid button", has_text="Avery").click()
        card(page, "Winter fruit salad").get_by_role("button", name="Remove").click()
        expect(page.locator("#admin-dialog")).to_be_visible()
        page.locator("#admin-form input[name='password']").fill("nope")
        page.locator("#admin-form").get_by_role("button", name="Unlock").click()
        expect(page.locator("#admin-errors")).to_contain_text("didn't match")
        page.locator("#admin-form input[name='password']").fill("santa")
        page.locator("#admin-form").get_by_role("button", name="Unlock").click()
        expect(page.locator("article.card", has_text="Winter fruit salad")).to_have_count(0)
        page.locator("#history summary").click()
        expect(page.locator("#history-list li").first).to_contain_text("deleted Winter fruit salad")
        # unlocked now: deleting from the edit form needs no passphrase
        card(page, "Smoothies").locator("[data-action='edit-item']").click()
        dlg.get_by_role("button", name="Delete").click()
        expect(page.locator("article.card", has_text="Smoothies")).to_have_count(0)
        expect(page.locator("#admin-dialog")).to_be_hidden()
        page.locator("#role-chip").click()
        page.locator("#role-grid button", has_text="Devon").click()
        print("ok  edit + suggest removal + admin delete + history")

        # 8b. prep done: tick from the 22nd's prep list, see progress then Ready, survive an edit
        pancake_prep = page.locator("#day-2026-12-22 .step-item", has_text="Pancakes")
        pancake_prep.locator("[data-action='toggle-step']").click()
        expect(pancake_prep).to_have_class(re.compile("done"))
        expect(pancake_prep).to_contain_text("Done by Devon")
        pancakes = card(page, "Pancakes")
        expect(pancakes.locator(".chip.partial")).to_have_text("1/2 prep done")
        pancakes.locator("[data-action='toggle-step']").nth(1).click()
        expect(card(page, "Pancakes").locator(".chip.ready")).to_have_text("✓ Ready")
        card(page, "Pancakes").locator("[data-action='edit-item']").click()
        dlg.locator("textarea[name='notes']").fill("Rowan approved!")
        dlg.get_by_role("button", name="Save dish").click()
        expect(dlg).to_be_hidden()
        expect(card(page, "Pancakes").locator(".chip.ready")).to_be_visible()
        card(page, "Pancakes").scroll_into_view_if_needed()
        page.evaluate("window.scrollBy(0, -260)")
        page.screenshot(path=SHOTS / "08b-prep-done.png")
        card(page, "Pancakes").locator("[data-action='toggle-step']").first.click()
        expect(card(page, "Pancakes").locator(".chip.partial")).to_have_text("1/2 prep done")
        print("ok  prep done ticks")

        # 8b2. anyone can delete a prep step (here Devon), but not a dish's last one
        # cards show no per-step ✎/✕ (only prep rows and the dish's edit form do)
        expect(page.locator("article.card .step-tools")).to_have_count(0)
        page.locator("#day-2026-12-22 .step-item", has_text="Sourdough").locator("[data-action='delete-step']").click()
        expect(page.locator("#day-2026-12-22 .step-item", has_text="Sourdough")).to_have_count(0)
        expect(card(page, "Sourdough loaves (2 white)").locator(".card-steps li")).to_have_count(1)
        # its one remaining step (on the 24th, in the Prep schedule) has no ✕: a dish keeps at least one step
        page.locator("[data-view='schedule']").click()
        remaining = page.locator(".step-item", has_text="Sourdough loaves (2 white)")
        expect(remaining).to_have_count(1)
        expect(remaining.locator("[data-action='delete-step']")).to_have_count(0)
        expect(remaining.locator("[data-action='edit-step']")).to_have_count(1)
        page.locator("[data-view='menu']").click()
        print("ok  delete prep step")

        # 8b3. edit one prep step straight from the prep list: the dish form opens at that step
        page.locator("#day-2026-12-23 .step-item", has_text="Toffee").locator("[data-action='edit-step']").click()
        expect(dlg).to_be_visible()
        focused = dlg.locator(".step-row.focus")
        expect(focused).to_have_count(1)
        expect(focused.locator("[data-k='date']")).to_be_focused()
        expect(focused.locator("[data-k='description']")).to_have_value("Make toffee. Needs stove and counter space")
        focused.locator("[data-k='time_of_day']").select_option("evening")
        focused.locator("[data-k='location']").select_option("Next door")
        dlg.get_by_role("button", name="Save dish").click()
        expect(dlg).to_be_hidden()
        toffee_prep = page.locator("#day-2026-12-23 .step-item", has_text="Toffee")
        expect(toffee_prep).to_contain_text("evening")
        expect(toffee_prep).to_contain_text("Next door")
        print("ok  edit prep step")

        # 8c. summary view: a table per day, with the progress badge
        page.locator("[data-view='summary']").click()
        expect(page.locator("table.summary")).to_have_count(4)
        expect(page.locator("table.summary tr", has_text="Pancakes")).to_contain_text("1/2 prep done")
        expect(page.locator("table.summary tr", has_text="Charcuterie board")).to_contain_text("Unclaimed")
        page.screenshot(path=SHOTS / "08c-summary.png", full_page=True)
        page.locator("[data-view='menu']").click()
        print("ok  summary view")

        # 9. add a day
        page.get_by_role("button", name="+ Add another day").click()
        page.locator("#day-form input[name='label']").fill("Boxing Day")
        page.locator("#day-form").get_by_role("button", name="Add day").click()
        expect(page.locator("section.day")).to_have_count(5)
        expect(meal(page, "2026-12-26", "dinner")).to_contain_text("Nothing planned yet")
        print("ok  add day")

        # 10. view-only cannot change anything
        page.locator("#role-chip").click()
        page.get_by_role("button", name="Just looking (view-only)").click()
        expect(page.locator("#add-dish")).to_be_hidden()
        expect(page.locator("[data-action='claim']")).to_have_count(0)
        expect(page.locator("[data-action='edit-item']")).to_have_count(0)
        expect(page.locator("[data-who='mine']")).to_be_disabled()
        # ...but can still see what any one person is cooking
        page.locator("#filter-cook").select_option("rc:Gray")
        names = sorted(page.locator("article.card h5").all_inner_texts())
        assert names == ["Pralines", "Toffee"], names
        page.locator("[data-view='schedule']").click()
        expect(page.locator(".step-item")).to_have_count(2)
        page.locator("[data-view='menu']").click()
        page.locator("#filter-cook").select_option("unclaimed")
        expect(page.locator("article.card .rc:not(.none)")).to_have_count(0)
        page.locator("[data-who='all']").click()
        expect(page.locator("#filter-cook")).to_have_value("all")
        # legend chips filter by cook and toggle off again; cards carry the cook's colour
        page.locator(".legend-chip[data-cook='rc:Blake']").click()
        expect(page.locator("#filter-cook")).to_have_value("rc:Blake")
        expect(page.locator("article.card.claimed").first).to_have_attribute("style", "--pc:#f47230")
        page.screenshot(path=SHOTS / "10-legend-charlie.png")
        page.locator(".legend-chip[data-cook='rc:Blake']").click()
        expect(page.locator("#filter-cook")).to_have_value("all")
        print("ok  view-only + filter by cook")

        # 10b. sticky day heading: scrolled into the middle of a day, its heading sits just under the header
        page.locator("[data-view='menu']").click()
        page.evaluate("""() => { const d = document.querySelector('#day-2026-12-24');
                                window.scrollTo(0, d.getBoundingClientRect().top + window.scrollY + d.offsetHeight / 2); }""")
        page.wait_for_timeout(150)
        pinned = page.evaluate("""() => { const hb = document.querySelector('.site-header').getBoundingClientRect().bottom;
            const t = document.querySelector('#day-2026-12-24 .day-title').getBoundingClientRect();
            return [Math.round(t.top - hb), t.bottom < window.innerHeight / 3]; }""")
        assert abs(pinned[0]) <= 2 and pinned[1], f"day heading not pinned under the header: {pinned}"
        page.screenshot(path=SHOTS / "15-sticky-day.png")
        print("ok  sticky day heading")

        # 10c. activity log: only the admin's name shows the tab; it lists name picks and changes with devices
        expect(page.locator("#activity-tab")).to_be_hidden()
        page.locator("#role-chip").click()
        page.locator("#role-grid button", has_text="Avery").click()
        expect(page.locator("#activity-tab")).to_be_visible()
        page.locator("#activity-tab").click()
        expect(page.locator(".activity table.log").first).to_be_visible()
        log_text = page.locator(".activity").inner_text()
        for want in ("Picked name", "Unlocked admin", "Wrong admin passphrase", "Devices"):
            assert want in log_text, f"activity log missing {want!r}"
        expect(page.locator(".activity tbody tr").first).to_be_visible()
        page.screenshot(path=SHOTS / "16-activity.png", full_page=True)
        page.locator("#role-chip").click()
        page.locator("#role-grid button", has_text="Blake").click()
        expect(page.locator("#activity-tab")).to_be_hidden()
        expect(page.locator(".activity")).to_have_count(0)
        print("ok  activity log")

        # 11. phone layout
        phone = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
        mp = phone.new_page()
        mp.on("pageerror", lambda e: errors.append(str(e)))
        mp.goto(url + "/")
        mp.locator("#role-grid button", has_text="Avery").click()
        mp.wait_for_selector("section.day")
        mp.screenshot(path=SHOTS / "05-phone-top.png")
        mp.locator("#day-2026-12-25").scroll_into_view_if_needed()
        mp.screenshot(path=SHOTS / "06-phone-christmas.png")
        mp.evaluate("window.scrollBy(0, 300)")
        mp.wait_for_timeout(150)
        top = mp.evaluate("Math.round(document.querySelector('#day-2026-12-25 .day-title').getBoundingClientRect().top)")
        assert abs(top) <= 2, f"phone: day heading should pin to the top, is at {top}px"
        mp.screenshot(path=SHOTS / "06b-phone-sticky-day.png")
        overflow = mp.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 0, f"phone layout scrolls sideways by {overflow}px"
        mp.locator("[data-action='edit-item']").first.click()
        mp.screenshot(path=SHOTS / "07-phone-form.png")
        print("ok  phone layout")

        browser.close()
    srv.shutdown()
    if errors:
        print("Browser errors:\n  " + "\n  ".join(errors))
        sys.exit(1)
    print(f"\nAll e2e checks passed. Screenshots in {SHOTS}")


if __name__ == "__main__":
    main()
