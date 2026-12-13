/* Christmas 2026 meal planner: frontend. No build step, no dependencies. */
"use strict";

const LS = {
  role: "xmas2026.role",
  filters: "xmas2026.filters",
};
const REFRESH_MS = 30000;

const state = {
  data: null,             // /api/plan payload
  role: localStorage.getItem(LS.role) || "",
  filters: Object.assign({ view: "menu", who: "all", location: "all", day: "all" },
    JSON.parse(localStorage.getItem(LS.filters) || "{}")),
  editing: null,          // item id being edited, or null when adding
  activity: null,         // /api/activity payload (admin only)
  activityAt: 0,          // when it was last fetched
  activityError: "",
};

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

/* ---------- helpers ---------- */

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/** Escape text, then turn http(s) URLs into links. */
function linkify(s) {
  return esc(s).replace(/https?:\/\/[^\s<]+[^\s<.,;:!?)'"]/g, (url) => {
    let label = url;
    try { label = new URL(url.replace(/&amp;/g, "&")).hostname.replace(/^www\./, ""); } catch { /* keep url */ }
    return `<a href="${url}" target="_blank" rel="noopener">${esc(label)}</a>`;
  });
}

function dateObj(iso) { return new Date(iso + "T12:00:00"); }
function fmtDay(iso, long = false) {
  return dateObj(iso).toLocaleDateString("en-US", long
    ? { weekday: "long", month: "long", day: "numeric" }
    : { weekday: "short", month: "short", day: "numeric" });
}
function fmtOven(step) {
  if (!step.oven_minutes) return "";
  const m = step.oven_minutes;
  const dur = m >= 60 ? `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ""}` : `${m} min`;
  const temp = step.oven_temp_f ? `${step.oven_temp_f}°F` : `<span class="missing" title="Oven temperature not set yet">°F?</span>`;
  return `<span class="oven" title="Oven time">♨ ${dur} @ ${temp}</span>`;
}

const cfg = () => state.data.config;
const label = (list, id) => (list.find((x) => x.id === id) || {}).label || id;
const mealLabel = (id) => label(cfg().meals, id);
const isPerson = () => cfg().people.includes(state.role);
const isAdminPerson = () => state.role === cfg().adminPerson;
/** style attribute that sets --pc to a cook's colour (empty for unclaimed). */
const pc = (name) => (name && cfg().personColors[name] ? ` style="--pc:${cfg().personColors[name]}"` : "");
function rcChip(name) {
  if (!name) return `<span class="rc none">Unclaimed</span>`;
  const me = name === state.role;
  return `<span class="rc${me ? " me" : ""}"${pc(name)} title="Responsible cook">${esc(name)}${me ? " (you)" : ""}</span>`;
}
const TIME_ORDER = ["morning", "midday", "anytime", "afternoon", "evening"];

function toast(msg, isError = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.toggle("error", isError);
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, isError ? 6000 : 3000);
}

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json", "X-Person": encodeURIComponent(state.role || "") },
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "same-origin",
  });
  if (res.status === 401) { location.href = "login"; throw new Error("Sign in first"); }
  const payload = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error((payload.errors || [res.statusText]).join("\n"));
    err.status = res.status;
    err.errors = payload.errors || [res.statusText];
    throw err;
  }
  return payload;
}

async function load() {
  try {
    state.data = await api("GET", "api/plan");
    render();
  } catch (e) {
    if (!state.data) $("#main").innerHTML = `<p class="error-box">Couldn't load the plan: ${esc(e.message)}</p>`;
  }
}

/* ---------- filtering ---------- */

function itemMatches(item) {
  const f = state.filters;
  if (f.who === "mine" && item.rc !== state.role) return false;
  if (f.who === "unclaimed" && item.rc) return false;
  if (f.who.startsWith("rc:") && item.rc !== f.who.slice(3)) return false;
  if (f.location !== "all" && !item.steps.some((s) => s.location === f.location)) return false;
  return true;
}
function stepMatches(item, step) {
  return itemMatches(item) && (state.filters.location === "all" || step.location === state.filters.location);
}
function visibleDays() {
  const days = state.data.days;
  return state.filters.day === "all" ? days : days.filter((d) => d.date === state.filters.day);
}
function filtersActive() {
  const f = state.filters;
  return f.who !== "all" || f.location !== "all";
}

/* ---------- rendering ---------- */

function render() {
  renderHeader();
  const main = $("#main");
  const html = [renderAttention(), renderHousehold(), renderLegend()];
  const view = state.filters.view === "activity" && !isAdminPerson() ? "menu" : state.filters.view;
  if (view === "activity") {
    main.innerHTML = renderActivity();
    renderHistory();
    refreshActivity();
    return;
  }
  html.push(view === "schedule" ? renderSchedule() : view === "summary" ? renderSummary() : renderMenu());
  main.innerHTML = html.join("");
  renderHistory();
}

function renderHeader() {
  $("#site-title").textContent = cfg().title;
  $("#site-subtitle").textContent = cfg().subtitle;
  document.title = cfg().subtitle ? `${cfg().title} · ${cfg().subtitle}` : cfg().title;
  const chip = $("#role-chip");
  chip.innerHTML = isPerson()
    ? `<span class="avatar"${pc(state.role)}>${esc(state.role[0])}</span> Cooking as <b>${esc(state.role)}</b>`
    : `<span class="avatar">👀</span> View-only <span class="muted">· change</span>`;
  $("#add-dish").hidden = !isPerson();
  $("#activity-tab").hidden = !isAdminPerson();
  const shownView = state.filters.view === "activity" && !isAdminPerson() ? "menu" : state.filters.view;
  $$("[data-view]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.view === shownView)));
  $$("[data-who]").forEach((b) => {
    const who = state.filters.who;
    const pressed = b.dataset.who === who || (b.dataset.who === "mine" && isPerson() && who === `rc:${state.role}`);
    b.setAttribute("aria-pressed", String(pressed));
    if (b.dataset.who === "mine") b.disabled = !isPerson();
  });
  const cook = $("#filter-cook");
  cook.innerHTML = `<option value="all">Anyone</option><option value="unclaimed">Nobody yet</option>`
    + cfg().people.map((p) => `<option value="rc:${esc(p)}">${esc(p)}${p === state.role ? " (me)" : ""}</option>`).join("");
  cook.value = state.filters.who === "mine" ? `rc:${state.role}` : state.filters.who;
  if (cook.selectedIndex < 0) cook.value = "all";
  const loc = $("#filter-location");
  loc.innerHTML = `<option value="all">All locations</option>` + cfg().locations.map((l) => `<option>${esc(l)}</option>`).join("");
  loc.value = state.filters.location;
  const day = $("#filter-day");
  day.innerHTML = `<option value="all">All days</option>` + state.data.days.map((d) => `<option value="${d.date}">${esc(fmtDay(d.date))}</option>`).join("");
  day.value = state.data.days.some((d) => d.date === state.filters.day) ? state.filters.day : "all";
}

function renderAttention() {
  const ws = state.data.warnings;
  const gaps = ws.filter((w) => w.level === "warning" || w.kind === "no-dessert");
  const groups = [
    ["unclaimed", "dishes have no responsible cook"],
    ["allergen", "dishes are flagged for a household allergy"],
    ["oven-temp", "oven steps are missing a temperature"],
    ["oven-busy", "busy-oven days"],
    ["removal", "dishes are suggested for removal"],
  ];
  const byDay = {};
  for (const w of gaps) (byDay[w.day] ||= []).push(w);
  const gapHtml = Object.keys(byDay).sort().map((d) => `
      <li><b>${esc(fmtDay(d))}</b>: ${byDay[d].map((w) => `<span class="gap ${w.level}">${esc(w.message)}</span>`).join(" ")}</li>`).join("");
  const infoHtml = groups.map(([kind, text]) => {
    const list = ws.filter((w) => w.kind === kind);
    if (!list.length) return "";
    return `<details class="info-group"><summary><b>${list.length}</b> ${text}</summary><ul>${list.map((w) => `<li>${w.day && kind !== "oven-busy" ? `<span class="muted">${esc(fmtDay(w.day))} ${esc(w.meal ? mealLabel(w.meal).toLowerCase() : "")}:</span> ` : ""}${esc(w.message)}</li>`).join("")}</ul></details>`;
  }).join("");
  const warnCount = ws.filter((w) => w.level === "warning").length;
  return `
    <section class="attention" aria-labelledby="att-title">
      <details ${warnCount ? "open" : ""}>
        <summary><h2 id="att-title">Needs attention <span class="count">${warnCount} missing piece${warnCount === 1 ? "" : "s"}</span></h2></summary>
        ${gapHtml ? `<ul class="gap-list">${gapHtml}</ul>` : `<p class="muted">Every meal has a main, sides, drinks and fruit or veg. 🎉</p>`}
        <div class="info-groups">${infoHtml}</div>
      </details>
    </section>`;
}

function renderHousehold() {
  const h = (state.data.settings || {}).household;
  if (!h) return "";
  return `
    <details class="household">
      <summary>Household, arrivals and allergies</summary>
      <div class="household-grid">
        <div><h3>Who's here</h3><p>${esc(h.headcount)}. ${esc(h.host)}.</p><ul>${(h.arrivals || []).map((a) => `<li>${esc(a)}</li>`).join("")}</ul></div>
        <div><h3>Allergies</h3><ul class="allergy-list">${(h.allergies || []).map((a) => `<li>${esc(a)}</li>`).join("")}</ul></div>
        <div><h3>Avoid</h3><ul>${(h.avoid || []).map((a) => `<li>${esc(a)}</li>`).join("")}</ul>${h.allergyNote ? `<p class="muted">${esc(h.allergyNote)}</p>` : ""}</div>
      </div>
    </details>`;
}

function renderLegend() {
  const counts = {};
  for (const i of state.data.items) counts[i.rc || ""] = (counts[i.rc || ""] || 0) + 1;
  const who = state.filters.who === "mine" ? `rc:${state.role}` : state.filters.who;
  const chip = (value, name, text, n) => `
    <button type="button" class="legend-chip${n ? "" : " zero"}" data-cook="${esc(value)}" aria-pressed="${who === value}"${pc(name)}>
      <span class="dot${name ? "" : " none"}"></span>${esc(text)} <span class="n">${n}</span></button>`;
  return `
    <section class="legend" aria-label="Who's cooking: tap a name to filter">
      <h2>Who's cooking</h2>
      <div class="legend-chips">
        ${cfg().people.map((p) => chip(`rc:${p}`, p, p, counts[p] || 0)).join("")}
        ${chip("unclaimed", null, "Unclaimed", counts[""] || 0)}
      </div>
    </section>`;
}

function renderMenu() {
  const items = state.data.items;
  const days = visibleDays();
  const out = days.map((day) => {
    const prep = [];
    for (const item of items) for (const s of item.steps) if (s.date === day.date && s.advance && stepMatches(item, s)) prep.push([item, s]);
    const meals = cfg().meals.map((m) => renderMeal(day, m, items.filter((i) => i.serve_date === day.date && i.meal === m.id)));
    return `
      <section class="day" id="day-${day.date}">
        <h2 class="day-title">${esc(fmtDay(day.date, true))}${day.label ? ` <span class="day-label">${esc(day.label)}</span>` : ""}</h2>
        <div class="meal prep">
          <h3>Prep <span class="muted">for later meals</span></h3>
          ${prep.length ? `<ul class="step-list">${sortSteps(prep).map(([i, s]) => renderStepRow(i, s)).join("")}</ul>`
            : `<p class="empty">${filtersActive() ? "No prep matches the filters." : "No advance prep today."}</p>`}
        </div>
        ${meals.join("")}
      </section>`;
  });
  if (state.filters.day === "all" && isPerson()) out.push(`<p class="add-day"><button class="btn ghost" data-action="add-day" type="button">+ Add another day</button></p>`);
  return out.join("");
}

function renderMeal(day, meal, mealItems) {
  const gaps = state.data.warnings.filter((w) => w.day === day.date && w.meal === meal.id && (w.level === "warning" || w.kind === "no-dessert"));
  const shown = mealItems.filter(itemMatches);
  const out = (state.data.mealInfo || []).find((m) => m.date === day.date && m.meal === meal.id);
  const banner = out ? `
      <div class="eating-out">
        <span class="eo-icon" aria-hidden="true">🍽</span>
        <div><b>Eating out${out.place ? `: ${esc(out.place)}` : ""}</b>${out.place ? "" : ` <span class="muted">· restaurant not picked yet</span>`}${out.time ? ` <span class="muted">· ${esc(out.time)}</span>` : ""}
          ${out.notes ? `<div class="eo-notes">${linkify(out.notes)}</div>` : ""}
          <div class="eo-hint">No cooking needed, so this meal skips the main / drinks / fruit checks.</div></div>
      </div>` : "";
  const groups = cfg().categories.map((c) => {
    const list = shown.filter((i) => i.category === c.id);
    if (!list.length) return "";
    // Width grows with the dish count, so small categories share a row on wide screens.
    return `<div class="cat" style="--n:${list.length}"><h4>${esc(c.label)}</h4><div class="cards">${list.map(renderCard).join("")}</div></div>`;
  }).join("");
  return `
    <div class="meal${out ? " out" : ""}" data-meal="${meal.id}">
      <div class="meal-head">
        <h3>${esc(meal.label)}</h3>
        ${isPerson() ? `<span class="meal-actions">
          <button class="btn ghost small" type="button" data-action="eating-out" data-day="${day.date}" data-meal="${meal.id}">${out ? "Edit restaurant" : "🍽 Eating out"}</button>
          <button class="btn ghost small" type="button" data-action="add-item" data-day="${day.date}" data-meal="${meal.id}">+ Add</button></span>` : ""}
      </div>
      ${banner}
      ${gaps.length ? `<p class="gaps">${gaps.map((w) => `<span class="gap ${w.level}">⚠ ${esc(w.message.replace(/^[^:]+: /, ""))}</span>`).join("")}</p>` : ""}
      ${groups ? `<div class="cats">${groups}</div>` : (out && !mealItems.length ? "" : `<p class="empty">${mealItems.length ? "Nothing here matches the filters." : "Nothing planned yet."}</p>`)}
    </div>`;
}

/* ---------- summary view: one compact table per day, like the original planning note ---------- */

/** Singular category name: "Mains" -> "Main", "Snacks & apps" -> "Snack & apps". */
const catLabel = (id) => label(cfg().categories, id).replace(/s( & apps)?$/, "$1");

function renderSummary() {
  const catOrder = (id) => cfg().categories.findIndex((c) => c.id === id);
  return visibleDays().map((day) => {
    const rows = cfg().meals.map((meal) => {
      const out = (state.data.mealInfo || []).find((m) => m.date === day.date && m.meal === meal.id);
      const all = state.data.items.filter((i) => i.serve_date === day.date && i.meal === meal.id);
      const items = all.filter(itemMatches).sort((a, b) => catOrder(a.category) - catOrder(b.category) || a.name.localeCompare(b.name));
      const gaps = state.data.warnings.filter((w) => w.day === day.date && w.meal === meal.id && (w.level === "warning" || w.kind === "no-dessert"));
      const head = `
        <tr class="meal-row"><th colspan="5">
          <span>${esc(meal.label)}</span>
          ${out ? `<span class="eo-inline">🍽 Eating out${out.place ? `: ${esc(out.place)}` : ""}${out.time ? ` · ${esc(out.time)}` : ""}</span>` : ""}
          ${gaps.map((w) => `<span class="gap ${w.level}">⚠ ${esc(w.message.replace(/^[^:]+: /, ""))}</span>`).join(" ")}
          ${isPerson() ? `<button class="btn link add-inline" type="button" data-action="add-item" data-day="${day.date}" data-meal="${meal.id}">+ add</button>` : ""}
        </th></tr>`;
      if (!items.length) {
        const msg = out && !all.length ? "" : all.length ? "Nothing here matches the filters." : "Nothing planned yet.";
        return head + (msg ? `<tr><td colspan="5" class="empty">${msg}</td></tr>` : "");
      }
      return head + items.map(renderSummaryRow).join("");
    }).join("");
    return `
      <section class="day">
        <h2 class="day-title">${esc(fmtDay(day.date, true))}${day.label ? ` <span class="day-label">${esc(day.label)}</span>` : ""}</h2>
        <div class="table-wrap"><table class="summary">
          <thead><tr><th>Dish</th><th>Type</th><th>Cook</th><th>Prep</th><th>Oven</th></tr></thead>
          <tbody>${rows}</tbody>
        </table></div>
      </section>`;
  }).join("") || `<p class="empty big">No days match the filters.</p>`;
}

function renderSummaryRow(item) {
  const name = isPerson()
    ? `<button class="btn link dish-link" type="button" data-action="edit-item" data-id="${item.id}" title="Edit">${esc(item.name)}</button>`
    : esc(item.name);
  const allergens = item.allergens.map((a) => `<span class="chip allergen" title="Allergen flag">${esc(label(cfg().allergens, a))}</span>`).join(" ");
  const prep = item.steps.map((s) => `${s.done_by ? `<span class="done-mark" title="Done by ${esc(s.done_by)}">✓</span> ` : ""}${esc(fmtDay(s.date))}${s.time_of_day !== "anytime" ? ` ${esc(s.time_of_day)}` : ""} <span class="loc">${esc(s.location)}</span>`).join("<br>");
  const oven = item.steps.filter((s) => s.oven_minutes).map(fmtOven).join("<br>");
  const claim = !item.rc && isPerson() ? ` <button class="btn tiny primary" type="button" data-action="claim" data-id="${item.id}">Claim</button>` : "";
  return `
    <tr class="${item.removal_by ? "flagged" : ""}${item.rc ? "" : " unclaimed"}"${pc(item.rc)}>
      <td class="dish">${name}${item.recipe_url ? ` <a class="recipe" href="${esc(item.recipe_url)}" target="_blank" rel="noopener">recipe ↗</a>` : ""}
        ${item.removal_by ? `<span class="chip flag" title="${esc(item.removal_reason || "")}">⚑ ${esc(item.removal_by)} suggests removing</span>` : ""}
        ${readiness(item)}
        ${allergens ? `<div class="chips">${allergens}</div>` : ""}</td>
      <td class="type">${esc(catLabel(item.category))}</td>
      <td class="cook">${rcChip(item.rc)}${claim}</td>
      <td class="prep">${prep}</td>
      <td class="oven-cell">${oven}</td>
    </tr>`;
}

function renderCard(item) {
  const me = state.role;
  let claim = "";
  if (item.rc) {
    claim = rcChip(item.rc);
    if (isPerson()) {
      claim += item.rc === me
        ? `<button class="btn link" type="button" data-action="unclaim" data-id="${item.id}">unclaim</button>`
        : `<button class="btn link" type="button" data-action="claim" data-id="${item.id}" data-holder="${esc(item.rc)}">take over</button>`;
    }
  } else {
    claim = rcChip(null);
    if (isPerson()) claim += `<button class="btn tiny primary" type="button" data-action="claim" data-id="${item.id}">Claim</button>`;
  }
  const steps = item.steps.map((s) => `
    <li class="${s.done_by ? "done" : ""}">${tick(s)}<span class="when">${esc(fmtDay(s.date))}${s.time_of_day !== "anytime" ? ` · ${esc(s.time_of_day)}` : ""}</span>
      <span class="loc">${esc(s.location)}</span>${fmtOven(s)}${s.description ? ` <span class="desc">${linkify(s.description)}</span>` : ""}</li>`).join("");
  const allergens = item.allergens.map((a) => `<span class="chip allergen" title="Allergen flag">${esc(label(cfg().allergens, a))}</span>`).join("");
  const tags = item.tags.map((t) => `<span class="chip tag">${esc(t)}</span>`).join("");
  const flagged = Boolean(item.removal_by);
  const removal = flagged ? `
      <div class="removal">
        <div><b>⚑ ${esc(item.removal_by)} suggests removing this</b>${item.removal_reason ? `<div class="why">“${esc(item.removal_reason)}”</div>` : ""}</div>
        ${isPerson() ? `<div class="removal-actions">
          <button class="btn tiny ghost" type="button" data-action="keep" data-id="${item.id}">Keep it</button>
          ${isAdminPerson() ? `<button class="btn tiny danger-solid" type="button" data-action="remove-item" data-id="${item.id}">Remove</button>` : ""}
        </div>` : ""}
      </div>` : "";
  const actions = isPerson() ? `
      <div class="card-actions">
        <button class="btn tiny ghost" type="button" data-action="edit-item" data-id="${item.id}" aria-label="Edit ${esc(item.name)}">✎ Edit</button>
        ${flagged ? "" : `<button class="btn link" type="button" data-action="suggest-removal" data-id="${item.id}">Suggest removal</button>`}
      </div>` : "";
  return `
    <article class="card${item.rc ? " claimed" : " unclaimed"}${item.rc && item.rc === me ? " mine" : ""}${flagged ? " flagged" : ""}"${pc(item.rc)} data-id="${item.id}">
      ${removal}
      <div class="card-head">
        <h5>${esc(item.name)}${item.recipe_url ? ` <a class="recipe" href="${esc(item.recipe_url)}" target="_blank" rel="noopener">recipe ↗</a>` : ""}</h5>
      </div>
      <div class="claim">${claim}${readiness(item)}</div>
      <ul class="card-steps">${steps}</ul>
      ${allergens || tags ? `<div class="chips">${allergens}${tags}</div>` : ""}
      ${item.notes ? `<p class="notes">${linkify(item.notes)}</p>` : ""}
      ${actions}
    </article>`;
}

/** Prep order: when the step happens (day, then time of day), then the meal it's for, soonest first. */
function sortSteps(pairs) {
  const mealIndex = (id) => cfg().meals.findIndex((m) => m.id === id);
  return pairs.sort(([ia, a], [ib, b]) => a.date.localeCompare(b.date)
    || TIME_ORDER.indexOf(a.time_of_day) - TIME_ORDER.indexOf(b.time_of_day)
    || ia.serve_date.localeCompare(ib.serve_date)
    || mealIndex(ia.meal) - mealIndex(ib.meal)
    || ia.name.localeCompare(ib.name)
    || a.position - b.position);
}

/** Checkbox for one prep step (a static mark for view-only). */
function tick(s) {
  const done = Boolean(s.done_by);
  const when = done ? new Date(s.done_at).toLocaleString("en-US", { weekday: "short", hour: "numeric", minute: "2-digit" }) : "";
  const title = done ? `Done by ${s.done_by}, ${when}` : "Mark this prep step done";
  if (!isPerson()) return done ? `<span class="tick on static" title="${esc(title)}">✓</span>` : "";
  return `<button type="button" class="tick${done ? " on" : ""}" data-action="toggle-step" data-step="${s.id}" data-done="${done ? 1 : 0}"
    aria-pressed="${done}" aria-label="${esc(done ? `Prep done by ${s.done_by}. Untick` : "Mark this prep step done")}" title="${esc(title)}">✓</button>`;
}

/** On prep-step rows: ✎ (opens the dish form at this step) and ✕ (delete; not for a dish's last step).
 *  Dish cards don't show these: there, steps are changed through the card's Edit button. Hidden for view-only. */
function stepTools(item, s) {
  if (!isPerson()) return "";
  const what = s.description || `${fmtDay(s.date)} step`;
  const edit = `<button type="button" class="step-tool" data-action="edit-step" data-id="${item.id}" data-step="${s.id}"
    aria-label="${esc(`Edit prep step: ${what}`)}" title="Edit this prep step">✎</button>`;
  const del = item.steps.length < 2 ? "" : `<button type="button" class="step-tool step-del" data-action="delete-step" data-step="${s.id}"
    data-what="${esc(`${item.name}: ${what}`)}" aria-label="${esc(`Delete prep step: ${what}`)}" title="Delete this prep step">✕</button>`;
  return `<span class="step-tools">${edit}${del}</span>`;
}

/** "✓ Ready" when every prep step is done, "1/3 prep done" when some are. */
function readiness(item) {
  const total = item.steps.length;
  const done = item.steps.filter((s) => s.done_by).length;
  if (!done) return "";
  return done === total ? `<span class="chip ready">✓ Ready</span>` : `<span class="chip partial">${done}/${total} prep done</span>`;
}

function renderStepRow(item, s) {
  const target = `${fmtDay(item.serve_date)} ${mealLabel(item.meal).toLowerCase()}`;
  return `
    <li class="step-item${item.rc ? " claimed" : " unclaimed"}${item.rc && item.rc === state.role ? " mine" : ""}${s.done_by ? " done" : ""}"${pc(item.rc)}>
      <span class="tick-cell">${tick(s)}</span>
      <span class="time">${esc(s.time_of_day)}</span>
      <div class="step-main">
        <b>${esc(item.name)}</b> <span class="muted">→ ${esc(target)}</span>${item.removal_by ? ` <span class="chip flag">⚑ removal suggested</span>` : ""}
        ${s.description ? `<div class="desc">${linkify(s.description)}</div>` : ""}
        ${s.done_by ? `<div class="done-note">✓ Done by ${esc(s.done_by)}</div>` : ""}
      </div>
      <div class="step-meta">
        <span class="loc">${esc(s.location)}</span>${fmtOven(s)}
        ${rcChip(item.rc)}${stepTools(item, s)}
      </div>
    </li>`;
}

function renderSchedule() {
  const pairs = [];
  for (const item of state.data.items) for (const s of item.steps) if (stepMatches(item, s)) pairs.push([item, s]);
  const shownDays = new Set(visibleDays().map((d) => d.date));
  const byDay = {};
  for (const p of sortSteps(pairs)) {
    const d = p[1].date;
    if (state.filters.day !== "all" && !shownDays.has(d)) continue;
    (byDay[d] ||= []).push(p);
  }
  const dates = Object.keys(byDay).sort();
  if (!dates.length) return `<p class="empty big">No prep steps match the filters.</p>`;
  return dates.map((d) => {
    const dayInfo = state.data.days.find((x) => x.date === d);
    const oven = {};
    for (const [, s] of byDay[d]) if (s.oven_minutes) {
      const o = (oven[s.location] ||= { minutes: 0, temps: new Set(), unknown: 0 });
      o.minutes += s.oven_minutes;
      s.oven_temp_f ? o.temps.add(s.oven_temp_f) : o.unknown++;
    }
    const ovenHtml = Object.entries(oven).map(([loc, o]) => `
      <span class="oven-sum">♨ <b>${esc(loc)}</b>: ${(o.minutes / 60).toFixed(1)} h of oven time${o.temps.size ? ` at ${[...o.temps].sort().join(", ")}°F` : ""}${o.unknown ? ` · ${o.unknown} without a temperature` : ""}</span>`).join("");
    return `
      <section class="day">
        <h2 class="day-title">${esc(fmtDay(d, true))}${dayInfo && dayInfo.label ? ` <span class="day-label">${esc(dayInfo.label)}</span>` : ""}</h2>
        ${ovenHtml ? `<p class="oven-summary">${ovenHtml}</p>` : ""}
        <ul class="step-list">${byDay[d].map(([i, s]) => renderStepRow(i, s)).join("")}</ul>
      </section>`;
  }).join("");
}

/* ---------- activity (admin only) ---------- */

const ACTIVITY_LABELS = {
  "signin": "Signed in",
  "signin-failed": "Wrong site passphrase",
  "signin-locked": "Locked out after too many wrong passphrases",
  "admin-unlock": "Unlocked admin (deleting)",
  "admin-failed": "Wrong admin passphrase",
  "picked-name": "Picked name",
  "visit": "Opened the site",
  "delete-refused": "Tried to delete without admin",
};
const fmtTime = (iso) => new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

/** Fetch the activity log at most every 20 s while the view is open; ask for the admin passphrase if needed. */
async function refreshActivity(force = false) {
  if (refreshActivity.busy || (!force && Date.now() - state.activityAt < 20000)) return;
  refreshActivity.busy = true;
  try {
    if (!(await ensureAdmin())) {
      state.activityError = "The activity log needs the admin passphrase.";
    } else {
      state.activity = await api("GET", "api/activity");
      state.activityError = "";
    }
  } catch (e) {
    state.activityError = e.message;
  } finally {
    state.activityAt = Date.now();
    refreshActivity.busy = false;
  }
  if (state.filters.view === "activity") $("#main").innerHTML = renderActivity();
}

function renderActivity() {
  if (state.activityError) return `<p class="error-box">${esc(state.activityError)} <button class="btn tiny" type="button" data-action="activity-retry">Try again</button></p>`;
  const a = state.activity;
  if (!a) return `<p class="muted">Loading activity…</p>`;
  const devices = Object.fromEntries(a.devices.map((d) => [d.id, d]));
  const devName = (id) => {
    const d = devices[id];
    return id ? `${esc(d ? d.label : "unknown device")} <span class="muted">#${esc(id.slice(0, 4))}</span>` : `<span class="muted">—</span>`;
  };
  const showVisits = state.showVisits;
  const events = a.events.filter((e) => showVisits || e.kind !== "visit");
  const who = (name) => (name && cfg().personColors[name]
    ? `<span class="rc"${pc(name)}>${esc(name)}</span>` : `<span class="muted">${esc(name || "—")}</span>`);
  const what = (e) => {
    if (e.kind === "change") return esc(e.detail);
    const label = ACTIVITY_LABELS[e.kind] || e.kind;
    return esc(label) + (e.detail ? ` <span class="muted">(${esc(e.detail)})</span>` : "");
  };
  return `
    <section class="activity">
      <h2>Devices <span class="muted">(${a.devices.length})</span></h2>
      <p class="muted small">Each browser that signed in, with the name it last used. One person can have several devices.</p>
      <div class="table-wrap"><table class="log">
        <thead><tr><th>Device</th><th>Name</th><th>First seen</th><th>Last seen</th><th>Address</th></tr></thead>
        <tbody>${a.devices.map((d) => `<tr><td class="dev">${devName(d.id)}</td><td>${who(d.person)}</td><td>${esc(fmtTime(d.first_seen))}</td><td>${esc(fmtTime(d.last_seen))}</td><td class="mono">${esc(d.ip || "")}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">No devices yet.</td></tr>`}</tbody>
      </table></div>
      <h2>Activity</h2>
      <label class="small"><input type="checkbox" data-action="toggle-visits"${showVisits ? " checked" : ""}> Show visits</label>
      <div class="table-wrap"><table class="log">
        <thead><tr><th>When</th><th>Name</th><th>What</th><th>Device</th><th>Address</th></tr></thead>
        <tbody>${events.map((e) => `<tr class="k-${esc(e.kind)}"><td class="when">${esc(fmtTime(e.at))}</td><td>${who(e.person)}</td><td>${what(e)}</td><td class="dev">${devName(e.device)}</td><td class="mono">${esc(e.ip || "")}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">Nothing yet.</td></tr>`}</tbody>
      </table></div>
      <p class="muted small">Names are whatever each device picked; the passphrase is shared, so this shows which device did what, not proof of who.</p>
    </section>`;
}

/** Tell the server which name this device is using, so the activity log can show it. */
function reportRole() {
  if (state.role) api("POST", "api/whoami", { person: state.role }).catch(() => {});
}

function renderHistory() {
  const list = $("#history-list");
  const hist = state.data.history;
  list.innerHTML = hist.length
    ? hist.map((h) => `<li><b>${esc(h.person)}</b> ${esc(h.summary)} <span class="muted">· ${esc(new Date(h.at).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }))}</span></li>`).join("")
    : `<li class="muted">No changes yet.</li>`;
}

/* ---------- role ---------- */

function openRoleDialog() {
  const grid = $("#role-grid");
  grid.innerHTML = cfg().people.map((p) => `<button type="button" class="btn role${p === state.role ? " current" : ""}" data-role="${esc(p)}">${esc(p)}</button>`).join("");
  $("#role-dialog").showModal();
}

function setRole(role) {
  state.role = role;
  localStorage.setItem(LS.role, role);
  reportRole();
  if (!isPerson() && state.filters.who === "mine") setFilter("who", "all");
  $("#role-dialog").close();
  render();
}

function setFilter(key, value) {
  state.filters[key] = value;
  localStorage.setItem(LS.filters, JSON.stringify(state.filters));
  render();
}

/* ---------- claims ---------- */

async function claim(id, holder) {
  if (holder && !confirm(`${holder} is cooking this. Take it over from ${holder}?`)) return;
  try {
    await api("POST", `api/items/${id}/claim`, { force: Boolean(holder) });
    toast("Claimed. It's yours! 🎄");
  } catch (e) {
    toast(e.message, true);
  }
  load();
}

async function unclaim(id) {
  try {
    await api("POST", `api/items/${id}/unclaim`, {});
    toast("Unclaimed");
  } catch (e) {
    toast(e.message, true);
  }
  load();
}

/* ---------- item form ---------- */

function fillSelect(sel, options, value) {
  sel.innerHTML = options.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join("");
  if (value !== undefined) sel.value = value;
}

function addStepRow(step = {}) {
  const node = $("#step-template").content.firstElementChild.cloneNode(true);
  const form = $("#item-form");
  node.dataset.stepId = step.id || "";  // lets the server keep this step's "done" tick through the edit
  fillSelect($('[data-k="time_of_day"]', node), cfg().timesOfDay.map((t) => [t, t]), step.time_of_day || "anytime");
  fillSelect($('[data-k="location"]', node), cfg().locations.map((l) => [l, l]), step.location || cfg().locations[0]);
  $('[data-k="date"]', node).value = step.date || form.serve_date.value;
  $('[data-k="description"]', node).value = step.description || "";
  $('[data-k="oven_minutes"]', node).value = step.oven_minutes ?? "";
  $('[data-k="oven_temp_f"]', node).value = step.oven_temp_f ?? "";
  $("#step-list").append(node);
  syncStepMax();
}

function syncStepMax() {
  const max = $("#item-form").serve_date.value;
  $$('#step-list [data-k="date"]').forEach((i) => { i.max = max; });
  $$("#step-list .step-row .icon-btn").forEach((b, _, all) => { b.disabled = all.length === 1; });
}

function openItemDialog(item, defaults = {}, focusStepId = null) {
  state.editing = item ? item.id : null;
  const form = $("#item-form");
  form.reset();
  $("#form-errors").hidden = true;
  $("#item-title").textContent = item ? `Edit ${item.name}` : "Add a dish";
  $("#delete-item").hidden = !item || !isAdminPerson();
  fillSelect(form.serve_date, state.data.days.map((d) => [d.date, `${fmtDay(d.date)}${d.label ? ` · ${d.label}` : ""}`]));
  fillSelect(form.meal, cfg().meals.map((m) => [m.id, m.label]));
  fillSelect(form.category, [["", "Choose…"], ...cfg().categories.map((c) => [c.id, c.label.replace(/s( & apps)?$/, "$1")])]);
  fillSelect(form.rc, [["", "Unclaimed for now"], ...cfg().people.map((p) => [p, p])]);
  $("#tag-checks").innerHTML = cfg().tags.map((t) => `<label class="check"><input type="checkbox" name="tags" value="${t}"> ${t === "fruit" ? "Fruit dish" : "Vegetable dish"}</label>`).join("");
  $("#allergen-checks").innerHTML = cfg().allergens.map((a) => `<label class="check"><input type="checkbox" name="allergens" value="${a.id}"> ${esc(a.label)}</label>`).join("");
  $("#step-list").innerHTML = "";

  const src = item || {
    serve_date: defaults.day || (state.filters.day !== "all" ? state.filters.day : state.data.days[0].date),
    meal: defaults.meal || "dinner",
    category: "",
    rc: state.role,
    tags: [], allergens: [], steps: [],
  };
  form.name.value = src.name || "";
  form.serve_date.value = src.serve_date;
  form.meal.value = src.meal;
  form.category.value = src.category || "";
  form.rc.value = src.rc || "";
  form.recipe_url.value = src.recipe_url || "";
  form.notes.value = src.notes || "";
  $$('input[name="tags"]', form).forEach((c) => { c.checked = src.tags.includes(c.value); });
  $$('input[name="allergens"]', form).forEach((c) => { c.checked = src.allergens.includes(c.value); });
  (src.steps.length ? src.steps : [{}]).forEach(addStepRow);
  $("#item-dialog").showModal();
  if (!item) form.name.focus();
  const row = focusStepId && $(`#step-list .step-row[data-step-id="${focusStepId}"]`);
  if (row) {
    row.classList.add("focus");
    row.scrollIntoView({ block: "center" });
    $('[data-k="date"]', row).focus();
  }
}

function readForm() {
  const form = $("#item-form");
  return {
    name: form.name.value,
    serve_date: form.serve_date.value,
    meal: form.meal.value,
    category: form.category.value,
    rc: form.rc.value || null,
    recipe_url: form.recipe_url.value,
    notes: form.notes.value,
    tags: $$('input[name="tags"]:checked', form).map((c) => c.value),
    allergens: $$('input[name="allergens"]:checked', form).map((c) => c.value),
    steps: $$(".step-row", form).map((row) => Object.assign(
      row.dataset.stepId ? { id: Number(row.dataset.stepId) } : {},
      Object.fromEntries($$("[data-k]", row).map((el) => [el.dataset.k, el.type === "number" ? (el.value === "" ? null : Number(el.value)) : el.value])))),
  };
}

/** Same rules as the server, so people see every problem before submitting. */
function clientErrors(d) {
  const e = [];
  if (!d.name.trim()) e.push("Name is required");
  if (!d.category) e.push("Choose a category");
  if (d.recipe_url && !/^https?:\/\/\S+$/.test(d.recipe_url.trim())) e.push("Recipe link must start with http:// or https://");
  d.steps.forEach((s, i) => {
    const n = i + 1;
    if (!s.date) e.push(`Prep step ${n}: date is required`);
    else if (s.date > d.serve_date) e.push(`Prep step ${n}: prep date is after the serve date`);
    if ((s.oven_minutes == null) !== (s.oven_temp_f == null)) e.push(`Prep step ${n}: give both oven time and oven temperature, or neither`);
  });
  return e;
}

function showErrors(list, errors) {
  list.innerHTML = errors.map((e) => `<li>${esc(e)}</li>`).join("");
  list.hidden = !errors.length;
  if (errors.length) list.scrollIntoView({ block: "nearest" });
}

async function submitItem(ev) {
  ev.preventDefault();
  const data = readForm();
  const errs = clientErrors(data);
  if (errs.length) return showErrors($("#form-errors"), errs);
  try {
    if (state.editing) await api("PUT", `api/items/${state.editing}`, data);
    else await api("POST", "api/items", data);
    $("#item-dialog").close();
    toast(state.editing ? "Saved" : `Added ${data.name.trim()}`);
    load();
  } catch (e) {
    showErrors($("#form-errors"), e.errors || [e.message]);
  }
}

/** Resolve true once this browser holds the admin cookie, asking for the passphrase if needed. */
function ensureAdmin() {
  if (state.data.isAdmin) return Promise.resolve(true);
  return new Promise((resolve) => {
    const dlg = $("#admin-dialog");
    const form = $("#admin-form");
    form.reset();
    $("#admin-errors").hidden = true;
    const onClose = () => { form.onsubmit = null; resolve(Boolean(state.data.isAdmin)); };
    dlg.addEventListener("close", onClose, { once: true });
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        await api("POST", "api/admin/login", { password: form.password.value });
        state.data.isAdmin = true;
        dlg.close();
      } catch (e) {
        showErrors($("#admin-errors"), e.errors || [e.message]);
      }
    };
    dlg.showModal();
    form.password.focus();
  });
}

async function deleteItem(id, errorList) {
  const item = state.data.items.find((i) => i.id === id);
  if (!item) return;
  if (!(await ensureAdmin())) return;
  if (!confirm(`Delete ${item.name}? This can't be undone.`)) return;
  try {
    await api("DELETE", `api/items/${item.id}`);
    if ($("#item-dialog").open) $("#item-dialog").close();
    toast(`Deleted ${item.name}`);
    load();
  } catch (e) {
    if (errorList) showErrors(errorList, e.errors || [e.message]);
    else toast(e.message, true);
  }
}

function openRemovalDialog(id) {
  const item = state.data.items.find((i) => i.id === id);
  const form = $("#removal-form");
  form.reset();
  form.dataset.id = id;
  $("#removal-sub").textContent = `${item.name} · ${fmtDay(item.serve_date)} ${mealLabel(item.meal).toLowerCase()}. ${cfg().adminPerson} decides whether it goes.`;
  $("#removal-errors").hidden = true;
  $("#removal-dialog").showModal();
}

async function submitRemoval(ev) {
  ev.preventDefault();
  const form = $("#removal-form");
  try {
    await api("POST", `api/items/${form.dataset.id}/suggest-removal`, { reason: form.reason.value });
    $("#removal-dialog").close();
    toast("Removal suggested");
    load();
  } catch (e) {
    showErrors($("#removal-errors"), e.errors || [e.message]);
  }
}

async function deleteStep(stepId, what) {
  if (!confirm(`Delete this prep step?\n\n${what}`)) return;
  try {
    await api("DELETE", `api/steps/${stepId}`);
    toast("Prep step deleted");
  } catch (e) {
    toast(e.message, true);
  }
  load();
}

async function toggleStep(stepId, done) {
  try {
    await api("POST", `api/steps/${stepId}/done`, { done });
    toast(done ? "Prep done ✓" : "Un-ticked");
  } catch (e) {
    toast(e.message, true);
  }
  load();
}

async function keepItem(id) {
  try {
    await api("POST", `api/items/${id}/keep`, {});
    toast("Kept 👍");
  } catch (e) {
    toast(e.message, true);
  }
  load();
}

function openMealDialog(date, mealId) {
  const out = (state.data.mealInfo || []).find((m) => m.date === date && m.meal === mealId);
  const f = $("#meal-form");
  f.reset();
  f.dataset.date = date;
  f.dataset.meal = mealId;
  f.place.value = out?.place || "";
  f.time.value = out?.time || "";
  f.notes.value = out?.notes || "";
  $("#meal-title").textContent = out ? "Edit restaurant" : "Eating out";
  $("#meal-sub").textContent = `${fmtDay(date, true)} · ${mealLabel(mealId)}`;
  $("#cook-at-home").hidden = !out;
  $("#meal-errors").hidden = true;
  $("#meal-dialog").showModal();
}

async function saveMeal(restaurant) {
  const f = $("#meal-form");
  try {
    await api("PUT", `api/meals/${f.dataset.date}/${f.dataset.meal}`,
      { restaurant, place: f.place.value, time: f.time.value, notes: f.notes.value });
    $("#meal-dialog").close();
    toast(restaurant ? "Marked as eating out 🍽" : "Back to cooking at home");
    load();
  } catch (e) {
    showErrors($("#meal-errors"), e.errors || [e.message]);
  }
}

async function submitDay(ev) {
  ev.preventDefault();
  const f = $("#day-form");
  try {
    await api("POST", "api/days", { date: f.date.value, label: f.label.value });
    $("#day-dialog").close();
    toast("Day added");
    load();
  } catch (e) {
    showErrors($("#day-errors"), e.errors || [e.message]);
  }
}

/* ---------- events ---------- */

document.addEventListener("click", (ev) => {
  const roleBtn = ev.target.closest("[data-role]");
  if (roleBtn) return setRole(roleBtn.dataset.role);
  const viewBtn = ev.target.closest("[data-view]");
  if (viewBtn) {
    if (viewBtn.dataset.view === "activity") state.activityAt = 0;
    return setFilter("view", viewBtn.dataset.view);
  }
  if (ev.target.closest('[data-action="activity-retry"]')) {
    state.activityError = "";
    return refreshActivity(true);
  }
  const cookChip = ev.target.closest("[data-cook]");
  if (cookChip) {
    const current = state.filters.who === "mine" ? `rc:${state.role}` : state.filters.who;
    return setFilter("who", current === cookChip.dataset.cook ? "all" : cookChip.dataset.cook);
  }
  const whoBtn = ev.target.closest("[data-who]");
  if (whoBtn) return setFilter("who", whoBtn.dataset.who);

  const el = ev.target.closest("[data-action]");
  if (!el) return;
  const id = Number(el.dataset.id);
  switch (el.dataset.action) {
    case "choose-role": return openRoleDialog();
    case "add-item": return openItemDialog(null, { day: el.dataset.day, meal: el.dataset.meal });
    case "edit-item": return openItemDialog(state.data.items.find((i) => i.id === id));
    case "claim": return claim(id, el.dataset.holder);
    case "unclaim": return unclaim(id);
    case "add-step": return addStepRow({ location: $('#step-list [data-k="location"]')?.value });
    case "remove-step": el.closest(".step-row").remove(); return syncStepMax();
    case "delete-item": return deleteItem(state.editing, $("#form-errors"));
    case "remove-item": return deleteItem(id);
    case "suggest-removal": return openRemovalDialog(id);
    case "keep": return keepItem(id);
    case "edit-step": return openItemDialog(state.data.items.find((i) => i.id === id), {}, Number(el.dataset.step));
    case "delete-step": return deleteStep(Number(el.dataset.step), el.dataset.what);
    case "toggle-step": return toggleStep(Number(el.dataset.step), el.dataset.done !== "1");
    case "eating-out": return openMealDialog(el.dataset.day, el.dataset.meal);
    case "cook-at-home": return saveMeal(false);
    case "add-day": $("#day-errors").hidden = true; return $("#day-dialog").showModal();
    case "close-dialog": return el.closest("dialog").close();
  }
});

$("#filter-cook").addEventListener("change", (e) => setFilter("who", e.target.value));
$("#main").addEventListener("change", (e) => {
  if (e.target.matches('[data-action="toggle-visits"]')) {
    state.showVisits = e.target.checked;
    $("#main").innerHTML = renderActivity();
  }
});
$("#filter-location").addEventListener("change", (e) => setFilter("location", e.target.value));
$("#filter-day").addEventListener("change", (e) => setFilter("day", e.target.value));
$("#item-form").addEventListener("submit", submitItem);
$("#item-form").serve_date.addEventListener("change", syncStepMax);
$("#day-form").addEventListener("submit", submitDay);
$("#removal-form").addEventListener("submit", submitRemoval);
$("#meal-form").addEventListener("submit", (ev) => { ev.preventDefault(); saveMeal(true); });
// The role picker can't be dismissed until someone picks.
$("#role-dialog").addEventListener("cancel", (e) => { if (!state.role) e.preventDefault(); });

/* Keep sticky day headings just below the header (which is only sticky on wider screens). */
function syncStickyTop() {
  const header = $(".site-header");
  const sticky = getComputedStyle(header).position === "sticky";
  document.documentElement.style.setProperty("--sticky-top", `${sticky ? header.offsetHeight : 0}px`);
}
new ResizeObserver(syncStickyTop).observe($(".site-header"));
window.addEventListener("resize", syncStickyTop);
syncStickyTop();

setInterval(() => {
  if (document.visibilityState === "visible" && !$("dialog[open]")) load();
}, REFRESH_MS);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && !$("dialog[open]")) load(); });

load().then(() => {
  if (!state.data) return;
  if (state.role) reportRole();
  else openRoleDialog();
});
