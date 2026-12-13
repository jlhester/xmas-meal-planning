# Christmas 2026 meal planner: spec

Source: the family's planning note (its "Spec" section at the
bottom, plus the day-by-day tables, which become the seed data).

## Goal

A small shared website where the family can see what is being cooked for each meal from 22 to 25 December,
who is responsible for each dish, and what needs to be prepped when and where. Anyone can sign up to
cook a dish or add one, and the site points out meals that are missing something.

## Users and roles

- On first visit a person picks who they are: one of the family members listed in the family config, or
  **view-only**. The choice is remembered in the browser (localStorage) and can be
  changed at any time from the header. There are no accounts or per-person passwords: this is a
  family-trust tool.
- **view-only** can see and filter everything but cannot change anything. The server enforces this:
  every write must carry a valid person name.
- Optional site-wide passphrase (`SITE_PASSWORD`) for when the site is reachable from the internet.

## Data model

**Day**: date (ISO), label (for example "Christmas Eve"). Seeded with 2026-12-22 to 2026-12-25. More
days can be added from the site.

**Food item**
| field | required | notes |
|---|---|---|
| name | yes | |
| serve date | yes | must be one of the days |
| meal | yes | `brunch` (brunch/grazing) or `dinner` |
| category | yes | `main`, `side`, `snack` (apps and grazing), `drink`, `dessert` |
| responsible cook (RC) | no | one of the people; empty = unclaimed |
| recipe link | no | http(s) URL |
| notes | no | free text; URLs are made clickable |
| tags | no | `fruit`, `vegetable`: used by the gap checker |
| allergen flags | no | ids from the family config's allergen list |
| prep steps | at least 1 | see below |

**Prep step** (one item can have several, for example sourdough: start the dough on the 22nd, bake on the 24th)
| field | required | notes |
|---|---|---|
| date | yes | on or before the serve date |
| time of day | yes | `anytime`, `morning`, `midday`, `afternoon`, `evening` |
| location | yes | one of the houses in the family config |
| description | no | for example "Make buttercream" |
| oven minutes, oven °F | no | both or neither for new entries |

**History**: who did what and when (add, edit, claim, unclaim, delete), shown as "Recent changes".

## Pages and behaviour

### Day view (default)
For each day, three sections:
1. **Prep**: prep steps scheduled that day for a *later* meal: either a later day, or that day's dinner
   when the step is in the morning or midday. An item with significant prep therefore appears twice:
   under Prep on the prep day and under its meal.
2. **Brunch / grazing**
3. **Dinner**

Within each meal, items are grouped as Mains, Sides, Snacks, Drinks, Desserts. Each item card shows its
name, RC (or an "Unclaimed" badge), prep date(s) and location(s), oven time and temperature, recipe link,
notes, and allergen flags.

### Summary view
One compact table per day, like the tables in the original note: Dish, Type, Cook, Prep (date, time,
house), Oven, grouped by meal with eating-out and missing-item notes on the meal's header row. Rows carry
the cook's colour, Claim buttons, removal flags and prep progress; a dish name opens its edit form. On
phones each row stacks (dish and cook, then type, prep, oven).

The Menu view packs categories side by side on wide screens, each sized by its dish count, so a meal
with one or two dishes per category doesn't use a row per category.

### Prep done
Each prep-step row (Prep sections, Prep schedule; not dish cards) also has a ✎ that opens its dish's edit form scrolled to that step, highlighted, with the
cursor in its date, so one step can be changed from any prep list. Anyone signed in can delete a single prep step with its ✕ on the prep-step row (Prep sections, Prep
schedule; not on dish cards) or in the dish's edit form,
after a confirmation; it is logged. A dish must keep at least one step, so the last one has no ✕ and the
server refuses it. Deleting whole dishes stays admin-only.

Every prep step has a checkbox (in Prep sections, the Prep schedule, and on dish cards). Anyone signed in
can tick or untick it; it records who and when, and is logged. A dish shows "✓ Ready" when all its steps
are ticked, or "1/3 prep done" when some are. Editing a dish keeps its ticks (the form sends step ids).

### Prep schedule view
Every prep step in date and time order, grouped by day. Each day shows an oven summary per location (total
oven minutes and the temperatures needed).

### Filters (apply to both views)
- **Mine**: only items where I am the RC
- **Unclaimed**: only items with no RC
- **Cook**: only items a chosen person is RC for (anyone can use this, including view-only)
- **Location**: all houses or one (applies to prep steps)
- **Day**: all days or one day

### Claiming
- Signed-in people see **Claim** on unclaimed items and **Unclaim** on their own.
- Claiming an item someone else holds asks "Take over from X?" first.
- Concurrent edits: the server rejects a plain claim if someone else claimed the item in the meantime;
  the page then refreshes and shows who has it.

### Adding and editing
- An **Add dish** button on each meal (pre-filled day and meal) and in the header.
- The form validates every required field, both in the browser and on the server.
- Any person can edit any item, using the Edit button on each card.
- **Suggest removal**: any person can flag a dish for removal with an optional reason. The card is struck
  through with "X suggests removing this", the dish shows up under Needs attention, and anyone can
  **Keep it** to clear the flag. Flagged dishes still count toward the meal until they are deleted.
- **Only the admin deletes**: the Delete and Remove buttons appear only for the admin named in the family
  config, and the server also requires an admin cookie obtained with `ADMIN_PASSWORD` (asked once per device),
  since anyone can pick the admin's name.
  Deleting asks for confirmation. Everything is recorded in the history.

### Gap checker ("Needs attention")
Shown at the top as a summary and inline on each meal:
- **Missing component** (warning): brunch with no main, no drink or no fruit; dinner with no main, no
  side, no vegetable or no drink; empty meal on a day that has guests.
- **Info**: dinner with no dessert; unclaimed items; oven time without a temperature; an oven over 4
  hours on one day at one location; an item flagged for a household allergen.

### Eating out
Any brunch or dinner can be marked **eating out** (optional restaurant, time and notes). That meal shows a
banner instead of "Nothing planned yet" and skips the missing-component checks (main, side, vegetable,
drink, fruit, dessert). Dishes can still be added to it. "Cook at home instead" switches it back. Changes
are logged in the history. Seeded on for both meals on the 22nd and 23rd.

### Family config (not committed)
Everything that identifies the family lives outside git: `app/family.json` (title, people, admin, houses,
allergen list, household info) and `app/seed.json` (the starting menu). On first start the family config is
saved into the database, which then remains the source when the file is absent (for example a deploy built
from git); a present file always wins. The repo carries fictional `family.example.json` and
`seed.example.json`, which the tests use. With `REQUIRE_FAMILY=1` (production) the server refuses to start on
the example data.

### Household info panel
Headcount, arrivals and the allergy and avoid list from the note (read-only, set in the seed).

### Non-functional
- Works on phones first (most people will use their phone in the kitchen), and prints cleanly.
- Refreshes itself every 30 s while the tab is visible, so claims by others show up.
- Zero runtime dependencies: Python 3.11+ standard library and SQLite. One process, one DB file.
- Can be served at a subdomain root (`christmas2026.example.io/`) or under a path prefix
  (`example.com/christmas2026/`) through `BASE_PATH`; all frontend URLs are relative.
- Data lives in one SQLite file (`DB_PATH`), in WAL mode, which is easy to back up with restic.

## Checkpoints

| # | Checkpoint | Done when | Status (2026-12-13) |
|---|---|---|---|
| 0 | Spec | This file | ✅ |
| 1 | Data layer + seed + JSON API | `tests/test_api.py` passes: seed loads, CRUD, validation, claim conflict, view-only rejected | ✅ |
| 2 | Gap checker | unit tests cover each rule against the seed data | ✅ |
| 3 | Read-only UI: days, meals, categories, warnings | page renders the seed and screenshots look right on desktop and phone | ✅ |
| 4 | Roles, claiming, filters | e2e: choose a role, claim, unclaim, take over, filter Mine/Unclaimed/location | ✅ |
| 5 | Add, edit, delete form | e2e: add a dish with two prep steps, validation errors shown, edit, delete | ✅ |
| 6 | Prep schedule view, oven summary, history, household panel | e2e + screenshots | ✅ |
| 7 | Deploy: BASE_PATH, SITE_PASSWORD, Dockerfile, compose snippet, hosting docs | tests for prefix and password; container builds and serves | ✅ |
