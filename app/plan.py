"""Derived views of the plan: which steps count as advance prep, and the gap checker."""

from collections import defaultdict

import config

EARLY = {"morning", "midday"}


def is_advance_step(item, step):
    """A step goes in a day's Prep section when it is for a later meal: a later day, or that day's
    dinner when the step happens in the morning or midday."""
    if step["date"] < item["serve_date"]:
        return True
    return item["meal"] == "dinner" and step["time_of_day"] in EARLY


def annotate(items):
    for item in items:
        for step in item["steps"]:
            step["advance"] = is_advance_step(item, step)
    return items


def _w(level, kind, message, day=None, meal=None, item_id=None):
    return {"level": level, "kind": kind, "message": message, "day": day, "meal": meal, "item_id": item_id}


def check(days, items, meal_info=()):
    """Return a list of warnings ("warning" = a meal is missing something, "info" = worth a look).
    Meals marked as eating out at a restaurant skip the missing-component checks."""
    out = []
    eating_out = {(m["date"], m["meal"]) for m in meal_info if m.get("restaurant")}
    by_meal = defaultdict(list)
    for item in items:
        by_meal[(item["serve_date"], item["meal"])].append(item)
    meal_label = {m["id"]: m["label"] for m in config.MEALS}

    for day in days:
        d = day["date"]
        for meal in config.MEAL_IDS:
            meal_items = by_meal[(d, meal)]
            label = meal_label[meal]
            if (d, meal) in eating_out:
                continue
            if not meal_items:
                out.append(_w("warning", "empty-meal", f"No {label.lower()} planned yet", d, meal))
                continue
            cats = {i["category"] for i in meal_items}
            tags = {t for i in meal_items for t in i["tags"]}

            def need(cond, kind, msg, level="warning"):
                if not cond:
                    out.append(_w(level, kind, msg, d, meal))

            need("main" in cats, "no-main", f"{label}: no main dish")
            need("drink" in cats, "no-drink", f"{label}: no drinks")
            if meal == "brunch":
                need("fruit" in tags, "no-fruit", f"{label}: no fruit dish")
            else:
                need("side" in cats, "no-side", f"{label}: no sides")
                need("vegetable" in tags, "no-vegetable", f"{label}: no vegetable dish")
                need("dessert" in cats, "no-dessert", f"{label}: no dessert", level="info")

    oven = defaultdict(int)
    for item in items:
        if not item["rc"]:
            out.append(_w("info", "unclaimed", f"{item['name']} has no responsible cook", item["serve_date"], item["meal"], item["id"]))
        if item["allergens"]:
            names = {a["id"]: a["label"] for a in config.ALLERGENS}
            # .get: a dish may still carry an allergen the family config no longer lists
            flagged = ", ".join(names.get(a, a) for a in item["allergens"])
            out.append(_w("info", "allergen", f"{item['name']} is flagged for: {flagged}", item["serve_date"], item["meal"], item["id"]))
        if item.get("removal_by"):
            why = f": {item['removal_reason']}" if item.get("removal_reason") else ""
            out.append(_w("info", "removal", f"{item['removal_by']} suggests removing {item['name']}{why}", item["serve_date"], item["meal"], item["id"]))
        for step in item["steps"]:
            if step["oven_minutes"] and not step["oven_temp_f"]:
                out.append(_w("info", "oven-temp", f"{item['name']}: oven time set but no temperature", item["serve_date"], item["meal"], item["id"]))
            if step["oven_minutes"]:
                oven[(step["date"], step["location"])] += step["oven_minutes"]

    for (d, loc), minutes in sorted(oven.items()):
        if minutes > config.OVEN_BUSY_MINUTES:
            out.append(_w("info", "oven-busy", f"Oven at {loc} has {minutes / 60:.1f} hours of baking on {d}: plan the order", d))
    return out
