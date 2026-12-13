"""Vocabularies shared by the server, the gap checker and the frontend (served at /api/config).

Generic ones (meals, categories, times, tags) are fixed here. Family-specific ones (people, admin, houses,
allergens, title, household info) come from a family config: app/family.json (not committed) or the copy
saved in the database, applied at startup with apply_family(). app/family.example.json shows the format.
"""

MEALS = [
    {"id": "brunch", "label": "Brunch / grazing"},
    {"id": "dinner", "label": "Dinner"},
]
CATEGORIES = [
    {"id": "main", "label": "Mains"},
    {"id": "side", "label": "Sides"},
    {"id": "snack", "label": "Snacks & apps"},
    {"id": "drink", "label": "Drinks"},
    {"id": "dessert", "label": "Desserts"},
]
TIMES_OF_DAY = ["anytime", "morning", "midday", "afternoon", "evening"]
TAGS = ["fruit", "vegetable"]

MEAL_IDS = [m["id"] for m in MEALS]
CATEGORY_IDS = [c["id"] for c in CATEGORIES]

# Hours of oven time at one location on one day before the gap checker mentions it.
OVEN_BUSY_MINUTES = 240

# Cook colours, assigned in people order unless the family config gives one: a validated categorical
# palette plus cyan as a 9th slot. Colour is only a scanning aid; the name is always shown next to it.
PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647", "#0aa3c2"]
OVERFLOW_COLOR = "#8a8f8c"  # past nine cooks: neutral grey rather than an invented hue

# ---- family-specific values, set by apply_family() ----
TITLE = "Holiday meal plan"
SUBTITLE = ""
PEOPLE: list = []
PERSON_COLORS: dict = {}
ADMIN_PERSON = ""
LOCATIONS: list = []
ALLERGENS: list = []
ALLERGEN_IDS: list = []
HOUSEHOLD: dict = {}


class FamilyConfigError(ValueError):
    pass


def validate_family(f):
    """Raise FamilyConfigError unless f is a usable family config; return it normalised."""
    if not isinstance(f, dict):
        raise FamilyConfigError("family config must be a JSON object")
    people = f.get("people")
    if not isinstance(people, list) or not people or not all(isinstance(p, str) and p.strip() for p in people):
        raise FamilyConfigError("'people' must be a non-empty list of names")
    if len(set(people)) != len(people):
        raise FamilyConfigError("'people' has duplicate names")
    if "view-only" in people:
        raise FamilyConfigError("'view-only' is reserved")
    if f.get("admin") not in people:
        raise FamilyConfigError("'admin' must be one of 'people'")
    locations = f.get("locations")
    if not isinstance(locations, list) or not locations or not all(isinstance(x, str) and x.strip() for x in locations):
        raise FamilyConfigError("'locations' must be a non-empty list")
    allergens = f.get("allergens", [])
    if not isinstance(allergens, list) or not all(isinstance(a, dict) and a.get("id") and a.get("label") for a in allergens):
        raise FamilyConfigError("'allergens' must be a list of {id, label}")
    if len({a["id"] for a in allergens}) != len(allergens):
        raise FamilyConfigError("'allergens' has duplicate ids")
    colors = f.get("colors", {})
    if not isinstance(colors, dict) or any(k not in people for k in colors):
        raise FamilyConfigError("'colors' must map names from 'people' to colours")
    return f


def apply_family(f):
    """Make a validated family config the active one."""
    global TITLE, SUBTITLE, PEOPLE, PERSON_COLORS, ADMIN_PERSON, LOCATIONS, ALLERGENS, ALLERGEN_IDS, HOUSEHOLD
    f = validate_family(f)
    TITLE = f.get("title") or "Holiday meal plan"
    SUBTITLE = f.get("subtitle") or ""
    PEOPLE = list(f["people"])
    colors = f.get("colors", {})
    PERSON_COLORS = {p: colors.get(p) or (PALETTE[i] if i < len(PALETTE) else OVERFLOW_COLOR) for i, p in enumerate(PEOPLE)}
    ADMIN_PERSON = f["admin"]
    LOCATIONS = list(f["locations"])
    ALLERGENS = [{"id": a["id"], "label": a["label"]} for a in f.get("allergens", [])]
    ALLERGEN_IDS = [a["id"] for a in ALLERGENS]
    HOUSEHOLD = f.get("household") or {}


def as_dict():
    return {
        "title": TITLE,
        "subtitle": SUBTITLE,
        "people": PEOPLE,
        "adminPerson": ADMIN_PERSON,
        "personColors": PERSON_COLORS,
        "locations": LOCATIONS,
        "meals": MEALS,
        "categories": CATEGORIES,
        "timesOfDay": TIMES_OF_DAY,
        "tags": TAGS,
        "allergens": ALLERGENS,
    }
