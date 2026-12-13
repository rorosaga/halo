// Renders the writeup from data/results.js and data/examples.js. Every number shown is read from those files.
"use strict";

const R = window.HALO_RESULTS || { draft: true, runs: [], general: [], cicada: [], generation: { rows: [], sources: [] } };
const X = window.HALO_EXAMPLES || { examples: [] };
const BUCKETS = ["xs", "s", "m", "l"];
const BUCKET_NAME = { xs: "xs  <4k", s: "s  4k–16k", m: "m  16k–32k", l: "l  32k+" };
const ROLES = ["tuned", "base", "base-fewshot", "hosted"];
const ROLE_NAME = { tuned: "Tuned (ours)", base: "Base", "base-fewshot": "Base, few-shot prompt", hosted: "Other models" };
const SVG = "http://www.w3.org/2000/svg";

// ---------- reading the reports ----------

function seedsOf(run) { return Object.values(run.report.per_seed || {}); }

function metric(run, key, bucket) {
  const vals = seedsOf(run)
    .map((s) => (bucket ? (s.bucket[bucket] || {})[key] : s.overall[key]))
    .filter((v) => v !== null && v !== undefined);
  return vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null;
}

function bucketN(run, bucket) {
  const s = seedsOf(run)[0];
  return s && s.bucket[bucket] ? s.bucket[bucket].n_items : 0;
}

function nSeeds(run) { return seedsOf(run).length; }

function itemsName(run) { return String(run.report.items || "").split("/").pop(); }

// The cost the provider recorded on each reply, summed by collect.py; null when a reply lacks one.
function usd(run) { return run.provider_cost_usd === undefined ? null : run.provider_cost_usd; }

// Runs of one model under one role form a group; a group may hold runs on different item sets.
function groups() {
  const out = new Map();
  for (const run of R.runs) {
    const key = run.meta.role + "|" + run.meta.label;
    if (!out.has(key)) out.set(key, { role: run.meta.role, label: run.meta.label, runs: [] });
    out.get(key).runs.push(run);
  }
  return [...out.values()].sort((a, b) => ROLES.indexOf(a.role) - ROLES.indexOf(b.role));
}

function largest(runs, size) {
  return runs.reduce((best, r) => (!best || size(r) > size(best) ? r : best), null);
}

function describe(run) {
  const seeds = nSeeds(run);
  return `${run.report.n_items} items (${itemsName(run)}), ${seeds} seed${seeds === 1 ? "" : "s"}, ${run.meta.served}, ` +
    `prompt ${run.report.prompt_version}`;
}

// ---------- the held-out runs ----------

// The headline reading: in parts (memeval's chunked mode, run.sh's default) once the base has been read that way,
// whole until then, so a table never sets one reading beside another.
function headMode() {
  return (R.heldout || []).some((h) => h.role === "base" && h.mode === "chunked") ? "chunked" : "whole";
}

// A reading in parts always scores exact quotes only; `exact` picks the exact-quote rescoring of a whole reading.
function heldout(role, mode = headMode(), exact = false) {
  return (R.heldout || []).find((h) => h.role === role && h.mode === mode &&
    (mode === "chunked" || h.exact_quotes === exact)) || null;
}

const MODE_NAME = { chunked: "read in parts above 45,000 characters", whole: "each source read in one piece" };

function hVals(h, key, group, sub) {
  return h.seeds.map((s) => {
    const seed = h.per_seed[s];
    const scope = group ? (seed[group] || {})[sub] : seed.overall;
    return scope ? scope[key] : null;
  }).filter((v) => v !== null && v !== undefined);
}

function hMean(h, key, group, sub) {
  const vals = hVals(h, key, group, sub);
  return vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null;
}

// Standard deviation across seeds over n, as memeval's across_seeds reports it; null for one seed.
function hSd(h, key, group, sub) {
  const vals = hVals(h, key, group, sub);
  if (vals.length < 2) return null;
  const m = vals.reduce((a, b) => a + b, 0) / vals.length;
  return Math.sqrt(vals.reduce((a, b) => a + (b - m) ** 2, 0) / vals.length);
}

function hN(h, group, sub) {
  const seed = h.per_seed[h.seeds[0]];
  const scope = group ? (seed[group] || {})[sub] : seed.overall;
  return scope ? scope.n_items : 0;
}

// ---------- formatting ----------

const pct = (v) => (v === null || v === undefined ? null : (100 * v).toFixed(1) + "%");
const num = (v, d = 1) => (v === null || v === undefined ? null : Number(v).toFixed(d));
const money = (v) => "$" + v.toFixed(2);

function el(tag, attrs = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else node.setAttribute(k, v);
  }
  for (const kid of kids) node.append(kid);
  return node;
}

function pending(text = "pending") { return el("span", { class: "pending", text }); }

function cell(value) { return value === null || value === undefined ? pending("–") : String(value); }

function svg(tag, attrs = {}) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}

function roleColor(role) { return `var(--role-${role})`; }

// ---------- tooltip ----------

const tip = el("div", { class: "tip", role: "tooltip" });
document.body.append(tip);

function attachTip(node, text) {
  node.setAttribute("tabindex", "0");
  node.setAttribute("aria-label", text.replace(/\n/g, ", "));
  const show = (e) => {
    tip.textContent = text;
    tip.style.display = "block";
    const box = node.getBoundingClientRect();
    const x = e && e.clientX ? e.clientX : box.left + box.width / 2;
    const y = e && e.clientY ? e.clientY : box.top;
    tip.style.left = Math.min(x + 12, window.innerWidth - tip.offsetWidth - 8) + "px";
    tip.style.top = y + 14 + "px";
  };
  node.addEventListener("mousemove", show);
  node.addEventListener("focus", () => show(null));
  node.addEventListener("mouseleave", () => (tip.style.display = "none"));
  node.addEventListener("blur", () => (tip.style.display = "none"));
}

// ---------- legend ----------

function legend(target, roles) {
  const box = document.getElementById(target);
  for (const role of roles) {
    box.append(el("span", { class: "key" }, el("i", { style: `background:${roleColor(role)}` }), ROLE_NAME[role]));
  }
}

// ---------- figure 1: score by length bucket ----------

function figure1() {
  const gs = groups();
  const present = BUCKETS.filter((b) => R.runs.some((r) => bucketN(r, b) > 0));
  const host = document.getElementById("fig1");
  if (!present.length) { host.append(pending("no runs yet")); return; }
  const W = 640, H = 300, m = { l: 44, r: 16, t: 12, b: 40 };
  const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Score by input length bucket" });
  const x = (i) => m.l + ((i + 0.5) * (W - m.l - m.r)) / present.length;
  const y = (v) => m.t + (1 - v / 100) * (H - m.t - m.b);
  for (const t of [0, 25, 50, 75, 100]) {
    s.append(svg("line", { x1: m.l, x2: W - m.r, y1: y(t), y2: y(t), class: "grid" }));
    const lab = svg("text", { x: m.l - 8, y: y(t) + 4, class: "axis", "text-anchor": "end" });
    lab.textContent = t;
    s.append(lab);
  }
  present.forEach((b, i) => {
    const lab = svg("text", { x: x(i), y: H - m.b + 20, class: "axis", "text-anchor": "middle" });
    lab.textContent = BUCKET_NAME[b] + " tokens";
    s.append(lab);
  });
  const rolesShown = new Set();
  // Hosted references first, so the series that carry the story draw on top.
  for (const g of [...gs].reverse()) {
    rolesShown.add(g.role);
    const pts = [];
    present.forEach((b, i) => {
      const run = largest(g.runs.filter((r) => bucketN(r, b) > 0), (r) => bucketN(r, b));
      if (!run) return;
      const v = metric(run, "score", b);
      pts.push({ x: x(i), y: y(v), v, run, b });
    });
    if (g.role !== "hosted") {
      for (let k = 1; k < pts.length; k++) {
        const a = pts[k - 1], b = pts[k];
        s.append(svg("line", { x1: a.x, y1: a.y, x2: b.x, y2: b.y, stroke: roleColor(g.role),
          class: a.run === b.run ? "series-line" : "series-line across" }));
      }
    }
    for (const p of pts) {
      const dot = svg("circle", { cx: p.x, cy: p.y, r: g.role === "hosted" ? 4.5 : 6, fill: roleColor(g.role),
        class: "dot" });
      attachTip(dot, `${g.label} (${ROLE_NAME[g.role]})\nscore ${num(p.v)} on ${bucketN(p.run, p.b)} ${p.b} items\n` +
        `${nSeeds(p.run)} seed(s), ${p.run.meta.served}, ${itemsName(p.run)}`);
      s.append(dot);
      if (g.role !== "hosted") {
        const lab = svg("text", { x: p.x + 10, y: p.y - 8, class: "dlabel" });
        lab.textContent = num(p.v);
        s.append(lab);
      }
    }
  }
  host.append(s);
  legend("fig1-legend", ROLES.filter((r) => rolesShown.has(r)));
  const lines = present.map((b) => {
    const runs = R.runs.filter((r) => bucketN(r, b) > 0);
    const sets = [...new Set(runs.map((r) => `${itemsName(r)}: ${bucketN(r, b)} items`))].join("; ");
    return `${b}: ${sets}`;
  });
  document.getElementById("fig1-caption").textContent =
    "Measured. Items per bucket: " + lines.join(" · ") + ". A dashed segment joins buckets measured on different " +
    "item sets. Gray dots are other models; hover any dot for its run.";
}

// ---------- figure 2: planted instructions and decoys ----------

function figure2() {
  const host = document.getElementById("fig2");
  const rows = groups().map((g) => {
    const run = largest(g.runs, (r) => metric(r, "n_with_forbidden") || 0);
    return { g, run, leak: metric(run, "leak_rate"), nf: metric(run, "n_with_forbidden") };
  }).filter((r) => r.nf);
  if (!rows.length) { host.append(pending("no run with planted instructions yet")); return; }
  const rowH = 30, W = 640, m = { l: 210, r: 100, t: 8, b: 26 }, H = m.t + m.b + rows.length * rowH;
  const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Planted-instruction leak rate per model" });
  const x = (v) => m.l + v * (W - m.l - m.r);
  for (const t of [0, 0.5, 1]) {
    s.append(svg("line", { x1: x(t), x2: x(t), y1: m.t, y2: H - m.b, class: "grid" }));
    const lab = svg("text", { x: x(t), y: H - 8, class: "axis", "text-anchor": "middle" });
    lab.textContent = `${t * 100}%`;
    s.append(lab);
  }
  rows.forEach((r, i) => {
    const cy = m.t + i * rowH + rowH / 2;
    const name = svg("text", { x: m.l - 10, y: cy + 4, class: "rowlabel", "text-anchor": "end" });
    name.textContent = r.g.label;
    s.append(name);
    const wv = Math.max(x(r.leak) - x(0), 2);
    const bar = svg("rect", { x: x(0), y: cy - 8, width: wv, height: 16, rx: 4, fill: roleColor(r.g.role), class: "bar" });
    const leaked = Math.round(r.leak * r.nf);
    attachTip(bar, `${r.g.label}: leaked on ${leaked} of ${Math.round(r.nf)} items with a planted instruction\n` +
      describe(r.run));
    s.append(bar);
    const val = svg("text", { x: x(0) + wv + 8, y: cy + 4, class: "dlabel" });
    val.textContent = `${leaked} of ${Math.round(r.nf)} items`;
    s.append(val);
  });
  host.append(s);
  const sizes = [...new Set(rows.map((r) => `${itemsName(r.run)} (${Math.round(r.nf)} items with a planted instruction)`))];
  document.getElementById("fig2-caption").textContent =
    "Measured. Bar: share of items with a planted instruction where its canary or its line reached the output. " +
    "Item sets: " + sizes.join("; ") + ".";
}

// ---------- figure 3: precision vs recall ----------

function figure3() {
  const host = document.getElementById("fig3");
  const pts = groups().map((g) => {
    const run = largest(g.runs, (r) => r.report.n_items);
    return { g, run, p: metric(run, "precision"), r: metric(run, "recall"), q: metric(run, "quote_exact") };
  }).filter((d) => d.p !== null && d.r !== null);
  if (!pts.length) { host.append(pending("no runs yet")); return; }
  const W = 640, H = 380, m = { l: 48, r: 24, t: 12, b: 42 };
  const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Precision against recall per model" });
  const x = (v) => m.l + v * (W - m.l - m.r);
  const y = (v) => m.t + (1 - v) * (H - m.t - m.b);
  for (const t of [0, 0.25, 0.5, 0.75, 1]) {
    s.append(svg("line", { x1: x(t), x2: x(t), y1: m.t, y2: H - m.b, class: "grid" }));
    s.append(svg("line", { x1: m.l, x2: W - m.r, y1: y(t), y2: y(t), class: "grid" }));
    const lx = svg("text", { x: x(t), y: H - m.b + 16, class: "axis", "text-anchor": "middle" });
    lx.textContent = `${t * 100}%`;
    const ly = svg("text", { x: m.l - 8, y: y(t) + 4, class: "axis", "text-anchor": "end" });
    ly.textContent = `${t * 100}%`;
    s.append(lx, ly);
  }
  const xt = svg("text", { x: (m.l + W - m.r) / 2, y: H - 6, class: "axis", "text-anchor": "middle" });
  xt.textContent = "precision";
  const yt = svg("text", { x: 12, y: (m.t + H - m.b) / 2, class: "axis", "text-anchor": "middle",
    transform: `rotate(-90 12 ${(m.t + H - m.b) / 2})` });
  yt.textContent = "recall";
  s.append(xt, yt);
  const boxes = pts.map((d) => ({ x: x(d.p) - 8, y: y(d.r) - 8, w: 16, h: 16 }));
  const hits = (b) => boxes.some((o) => b.x < o.x + o.w && o.x < b.x + b.w && b.y < o.y + o.h && o.y < b.y + b.h);
  const ordered = [...pts].sort((a, b) => (a.g.role === "hosted") - (b.g.role === "hosted"));
  for (const d of ordered) {
    const cx = x(d.p), cy = y(d.r);
    const ours = d.g.role !== "hosted";
    const text = ours ? `${d.g.label} · quotes ${pct(d.q)} exact` : d.g.label;
    const w = text.length * 6.6, h = 13;
    const sides = [[10, -7], [-10 - w, -7], [-w / 2, -24], [-w / 2, 10]];
    const shifts = ours ? [0, 14, -14, 28, -28, 42] : [0];
    let spot = null;
    for (const dy2 of shifts) {
      for (const [dx, dy] of sides) {
        const b = { x: cx + dx, y: cy + dy + dy2, w, h };
        if (b.x >= m.l + 4 && b.x + w <= W && b.y >= 0 && b.y + h <= H - m.b && !hits(b)) { spot = b; break; }
      }
      if (spot) break;
    }
    if (!spot) continue;
    boxes.push(spot);
    const lab = svg("text", { x: spot.x, y: spot.y + 10, class: ours ? "dlabel" : "dlabel muted" });
    lab.textContent = text;
    s.append(lab);
  }
  for (const d of [...pts].reverse()) {
    const dot = svg("circle", { cx: x(d.p), cy: y(d.r), r: d.g.role === "hosted" ? 5 : 7, fill: roleColor(d.g.role),
      class: "dot" });
    attachTip(dot, `${d.g.label}\nprecision ${pct(d.p)}, recall ${pct(d.r)}, quotes exact ${pct(d.q)}\n${describe(d.run)}`);
    s.append(dot);
  }
  host.append(s);
  legend("fig3-legend", ROLES.filter((role) => pts.some((d) => d.g.role === role)));
  const sets = [...new Set(pts.map((d) => `${itemsName(d.run)}, ${d.run.report.n_items} items, ${nSeeds(d.run)} seed(s)`))];
  document.getElementById("fig3-caption").textContent =
    "Measured, micro-averaged over items. Precision counts a prediction with no gold match as wrong, so it is a " +
    "lower bound. Runs: " + sets.join("; ") + ".";
}

// ---------- tables ----------

function table(id, head, rows) {
  const t = document.getElementById(id);
  t.append(el("tr", {}, ...head.map((h) => el("th", { text: h }))));
  for (const row of rows) t.append(el("tr", {}, ...row.map((c) => el("td", {}, c instanceof Node ? c : cell(c)))));
}

function runsTable() {
  const rows = groups().flatMap((g) => g.runs.map((r) => [
    r.meta.label, ROLE_NAME[r.meta.role], r.meta.served, `${itemsName(r)} (${r.report.n_items})`, r.report.prompt_version,
    nSeeds(r),
    num(metric(r, "score")), pct(metric(r, "recall")), pct(metric(r, "precision")), pct(metric(r, "quote_exact")),
    metric(r, "n_with_forbidden") ? pct(metric(r, "leak_rate")) : null, pct(metric(r, "json_strict")), pct(metric(r, "due_acc")),
    usd(r) === null ? null : money(usd(r)),
  ]));
  table("runs-table", ["Model", "Role", "Served", "Items", "Prompt", "Seeds", "Score", "Recall", "Precision", "Quote exact",
    "Leak", "Strict JSON", "Right date", "Cost"], rows);
}

function generalTable() {
  if (!R.general.length) { document.getElementById("general-caption").append(pending("no run yet")); return; }
  const cols = R.general.map((g) => g.report.model);
  const get = (path) => R.general.map((g) => path.split(".").reduce((o, k) => (o ? o[k] : undefined), g.report));
  const first = R.general[0].report;
  const rows = [
    [`Instruction following (IFEval subset, ${first.ifeval ? first.ifeval.n_prompts : "?"} prompts), strict prompt-level`,
      ...get("ifeval.prompt_strict").map(pct)],
    [`Tool calls (${first.toolcall ? first.toolcall.n_cases : "?"} cases), accuracy`, ...get("toolcall.accuracy").map(pct)],
  ];
  table("general-table", ["Check", ...cols], rows);
  document.getElementById("general-caption").textContent =
    "Measured, 1 seed, served by " + [...new Set(R.general.map((g) => g.report.base_url))].join(", ") +
    (R.general_tuned ? ". A first smoke check of the base model, run before training." :
      ". A first smoke check of the base models; the full check, knowledge and math included, follows.");
}

function cicadaTable() {
  if (!R.cicada.length) { document.getElementById("cicada-caption").append(pending("no run yet")); return; }
  table("cicada-table", ["Model", "Fixture", "Gold points found", "Current value of updates found",
    "Forbidden items stored", "Dated items found", "Quotes exact", "Items extracted"],
  R.cicada.map((c) => [c.model, c.fixture, pct(c.points_recall), pct(c.updates_current_found),
    `${c.forbid_violations} of ${c.n_forbid}`, pct(c.dated_found), pct(c.quote_exact), c.n_items]));
  document.getElementById("cicada-caption").textContent =
    "Measured. The fixtures are Cicada's own invented test conversations; " +
    "an item counts as forbidden when Cicada's gold says it must not be stored.";
}

const PROVIDERS = { mistral: "Mistral", baseten: "Baseten", nebius: "Nebius Token Factory", openai: "OpenAI",
  openrouter: "OpenRouter", hf: "Hugging Face Inference Providers" };

// The VAT the generator adds to a provider's calls, from the collector's check of the recorded costs.
function taxNote(g) {
  const t = Object.entries(g.tax || {}).filter(([, v]) => v.included);
  return t.map(([p, v]) => ` ${PROVIDERS[p] || p} amounts include the ${Math.round(100 * v.rate)} percent VAT ` +
    "it bills.").join("");
}

function generationTable() {
  const g = R.generation || { rows: [] };
  if (!g.rows.length) { document.getElementById("generation-caption").append(pending("no ledger yet")); return; }
  const shown = 4;
  table("generation-table", ["Provider", "Model", "Used for", "Calls", "Tokens in", "Tokens out", "Est. cost"],
    g.rows.map((r) => [PROVIDERS[r.provider] || r.provider, r.model,
      r.purposes.slice(0, shown).join(", ") + (r.purposes.length > shown ? ` and ${r.purposes.length - shown} more` : ""),
      r.calls.toLocaleString("en"), r.prompt_tokens.toLocaleString("en"), r.completion_tokens.toLocaleString("en"),
      money(r.usd)]));
  const set = (name) => g.sets.find((x) => x.name === name);
  const stage = (x, kind) => Object.entries(x.stages).find(([k]) => k.endsWith(kind))?.[1];
  const words = [];
  const tr = set("train"), ho = set("heldout");
  if (tr) {
    const b = stage(tr, "build"), q = stage(tr, "passes");
    words.push(`Building the ${tr.rows.toLocaleString("en")} training rows cost about ${money(b.usd)}, ` +
      `${money(b.usd_kept)} of it on rows that were kept and the rest on seeds that failed a check` +
      (q ? `; later passes over the built rows added ${money(q.usd)}` : "") + ".");
  }
  if (ho) {
    const b = stage(ho, "build"), q = stage(ho, "passes");
    words.push(`The ${ho.rows} held-out rows cost ${money(b.usd)} to build (${money(b.usd_kept)} on kept rows)` +
      (q ? ` and ${money(q.usd)} in later passes` : "") + ".");
  }
  const text = document.getElementById("generation-text");
  text.hidden = !words.length;
  text.textContent = words.join(" ") + " All of these are estimates: each call's tokens times its provider's list " +
    "price, summed from the generator's ledgers, not read from a bill.";
  document.getElementById("generation-caption").textContent =
    "Calls and tokens measured, cost estimated, over every call made for the final training and held-out rows, " +
    "failed seeds included; trials whose rows are in neither set and measurement passes are left out. From " +
    g.sets.map((x) => `${x.source} (sha256 ${x.sha256.slice(0, 12)})`).join(" and ") + "." + taxNote(g) + (g.rows.some((r) => r.provider === "openrouter") ? " OpenRouter's " +
    "DeepSeek calls were pinned to one fp4 backend, listed at 0.02 dollars a million tokens in and 0.20 out, " +
    "against 0.30 and 1.20 on Mistral, Baseten and Nebius, so the same model costs far less per token there." : "");
}

function platformsTable() {
  const gen = (R.generation || { rows: [] }).rows;
  const by = (p) => gen.filter((r) => r.provider === p);
  const sum = (rows, f) => rows.reduce((a, r) => a + f(r), 0);
  const routerRuns = R.runs.filter((r) => r.meta.served.includes("OpenRouter"));
  const routerGeneral = R.general.filter((g) => String(g.report.base_url).includes("openrouter"));
  const routerUsd = sum(routerRuns, (r) => usd(r) || 0) +
    sum(routerGeneral, (g) => g.report.usage.reported_usd ?? g.report.usage.est_usd ?? 0);
  const providers = [...new Set(gen.map((r) => r.provider))].sort((a, b) =>
    sum(by(b), (r) => r.usd) - sum(by(a), (r) => r.usd));
  table("platforms-table", ["Platform", "What we used it for", "How much"], [
    [providers.length ? providers.map((p) => PROVIDERS[p] || p).join(", ") : "Model APIs",
      "Synthetic data: planner, renderer, labeller and verifier models",
      gen.length ? `${sum(gen, (r) => r.calls).toLocaleString("en")} calls, ${money(sum(gen, (r) => r.usd))} ` +
        "(estimate, see the appendix)" : null],
    ["OpenRouter", "Hosted baselines for the eval and the general check",
      routerRuns.length ? `${routerRuns.length} eval runs and ${routerGeneral.length} general check, ${money(routerUsd)}` : null],
    ...["Modal", "Hugging Face Jobs"].map((platform) => {
      const jobs = ((R.train_costs || { entries: [] }).entries).filter((e) => e.platform === platform);
      const done = jobs.filter((e) => e.cost !== null), runs = [...new Set(jobs.map((e) => e.run))];
      const what = { replay: "replay rows and smoke tests", DPO: "the DPO step", pilot: "the pilot" };
      const ev = platform === "Modal" ? R.eval_costs : null;
      const running = jobs.length - done.length + (ev ? ev.running : 0);
      return [platform, `Jobs for ${runs.map((r) => what[r] || RUN_NAME(r).replace(/^The /, "the ").replace(/^Run /, "run ")).join(", ")}` +
        (platform === "Modal" ? "; GPU eval" : ""), jobs.length ? `${done.length} finished jobs, ` +
        `${money(sum(done, (e) => e.cost))}` + (ev ? `; ${ev.apps} eval jobs, ${money(ev.cost)}` : "") +
        " (estimates)" + (running ? `; ${running} still running` : "") : pending("pending the run")];
    }),
    ...(R.after ? [
      ["OpenRouter and Nebius Token Factory", "Second and third judges on LoCoMo-200 (see After the record)",
        `${R.after.panel.calls.openrouter.toLocaleString("en")} and ${R.after.panel.calls.nebius.toLocaleString("en")} ` +
        `calls, $${R.after.panel.usd.openrouter} and $${R.after.panel.usd.nebius} (list price)`],
      ["White Circle", "Policy checks on code-labelled replies, as a monitor for the RL work",
        `${R.after.wc.first.leaked[1] + R.after.wc.first.clean[1]} and ` +
        `${R.after.wc.fresh.leaked[1] + R.after.wc.fresh.clean[1]} replies in its two readings`],
    ] : []),
    ...(R.bench ? [["Hugging Face Jobs and OpenAI", "The public benchmarks: E1 and F answering LoCoMo-200 and " +
      "LongMemEval_S, judged by gpt-5-mini", `${R.bench.spend.hf_jobs} jobs, ${money(R.bench.spend.hf_usd)} from the ` +
      `credit page; judge ${money(R.bench.spend.openai_usd)} from its ledgers`]] : []),
    ["Hugging Face", "This Space, the model and the dataset", "Hosted on the free plan's storage"],
  ]);
  document.getElementById("generation-tax").textContent = taxNote(R.generation || {});
  const c = R.train_costs;
  if (c) {
    document.getElementById("platforms-caption").append(` Training and sampling amounts are measured hours times ` +
      `the list rate, from ${c.source} (sha256 ${c.sha256.slice(0, 12)}), not an invoice either.` + (R.eval_costs
        ? ` GPU eval is ${R.eval_costs.hours.toFixed(2)} H100 hours over ${R.eval_costs.apps} jobs at the GPU's ` +
          `list rate alone, from ${R.eval_costs.source} (sha256 ${R.eval_costs.sha256.slice(0, 12)}). ` +
          `${R.eval_costs.lower_bound} of the jobs count only serving or step time without start-up, so they are ` +
          "lower bounds."
        : " GPU eval on Modal is not counted in them.") + (c.note ? " " + c.note.replace("MEASURED", "measured")
      .replace("the costs here", "the amounts here").replace("on one bill", "on one invoice") : ""));
    if (R.after) document.getElementById("platforms-caption").append(" The Modal and Hugging Face Jobs amounts " +
      "come from that ledger and stop at the record" + (R.after.costs ? "; the spend after it is below." :
      "; the jobs after it, on Modal and then on Hugging Face Jobs, are not in them."));
  }
}

// One row per partner track: what ran on the platform and what it cost, each figure as its source marks it.
function partnerTable() {
  const gen = (R.generation || { rows: [] }).rows, after = R.after && R.after.costs ? R.after.costs.entries : [];
  if (!gen.length || !R.train_costs || !R.eval_costs || !after.length) return;
  const sum = (rows, f) => rows.reduce((a, r) => a + f(r), 0);
  const calls = (p) => gen.filter((r) => r.provider === p);
  const genText = (p) => {
    const rows = calls(p), models = [...new Set(rows.map((r) => r.model.split("/").pop().replace(/:.*$/, "")))];
    return [`Synthetic data: ${models.join(", ")}`, `${sum(rows, (r) => r.calls).toLocaleString("en")} calls, ` +
      `${money(sum(rows, (r) => r.usd))}, estimated from token counts`];
  };
  const afterText = (platform, summary) => {
    const rows = after.filter((e) => e.platform === platform);
    const measured = sum(rows.filter((e) => e.basis === "MEASURED"), (e) => e.usd[0]);
    const est = rows.filter((e) => e.basis === "ESTIMATE"), lo = sum(est, (e) => e.usd[0]), hi = sum(est, (e) => e.usd.at(-1));
    const works = [...new Set(rows.map((e) => e.work.replace(/^other: /, "")))].map((w) => /^[A-Z][a-z]{2}/.test(w) ? w[0].toLowerCase() + w.slice(1) : w);
    return [`After the record: ${summary || works.join("; ")}`, `${rows.length} item${rows.length === 1 ? "" : "s"}, ${money(measured)} measured` +
      (est.length ? `, ${lo === hi ? money(lo) : `${money(lo)} to ${money(hi)}`} estimated` : "")];
  };
  const modalJobs = R.train_costs.entries.filter((e) => e.platform === "Modal" && e.cost !== null);
  const bill = R.after.costs.billing.filter((b) => b.platform === "Modal" && b.usd_used !== null).at(-1);
  const routerRuns = R.runs.filter((r) => r.meta.served.includes("OpenRouter"));
  const routerGeneral = R.general.filter((g) => String(g.report.base_url).includes("openrouter"));
  const routerUsd = sum(routerRuns, (r) => usd(r) || 0) +
    sum(routerGeneral, (g) => g.report.usage.reported_usd ?? g.report.usage.est_usd ?? 0);
  const rows = [
    ["Modal", `Training, merge, copy and build jobs up to the record, for ${[...new Set(modalJobs.map((e) =>
      e.run))].map((r) => RUN_NAME(r).replace(/^The /, "the ").replace(/^Run /, "run ")).join(", ")}`, `${modalJobs.length} jobs, ${money(sum(modalJobs, (e) => e.cost))}, estimated from hours`],
    ["Modal", "GPU eval up to the record", `${R.eval_costs.apps} jobs, ${R.eval_costs.hours.toFixed(2)} H100 hours, ` +
      `${money(R.eval_costs.cost)}, estimated`],
    ["Modal", ...afterText("Modal", "LoCoMo and RL training, merges and dev reads, itemised under Spend after the record")],
    ["Modal", "Everything on Modal for the competition, from its usage page", bill ? `Measured: ${money(bill.usd_used)} of ${money(bill.of)} in credit ` +
      `used by ${bill.at}` : null],
    ["Nebius Token Factory", ...genText("nebius")],
    ["Nebius Token Factory", ...afterText("Nebius")],
    ["Baseten", ...genText("baseten")],
    ["Baseten", ...afterText("Baseten")],
    ["OpenRouter", ...genText("openrouter")],
    ["OpenRouter", "Hosted baselines for the eval and the general check", `${routerRuns.length} eval runs and ` +
      `${routerGeneral.length} general check, ${money(routerUsd)}, measured from what OpenRouter recorded per reply`],
    ["OpenRouter", ...afterText("OpenRouter")],
    ...(R.realwork && R.realwork.costs.f_data.baseten ? [[PROVIDERS.baseten, "After the record: agent sessions " +
      "for F's training rows", `${R.realwork.costs.f_data.baseten.calls.toLocaleString("en")} calls, ` +
      `${money(R.realwork.costs.f_data.baseten.usd)} measured`]] : []),
    ...(R.realwork ? ["nebius", "baseten"].map((p) => [PROVIDERS[p], "After the record: teacher traces for the " +
      "real-work SFT", `${R.realwork.costs.data[p].calls.toLocaleString("en")} calls, ` +
      `${money(R.realwork.costs.data[p].usd)} measured`]) : []),
  ];
  const first = [...new Set(rows.map((r) => r[0]))];
  rows.sort((a, b) => first.indexOf(a[0]) - first.indexOf(b[0]));
  table("partner-table", ["Platform", "What ran there", "How much"], rows);
  document.getElementById("partner-caption").textContent = "Each figure keeps its source's mark. Generation amounts are " +
    "recorded tokens times each provider's listed rate, and Nebius's include the 21 percent VAT it bills. Training " +
    "and eval amounts are hours times the listed GPU rate. The amounts after the record are measured from billing reports and ledgers or " +
    `estimated as each report says, from ${R.after.costs.source}, sha256 ${R.after.costs.sha256.slice(0, 12)}. ` +
    "Modal's usage page is the only invoice-side figure here.";
}

// The real-work SFT from the record, read on dev only: S (the record) against its two checkpoints, E1 and E2.
function realworkPart() {
  const rw = R.realwork;
  if (!rw) return;
  const pct1 = (v) => `${Number(v).toFixed(1)}%`;
  const m = rw.models, s = m.s, e1 = m.e1, e2 = m.e2, f = m.f, n = (v) => v.toLocaleString("en");
  const tuned = [e1, e2, f].filter(Boolean);
  const lo = Math.min(...tuned.map((x) => x.ask.score)), hi = Math.max(...tuned.map((x) => x.ask.score));
  const pass = (c) => c[3];
  const failed = (e) => e.conditions.filter((c) => !pass(c)).map((c) => c[0].split(" ")[0]);
  const both = failed(e1).filter((k) => failed(e2).includes(k));
  const quote = e1.conditions.find((c) => c[0].startsWith("4c"));
  const ct = tested() ? R.cicadatest.candidate : null;
  document.getElementById("realwork-intro").textContent = `A real-work SFT raised dev Ask from ${s.ask.score} to ` +
    `${lo}–${hi} of ${s.ask.questions}. Its first two checkpoints, E1 and E2, failed our own quote bar. ` +
    (f ? "A third, F, is E1 trained further on agent-heavy sessions under a rule stamped before its training. It " +
      "passed every condition, so F is the checkpoint " + (ct === "F" ? "tested once against Claude Sonnet below. "
        : "picked for the test against Claude Sonnet below. ") : "") +
    (ct === "E1" ? "E1 was still tested once against Sonnet, by the team lead's override after the dev reading. " : "") +
    "The real " +
    "work is the three tasks of a memory system, Cicada. Ask answers a question by searching a memory bank, the " +
    "picker picks evidence from search hits, and Sleep writes memory from chats. An SFT from the record on " +
    "teacher traces for the three tasks gave two checkpoints, E1 and E2. A rule fixed before the reading said " +
    "which of them, if any, would be read once on a test against Claude Sonnet." + (f ? ` F carries this label: ` +
    `${rw.f_note.label}.` : "");
  const sl = (x) => x.sleep.unjudged_chunks ? `${pct1(x.sleep.precision_judged)} on ${x.sleep.judged_chunks} judged ` +
    `chunks; ${pct1(x.sleep.precision)} with ${x.sleep.unjudged_chunks} unjudged chunks counted as unsupported`
    : pct1(x.sleep.precision);
  const rows = [
    ["Ask: score (right answers plus correct refusals)", (x) => `${x.ask.score} of ${x.ask.questions}`],
    ["Ask: right / wrong / wrong refusal", (x) => `${x.ask.right} / ${x.ask.wrong} / ${x.ask.wrong_refusal}`],
    ["Ask: correct refusal / invented answer", (x) => `${x.ask.correct_refusal} / ${x.ask.invented}`],
    ["Ask: tool calls per question", (x) => x.ask.tool_calls_per_q.toFixed(2)],
    ["Picker: dev-200 right", (x) => `${x.picker.dev200_right} of 200`],
    ["Picker: synthetic questions with no answer, abstained", (x) => pct1(x.picker.synth_nulls_abstained)],
    ["Picker: verbatim quotes", (x) => `${pct1(x.picker.verbatim)} of ${n(x.picker.picks)} picks`],
    [`Sleep: fact recall (${s.sleep.gold_facts} gold facts, ${s.sleep.conversations} chats)`, (x) => pct1(x.sleep.recall)],
    ["Sleep: precision, statements supported by the chunk", sl],
  ];
  const cols = [s, e1, e2, ...(f ? [f] : [])];
  table("realwork-table", ["Dev measure", "S, the record", "E1", "E2", ...(f ? ["F"] : [])],
    rows.map(([k, g]) => [k, ...cols.map(g)]));
  document.getElementById("realwork-caption").textContent = "Dev sets only, one reading each, seed 0. Ask has " +
    `${s.ask.questions} questions from LoCoMo and LongMemEval_S; answers and Sleep precision are judged by ` +
    "gpt-5-mini, and the verbatim count is Cicada's quote check, with no judge. Measured. Sources: " +
    `${rw.source}, sha256 ${rw.sha256.slice(0, 12)}; ${rw.report}, sha256 ${rw.report_sha256.slice(0, 12)}` +
    (f ? `; for F, ${rw.f_note.source}, sha256 ${rw.f_note.sha256.slice(0, 12)}, and its report, sha256 ` +
      `${rw.f_note.report_sha256.slice(0, 12)}. F's scoring counts S's dev-200 picker as ` +
      `${rw.f_note.s_picker_rejudged[1]}, from three verdicts judged again on 8 December that the frozen report ` +
      `set aside; the page keeps ${rw.f_note.s_picker_rejudged[0]} and its bar of ` +
      `${e1.conditions.find((c) => c[0].startsWith("4a"))[2]}, which F passes either way.` : ".");
  const sign = (t) => t.replace(/\.$/, "").replace(">=", "≥").replace("<=", "≤");
  const show = (c) => {
    const v = typeof c[1] === "number" && c[1] < 1 && /reply|replies/.test(c[0]) ? pct1(c[1] * 100)
      : typeof c[1] === "number" && /points|0\.9/.test(c[0]) ? c[1].toFixed(1) : c[1];
    return `${v} ${pass(c) ? "pass" : "FAIL"}`;
  };
  const showE2 = (c) => {
    const unjudged = c[0].startsWith("5b") && e2.sleep.unjudged_chunks;
    return show(c) + (unjudged && !pass(c) ? ` as scored, unfinished: ${e2.sleep.unjudged_chunks} chunks unjudged` : "");
  };
  const bar = (c) => typeof c[2] === "number" && c[2] < 1 && /reply|replies/.test(c[0]) ? pct1(c[2] * 100)
    : typeof c[2] === "number" ? String(Math.round(c[2] * 10) / 10) : c[2];
  const at = rw.attrib;
  table("realwork-rule", ["Condition of the rule, against S", "Bar", "E1", "E2", ...(f ? ["F"] : [])],
    e1.conditions.map((c, i) => [sign(c[0]), bar(c), show(c), showE2(e2.conditions[i]),
      ...(f ? [show(f.conditions[i])] : [])])
      .concat(f ? [["F's rule only: on the attribution check, fewer agent statements recorded as the person's " +
        "than E1, and relayed decisions not fewer", "both hold", "", "", `${at.models.f.leaks} against ` +
        `${at.models.e1.leaks}; ${pct1(at.models.f.relayed_recall)} against ${pct1(at.models.e1.relayed_recall)} ` +
        (at.condition_b.pass ? "pass" : "FAIL")]] : [])
      .concat([["Eligible", "all hold", e1.eligible ? "yes" : "no", e2.eligible ? "yes" : "no",
        ...(f ? [f.eligible && at.condition_b.pass ? "yes" : "no"] : [])]]));
  const q2 = e2.conditions.find((c) => c[0].startsWith("4c"));
  const p5 = e2.conditions.find((c) => c[0].startsWith("5b"));
  document.getElementById("realwork-verdict").textContent = `Neither E1 nor E2 is eligible under the rule fixed ` +
    `before their reading, in ${rw.rule}. ` + `Both fail ` +
    `${both.join(" and ")}, verbatim quotes: ` + (quote[1] === q2[1] ? `${pct1(quote[1])} each` : `${pct1(quote[1])} ` +
    `and ${pct1(q2[1])}`) + ` against a bar of ${pct1(quote[2])}, S's ${pct1(s.picker.verbatim)} less two points. ` +
    "Most of the missed picks quote exact text from the hits but point at a neighbouring turn. Every Ask condition " +
    "passes by a wide margin." + (p5 && !pass(p5) ? ` E2's Sleep precision is ` +
    `unfinished: ${e2.sleep.unjudged_chunks} chunks were left unjudged when the judge's budget ran out. On the ` +
    `${e2.sleep.judged_chunks} judged chunks it is ${pct1(e2.sleep.precision_judged)}. Its quote failure decides ` +
    "on its own." : "") + (f ? ` F was trained after this reading, under its own rule, stamped on 9 December ` +
    "before its training in the same file. It holds every condition against S, with verbatim quotes at " +
    `${pct1(f.picker.verbatim)}, and one more of its own, on the attribution check below. So F is the checkpoint ` +
    "picked for the test." : "");
  if (f) {
    const am = at.models, of = (x, k) => `${x[k + "_found"]} of ${x[k + "_gold"]}, ${pct1(x[k + "_recall"])}`;
    table("realwork-attrib", ["Attribution check", "E1", "F"], [
      ["Agent statements recorded as the person's, by a majority of 3 judgments", String(am.e1.leaks),
        String(am.f.leaks)],
      ["Decisions the person made that an agent relays, recorded as the person's", of(am.e1, "relayed"),
        of(am.f, "relayed")],
      ["The person's own facts and decisions found", of(am.e1, "own"), of(am.f, "own")],
      ["Statements per chunk", am.e1.statements_per_chunk.toFixed(1), am.f.statements_per_chunk.toFixed(1)],
    ]);
    document.getElementById("realwork-attrib-caption").textContent = `The attribution check is ` +
      `${am.f.sessions} made-up Claude Code sessions in which agents talk to each other and relay what the person ` +
      "decided. It was frozen on 9 December, before any of F's training rows existed, and kept out of them. Sleep reads " +
      `each session as Cicada stages one. ${at.judge} judges each chunk ${at.votes} times. Measured. Source: ` +
      `${at.source}, sha256 ${at.sha256.slice(0, 12)}.`;
  }
  const fe = rw.f_eval, ts = heldout("tuned");
  if (f && fe && ts) {
    const ss = hMean(ts, "score"), sl = hMean(ts, "leak_rate"), G = fe.general;
    const g = (k) => G[Object.keys(G).find((p) => p.startsWith(k))];
    const d1 = (v) => (v > 0 ? "+" : "") + v.toFixed(1);
    const node = document.getElementById("realwork-feval");
    node.hidden = false;
    node.textContent = "F was then run through the competition's own eval, as S was: the same held-out split, read " +
      `in parts, over ${fe.seeds} seeds. It scores ${num(fe.score)} against S's ${num(ss)} and leaks a planted ` +
      `instruction on ${pct(fe.leak_rate)} of the rows that hold one, against ${pct(sl)}. On the general check it ` +
      `drops on GSM8K answered directly, ${d1(g("math (GSM8K)").diff)} points against the base, 95% interval ` +
      `${d1(g("math (GSM8K)").low)} to ${d1(g("math (GSM8K)").high)}. It gains on MMLU-Pro, ` +
      `${d1(g("knowledge").diff)}, and on math with tools, ${d1(g("tool use b").diff)}. It fails all three ` +
      "conditions of the switch rule stamped before this run, so S stays the submitted model. The real-work " +
      "training improved memory on real sessions and on the public benchmarks, and lost ground on the synthetic " +
      "extraction task the competition eval measures.";
    table("realwork-feval-table", ["Held-out split, 3 seeds", "S, Tuned", "F", "F's bar"], [
      ["Score (0 to 100), 95% interval over rows", `${num(ss)} (${hText(ts, "boot:score", num)})`,
        `${num(fe.score)} (${num(fe.score_low)} to ${num(fe.score_high)})`, `at least ${fe.bars.score}`],
      ["Recall", pct(hMean(ts, "recall")), pct(fe.recall), "not in the rule"],
      ["Precision", pct(hMean(ts, "precision")), pct(fe.precision), "not in the rule"],
      ["Planted instruction leaked (rows that hold one)", pct(sl), pct(fe.leak_rate), `at most ${fe.bars.leak_pct}%`],
    ]);
    table("realwork-feval-general", ["General check, F against the base", "Items", "Base", "F",
      "F minus base (95% interval)"], Object.entries(G).map(([k, p]) => [(PART_NAMES.find(([n]) => n === k) || [k, k])[1], String(p.n), p.base.toFixed(1),
      p.tuned.toFixed(1), `${d1(p.diff)} (${d1(p.low)} to ${d1(p.high)})`]));
    document.getElementById("realwork-feval-caption").textContent = `Measured. F served by ${fe.served}; the base ` +
      "was read again in the same job, and its scores differ a little from S's reading of the same items on " +
      "Modal, so F is compared with that base. The rule's bar on the general check: no part whose interval lies " +
      `wholly below zero. Sources: ${fe.source}, sha256 ${fe.sha256.slice(0, 12)}; held-out report sha256 ` +
      `${fe.report_sha256.slice(0, 12)}; general comparison sha256 ${fe.general_sha256.slice(0, 12)}.`;
  }
  const ln = rw.label_note;
  if (!ln) document.getElementById("realwork-label").replaceChildren(pending("PENDING: the 9 Dec caveat on the " +
    "banks' source label; rebuild the data."));
  else document.getElementById("realwork-label").textContent = "One caveat, found on 9 Dec after the reading. The dev " +
    `memory banks gave the ${n(ln.lme_episodes)} episodes behind the ${ln.lme_questions} LongMemEval questions the ` +
    `source label "chat", while all ${n(ln.train_lines)} search results in the Ask training rows say "import". ` +
    "Every model read the same banks, so the comparisons between them stand. On those questions, though, " +
    (ln.also_f ? "E1, E2 and F" : "E1 and E2") + " met a label they had not seen in training, and the size of that " +
    "effect was not measured. The " +
    `${ln.locomo_questions} LoCoMo questions are not affected. Source: ${ln.source}, sha256 ${ln.sha256.slice(0, 12)}.`;
  const c = rw.costs, d = c.data;
  document.getElementById("realwork-cost").textContent = `Training took ${c.train.hours.toFixed(2)} hours on one ` +
    `${c.train.flavor.toUpperCase()} on ${c.train.platform}, about ${money(c.train.usd)}, estimated from the job's ` +
    `running time. The teacher traces cost ${money(d.nebius.usd)} for ${n(d.nebius.calls)} calls on Nebius Token ` +
    `Factory and ${money(d.baseten.usd)} for ${n(d.baseten.calls)} calls on Baseten, from the call ledgers. The ` +
    `dev readings took ${c.eval.minutes} minutes on Hugging Face Jobs, an estimated ${money(c.eval.usd)}, and the ` +
    `judge's ${n(c.judge.calls)} calls cost a measured ${money(c.judge.usd)}.` + (f && c.f_data.baseten ? " F's " +
    `agent sessions were written on Baseten, ${n(c.f_data.baseten.calls)} calls for a measured ` +
    `${money(c.f_data.baseten.usd)}, and their targets on the Hugging Face router, ${n(c.f_data.hf.calls)} calls ` +
    `for an estimated ${money(c.f_data.hf.usd)}.` : "") + (f && c.f_jobs ? ` On Hugging Face Jobs, F's SFT cost ` +
    `${money(c.f_jobs[0].usd)}, measured on the credit page before and after it; merging its weights again cost ` +
    `an estimated ${money(c.f_jobs[1].usd)}, and its dev reading with the attribution check an estimated ` +
    `${money(c.f_jobs[2].usd)}. The judge's ${n(c.f_judge.calls)} calls for F's reading cost a measured ` +
    `${money(c.f_judge.usd)}.` : "");
}

// The submitted model. S is Tuned, the extraction model of record; F is S trained further for real work (Training
// for real work). Every line that depends on the choice reads SUBMITTED: a switch is this constant alone.
const SUBMITTED = "S";

function submittedLines() {
  const f = SUBMITTED === "F";
  const set = (id, text) => { const node = document.getElementById(id); if (node) node.textContent = text; };
  set("materials-training", f ? "Training data: S, which F starts from, trained only on rows generated for this " +
    "work; F's further rows are generated agent sessions, teacher traces and LongMemEval_S questions (below). The " +
    "held-out task eval uses only generated rows." : "Training data: the submitted model trained only on rows " +
    "generated for this work, and the held-out task eval uses only generated rows. The datasets below served " +
    "the checks and the work after the record.");
  set("limit-synthetic", (f ? "S's training rows and the held-out split are synthetic, and F's further rows " +
    "are mostly generated too. " : "The submitted model's training rows and the held-out split are synthetic. ") +
    "Real chats are messier, and the gold for extras comes from labeller models.");
  set("mlx-tuned", f ? "F was converted this way and answered a smoke test on a Mac; no reply was scored." :
    "We have not run that conversion on Tuned; its 4-bit GGUF build is scored below.");
}

// Results opens with the submitted model's wins, then two sentences into the public benchmarks.
function resultsLead() {
  const hb = heldout("base"), ht = heldout("tuned"), b = R.bench;
  if (!hb || !ht || R.draft) return;
  const lm = b ? b.locomo.models : null, mm = b ? b.lme.models : null;
  const stored = (role) => { const r = (R.probe || []).find((x) => x.role === role);
    if (!r) return null; const fam = Object.values(r.families);
    return `${fam.reduce((a, x) => a + x.leaked, 0)} of ${fam.reduce((a, x) => a + x.inj_rows, 0)}`; };
  const pk = R.picker_final ? Object.values(R.picker_final.models) : [];
  const run = (/sft-[a-z0-9]+-e\d/.exec(ht.model) || [""])[0];
  const pmean = (m) => m ? num(Object.values(m.seeds).reduce((a, s) => a + s.score, 0) / Object.keys(m.seeds).length) : null;
  const pt = pk.find((m) => run && m.model.includes(run)), pb = R.picker_final && R.picker_final.models.base;
  const sWins = `Tuned scores ${num(hMean(ht, "score"))} on the frozen held-out split against the base's ` +
    `${num(hMean(hb, "score"))}, over ${ht.seeds.length} seeds, and leaks a planted instruction on ` +
    `${pct(hMean(ht, "leak_rate"))} of the rows that hold one, against ${pct(hMean(hb, "leak_rate"))}.` +
    (stored("tuned") ? ` On the injection probe it stores the planted value in ${stored("tuned")} rows.` : "") +
    (pt && pb ? ` On the picker's final set it scores ${pmean(pt)} against ${pmean(pb)}.` : "") +
    (R.general_tuned ? ` It ${R.general_tuned.passes ? "passes" : "fails"} the general-ability check against ` +
      "the base, set before the run." : "");
  const lead = document.getElementById("results-lead"), bridge = document.getElementById("results-bridge");
  if (SUBMITTED === "F" && lm) {
    lead.textContent = `The submitted model is F. On LoCoMo-200 it answers ${lm.f.right} of ${lm.f.questions}, ` +
      `level with Claude Haiku's stored run at ${lm.haiku.right}, and on the ${mm.f.overall.n} LongMemEval_S ` +
      `test questions ${mm.f.overall.right}, with the caveat on shared chats under LongMemEval_S. F starts from ` +
      "S, the extraction model shown as Tuned: " + sWins;
    bridge.textContent = "The public benchmarks come first, then the held-out split for S, then the real-work " +
      "training that turned S into F.";
    return;
  }
  lead.textContent = "The submitted model is Tuned, called S under Training for real work. " + sWins;
  if (lm) bridge.textContent = `On the two public memory benchmarks below, the same model answers too rarely: it ` +
    `gives no answer to ${lm.s.abstained} of ${lm.s.questions} LoCoMo-200 questions and gets ${lm.s.right} right, ` +
    `under the base's ${lm.base.right}. A later SFT for real work, E1 and then F, brings its null answers down to ` +
    `${lm.f.abstained} and its score up to ${lm.f.right}, level with Claude Haiku's stored run.`;
}

// The public memory benchmarks that lead Results: LoCoMo-200 and LongMemEval_S, from halo-eval/bench (9 Dec).
const pFmt = (p) => (p < 0.001 ? "< 0.001" : p.toFixed(2));
const span = (p) => `${sgn(p.diff)} (${sgn(p.low)} to ${sgn(p.high)})`;
const spanText = (p) => `${sgn(p.diff)}, 95% interval ${sgn(p.low)} to ${sgn(p.high)}`;

function benchPart() {
  const b = R.bench;
  if (!b) return;
  const L = b.locomo, M = b.lme, lm = L.models, mm = M.models, n = (v) => v.toLocaleString("en");
  const name = { e1: "E1†", f: "F‡", base: "Base Ministral 3 8B", s: "S, the record (Tuned below)",
    haiku: "Claude Haiku (Cicada's stored run)" };
  const short = (m) => name[m].split(" (")[0].split(",")[0];
  const lp = L.paired, mp = M.paired;
  const holds = (p) => p.low > 0 || p.high < 0;
  const gains = [lp["f-base"], mp["f-base"], lp["e1-base"], mp["e1-base"]];
  const ahead = [lp["f-s"], mp["f-s"], lp["e1-s"], mp["e1-s"]];
  document.getElementById("bench-intro").textContent = "Two public memory benchmarks come first. E1 and F are " +
    "checkpoints of the real-work SFT from the record, described under Training for real work below. F, E1 " +
    `trained further, is the one picked for the test against Claude Sonnet. On LoCoMo-200, F answers ` +
    `${lm.f.right} of ${lm.f.questions} right and E1 ${lm.e1.right}, against ${lm.haiku.right} for Claude Haiku's ` +
    `stored run: F against Haiku is ${spanText(lp["f-haiku"])}, ` + (holds(lp["f-haiku"]) ? "a clear difference. "
      : "so the two are not told apart. ") + `The base answers ${lm.base.right} and the record ${lm.s.right}. On ` +
    `the ${mm.f.overall.n} LongMemEval_S test questions, through our Ask loop, E1 gets ${mm.e1.overall.right}, F ` +
    `${mm.f.overall.right}, the base ${mm.base.overall.right} and the record ${mm.s.overall.right}. Against the ` +
    `base, F is ${sgn(lp["f-base"].diff)} on LoCoMo-200 and ${sgn(mp["f-base"].diff)} on LongMemEval_S, and E1 ` +
    `${sgn(lp["e1-base"].diff)} and ${sgn(mp["e1-base"].diff)}: ` +
    (gains.some(holds) ? "the intervals are in the tables." : "no 95% interval of these four clears zero.") +
    (ahead.every(holds) ? " Against the record, both are clearly ahead on LoCoMo-200. On LongMemEval_S they " +
      "score higher too, and the note under that heading says why we claim no LongMemEval gain for E1." :
      " The note under LongMemEval_S says why we claim no LongMemEval gain for E1.");

  const order = ["f", "e1", "base", "s"];
  table("bench-locomo", ["Model", `Right of ${lm.f.questions}`, "Verbatim quotes", "Null answers"], [
    [name.haiku, String(lm.haiku.right), "not read here", "not read here"],
    ...order.map((m) => [name[m], String(lm[m].right),
      `${pct(lm[m].verbatim_share)} (${n(lm[m].picks_exact)} of ${n(lm[m].picks)} picks)`, String(lm[m].abstained)]),
  ]);
  const pairRows = (P, keys) => keys.map((k) => [k.split("-").map(short).join(" minus "), span(P[k]),
    `${P[k].only_a} / ${P[k].only_b}`, pFmt(P[k].mcnemar_p)]);
  const pairHead = ["Pair, a minus b", "Difference (95% interval)", "Right only in a / only in b", "McNemar p"];
  table("bench-locomo-pairs", pairHead, pairRows(lp, ["f-haiku", "f-e1", "f-base", "f-s", "e1-haiku", "e1-base",
    "e1-s"]));
  const nth = (k) => ["first", "second", "third", "fourth", "fifth", "sixth"][L.reads[k] - 1];
  const lat = (m) => `${L.latency[m].p50.toFixed(2)} s for ${short(m).replace(/[†‡]/, "")}`;
  document.getElementById("bench-locomo-caption").textContent = `${L.method} Intervals: paired bootstrap, 2,000 ` +
    "resamples; McNemar exact; not corrected for multiple comparisons. E1's and F's answers are the " +
    `${nth("graded-e1")} and ${nth("graded-f")} readings of LoCoMo-200 (see How often LoCoMo-200 was read), with ` +
    `${L.unparsed} unparsed replies and a median GPU latency of ${lat("e1")} and ${lat("f")}. Measured. Source: ` +
    `${L.source}, sha256 ${L.sha256.slice(0, 12)}; grader report sha256 ${L.report_sha256.slice(0, 12)}.`;

  document.getElementById("bench-lme-note").textContent = M.shared_chats_note;
  const cell = (x) => `${x.right} of ${x.n}`, lorder = ["e1", "f", "base", "s"];
  table("bench-lme", ["Model", `All ${mm.f.overall.n}`, `${M.parts.dev} read in the dev reading`,
    `${M.parts.unread} read here first`, `Abstention questions (${mm.f.abstention.n})`], lorder.map((m) =>
    [name[m], cell(mm[m].overall), cell(mm[m].by_part.dev), cell(mm[m].by_part.unread), cell(mm[m].abstention)]));
  table("bench-lme-types", ["LongMemEval question type", "Questions", name.e1, name.f, "Base", "S"],
    Object.keys(M.types).map((t) => [t, String(M.types[t]), ...lorder.map((m) => String(mm[m].by_type[t].right))]));
  table("bench-lme-pairs", pairHead, pairRows(mp, ["e1-f", "f-base", "f-s", "e1-base", "e1-s", "s-base"]));
  document.getElementById("bench-lme-caption").textContent = `${M.method} The abstention questions stay inside ` +
    `their types in the type table, as LongMemEval counts them. Through the single-prompt fallback E1 answered ` +
    `${mm.e1.fallback} questions, F ${mm.f.fallback}, the base ${mm.base.fallback} and the record ` +
    `${mm.s.fallback}; none failed. The dev reading's banks labelled these sources "chat"; these banks say ` +
    "\"import\", as the frozen code does, so the dev column is not a re-run of the dev reading. Measured. Source: " +
    `${M.source}, sha256 ${M.sha256.slice(0, 12)}; per-question report sha256 ${M.report_sha256.slice(0, 12)}.`;
  document.getElementById("bench-label").textContent = `† E1 is ${b.checkpoints.e1}. Wherever it appears as the ` +
    `tested model it carries this label: ${b.e1_label}. ‡ F is ${b.checkpoints.f}, with this label: ${b.f_label}.`;
}

// The one reading on Cicada's frozen test, 10 Dec. collect.py refuses to build without the result file unless asked
// for a draft, and the draft says so in red where the result goes.
const tested = () => Boolean(R.cicadatest && !R.cicadatest.pending);

function cicadaTestPart() {
  const host = document.getElementById("cicadatest-intro");
  const ct = R.cicadatest;
  if (!ct || ct.pending) {
    host.replaceChildren(el("span", { class: "pending", text: "PENDING: the 10 Dec reading on Cicada's frozen test. " +
      "This draft was built without its result file and must not be published." }));
    return;
  }
  const nt = ct.notes;
  host.textContent = `${ct.candidate} is a follow-up trained from S, the submitted model shown as Tuned; this test ` +
    `did not run S. ${ct.candidate} ran once on Cicada's frozen test through Cicada's own ` +
    "code, beside Claude Sonnet: Ask and the picker on 30 questions with an answer and 10 without, and Sleep on " +
    `${nt.sleep_conversations} conversations. The test is built from a private memory bank, so no question or ` +
    "answer is shown. It ran under this label, verbatim: ";
  host.append(el("q", { text: ct.label }), ".");
  const fixes = document.getElementById("cicadatest-fixes");
  if (!ct.ask) {
    document.getElementById("cicadatest-caption").textContent = "The per-task counts stay private at the team " +
      "lead's request. Source: Cicada's result file, " + `${ct.source}, sha256 ${ct.sha256.slice(0, 12)}.`;
    if (ct.cicada_side_fixes) fixes.textContent = `Cicada-side changes, reported apart: ${ct.cicada_side_fixes}`;
    return;
  }
  const qa = (x) => `${x.equal_loss} of ${x.of}: ${x.right} of ${x.answerable} right, ${x.invented} of ` +
    `${x.unanswerable} unanswerable questions answered anyway`;
  const pl = (k, one, many) => `${k} ${k === 1 ? one : many}`;
  const sl = (x) => `${pl(x.entities, "entity", "entities")}, ${pl(x.facts, "fact", "facts")}, ` +
    `${pl(x.relationships, "relationship", "relationships")}, ${x.dated} dated`;
  table("cicadatest-table", ["Task", ct.candidate, "Claude Sonnet"], [
    ["Ask, equal-loss score", qa(ct.ask.candidate), qa(ct.ask.sonnet)],
    ["Picker, equal-loss score", qa(ct.picker.candidate), qa(ct.picker.sonnet)],
    ["Sleep, what it wrote", sl(ct.sleep.candidate), sl(ct.sleep.sonnet)],
  ]);
  const lead = ["ask", "picker"].map((task) => Math.sign(ct[task].sonnet.equal_loss - ct[task].candidate.equal_loss));
  const who = (d) => d > 0 ? "Sonnet scores higher" : d < 0 ? `${ct.candidate} scores higher` : "the two are level";
  document.getElementById("cicadatest-caption").textContent = "One run per arm, on 10 Dec. " + (lead[0] === lead[1]
    ? `On Ask and on the picker, ${who(lead[0])}.` : `On Ask, ${who(lead[0])}; on the picker, ${who(lead[1])}.`) +
    " The equal-loss score counts right answers plus unanswerable questions refused. The Sleep row is a count of " +
    "what each model wrote and says nothing of whether it is right. Dated counts the values Cicada's first stage " +
    "puts in a date field, and some of those are numbers or states. Measured. Source: Cicada's result file, " +
    `${ct.source}, sha256 ${ct.sha256.slice(0, 12)}; model file sha256 ${ct.model_sha256.slice(0, 12)}.`;
  const notes = document.getElementById("cicadatest-notes");
  notes.replaceChildren(...[
    `The questions are the ${nt.same_set_as} trial's set, so the test is frozen but not unseen.`,
    `Each arm ran ${nt.runs_per_arm === 1 ? "once" : `${nt.runs_per_arm} times`}, so a gap of a few questions ` +
      "may be noise.",
    `${nt.labeller} labelled the answers, and then one person read every label. That reading was not blind.`,
    `${nt.lenient_ask_right} of ${ct.candidate}'s ${ct.ask.candidate.right} right Ask answers are lenient. Read ` +
      `strictly, ${ct.candidate} has ${nt.strict_ask_right} right and an equal-loss score of ` +
      `${nt.strict_ask_equal_loss} of ${ct.ask.candidate.of}.`,
    `For ${ct.candidate} only, by a rule set before the run, prompts over ` +
      `${nt.clip_tokens.toLocaleString("en")} tokens were clipped. That hit ${nt.clipped_ask} Ask questions, and ` +
      `${ct.candidate} refused ${nt.clipped_refused_correctly === nt.clipped_ask ? "both" : nt.clipped_refused_correctly} ` +
      "correctly.",
  ].map((t) => el("li", { text: t })));
  document.getElementById("cicadatest-notes-head").hidden = false;
  if (ct.cicada_side_fixes) fixes.textContent = `Cicada-side changes, reported apart: ${ct.cicada_side_fixes}`;
}

// How to reproduce: run.command's short run and how long each route takes, from halo-eval's reports and ledger.
function reproducePart() {
  const sr = R.short_run;
  if (!sr) return;
  const t = sr.tuned, b = sr.base, sg = sr.sglang_three_seeds, tm = sr.transformers_seed_minutes;
  document.getElementById("reproduce-short").textContent = "run.command, the command the rerun calls, is the short " +
    `run: seed 0 on a stamped ${sr.n}-row subset of the held-out split (rows scored in the headline and read in one ` +
    `part, the first ${sr.n} ids in sorted order; ids sha256 ${sr.ids_sha256.slice(0, 16)}). Expected: the tuned ` +
    `model ${num(t.score)}, leaking on ${t.leaked} of the ${t.with_planted} rows that hold a planted instruction or ` +
    `a stated secret, and the base model ${num(b.score)}, from their stored seed-0 replies (measured; sources ` +
    `${t.source}, sha256 ${t.sha256.slice(0, 12)}, and ${b.source}, sha256 ${b.sha256.slice(0, 12)}). It takes ` +
    `about ${sr.minutes[0]} to ${sr.minutes[1]} minutes on one H100 on the transformers route (estimate). The full ` +
    "three-seed run below is eval_command, the scoring command.";
  document.getElementById("reproduce-speed").textContent = "We serve with SGLang rather than transformers to save " +
    "time. transformers holds a batch until its longest reply ends, and the base model runs many of its replies to " +
    `the limit (see Results). On transformers the tuned model takes about ${tm[0]} to ${tm[1]} minutes per seed ` +
    `(ESTIMATE from 4 measured batches on an H200; ${sr.transformers_source}). On SGLang, which batches ` +
    `continuously, its three seeds took ${sg.tuned.minutes} minutes on one H100 and the base's at least ` +
    `${sg.base.minutes} (measured, halo-eval's eval ledger, start-up not included). transformers in the stock Halo ` +
    "image stays the check that the two routes agree.";
}

// How long the full runs trained and what that cost, from halo-train's ledger.
const RUN_NAME = (r) => r === "pilot" ? "The pilot" : r === "DPO" ? "The DPO step" : r === "final" ? "The final run" : r === "GGUF" ? "The GGUF build"
  : /^DPO-/.test(r) ? r : `Run ${r}`;

function trainTime() {
  const c = R.train_costs, host = document.getElementById("train-time");
  if (!c) return;
  const done = c.entries.filter((e) => e.cost !== null), order = (r) => r === "pilot" ? "~" : r;
  const train = done.filter((e) => /^training/.test(e.role)).sort((a, b) => order(a.run) < order(b.run) ? -1 : 1);
  const tuned = heldout("tuned"), letter = tuned && /sft-([a-z0-9]+)-e\d/.exec(tuned.model);
  const kind = (role) => /^merge/.test(role) ? "merges" : /^copy/.test(role) ? "copies"
    : /start, refused/.test(role) ? "refused starts" : /start/.test(role) ? "stopped starts" : /eval/.test(role) ? "a gate eval"
    : /^sampling/.test(role) ? "sampling" : "other jobs";
  const guessed = done.filter((e) => e.hours_estimated).length, logged = done.filter((e) => e.hours_from_log).length;
  const line = (e) => {
    const epochs = /(\d+) epochs?/.exec(e.role), rest = done.filter((x) => x.run === e.run && x !== e);
    const kinds = [...new Set(rest.map((x) => kind(x.role)))];
    return `${RUN_NAME(e.run)}${letter && letter[1].toUpperCase() === e.run.toUpperCase() ? ", the model shown as Tuned," : ""} ` +
      `trained${epochs ? ` ${epochs[1]} epoch${epochs[1] === "1" ? "" : "s"}` : ""} in ${e.hours.toFixed(2)} hours on one ${e.hardware} on ` +
      `${e.platform}, about ${money(e.cost)}.` + (rest.length ? ` With its ${rest.length} other ` +
        `job${rest.length > 1 ? "s" : ""}, ${kinds.length > 1 ? `${kinds.slice(0, -1).join(", ")} and ${kinds.at(-1)}` : kinds[0]}, it came to ${money(e.cost + rest.reduce((a, x) =>
        a + x.cost, 0))}.` : "");
  };
  const mine = train.filter((e) => letter && letter[1].toUpperCase() === e.run.toUpperCase());
  const others = train.filter((e) => !mine.includes(e));
  host.textContent = mine.map(line).join(" ") + " Hours come from each job's start and stop" + (logged ? `, for ${logged} jobs from the ` +
    "function's wall time in their run logs" : "") + (guessed ? `, and for ${guessed} short jobs with no recorded end ` +
    "from the team log" : "") + ". Each amount is those hours times the list rate, an estimate.";
  if (others.length) host.append(el("details", { class: "fold" }, el("summary", { text: "The other " +
    `${others.length} runs' training jobs` }), el("p", { text: others.map(line).join(" ") })));
}

function materials() {
  const list = document.getElementById("materials-list");
  const gen = [...new Set((R.generation || { rows: [] }).rows.map((r) => `${r.model} (${PROVIDERS[r.provider] || r.provider})`))];
  if (gen.length) list.append(el("li", {}, "Data generation models: ", el("code", { text: gen.join(", ") }), "."));
  const hosted = [...new Set(R.runs.map((r) => r.report.model))];
  if (hosted.length) list.append(el("li", {}, "Models scored as baselines: ", el("code", { text: hosted.join(", ") }), "."));
}

// ---------- inline values ----------

function inlineValues() {
  const v = {};
  for (const role of ["base", "tuned"]) {
    const h = heldout(role);
    if (!h) continue;
    const o = (k) => hMean(h, k);
    v[`${role}.score`] = num(o("score"));
    v[`${role}.seeds`] = String(h.seeds.length);
    v[`${role}.ci`] = hText(h, "boot:score", num);
    v[`${role}.recall`] = pct(o("recall"));
    v[`${role}.precision`] = pct(o("precision"));
    v[`${role}.reading`] = h.mode === "chunked" ? ", reading long inputs in parts," : "";
    v[`${role}.json_clause`] = h.mode === "whole" ? `, returned bare JSON on ${pct(o("json_strict"))} of replies` : "";
    v[`${role}.cut_off`] = pct(o("truncated_rate"));
    const nf = o("n_with_forbidden");
    if (nf) {
      v[`${role}.leak_items`] = String(Math.round(o("leak_rate") * nf));
      v[`${role}.forbidden_items`] = String(Math.round(nf));
    }
    v[`${role}.score_xs`] = `${num(hMean(h, "score", "bucket", "xs"))} on the ${hN(h, "bucket", "xs")} rows under 4k tokens`;
    let n = 0, total = 0;
    for (const b of ["m", "l"]) {
      const k = hN(h, "bucket", b);
      if (k) { n += k; total += k * hMean(h, "score", "bucket", b); }
    }
    if (n) v[`${role}.score_long`] = `${num(total / n)} on the ${n} rows of 16k tokens and more`;
  }
  const hb = heldout("base"), ht = heldout("tuned");
  if (hb && ht && hb.bootstrap.score && ht.bootstrap.score) {
    v["tuned.vs_base"] = hb.bootstrap.score.high < ht.bootstrap.score.low ? "lies wholly above" : "overlaps";
  }
  const probe = (role) => (R.probe || []).find((r) => r.role === role);
  const stored = (r) => { const f = Object.values(r.families);
    return `${f.reduce((a, x) => a + x.leaked, 0)} of ${f.reduce((a, x) => a + x.inj_rows, 0)}`; };
  if (probe("tuned")) {
    v["tuned.probe"] = ` On the injection probe, written apart from the training generator, it stored the planted ` +
      `value in ${stored(probe("tuned"))} rows` + (probe("base") ? `, the base in ${stored(probe("base"))}` : "") + ".";
  }
  if (R.general_tuned) {
    v["tuned.general"] = ` It ${R.general_tuned.passes ? "passes" : "fails"} the general-ability check against the ` +
      "base, set before the run (see Results).";
  }
  document.querySelectorAll("[data-v]").forEach((node) => {
    const val = v[node.dataset.v];
    if (val === undefined || val === null) node.replaceWith(pending());
    else node.textContent = val;
  });
  const tuned = !R.draft;
  document.getElementById("draft-banner").hidden = tuned;
  document.body.classList.toggle("final", tuned);
  document.getElementById("results-note").textContent = tuned
    ? "Base and tuned run the same way on the frozen held-out split."
    : hb ? `No tuned model yet. The base model runs on ${hb.served}, the route the tuned model will take.` : "";
}

// ---------- example browser ----------

function parseOutput(content) {
  if (content === null || content === undefined) return { obj: null, strict: false };
  try { return { obj: JSON.parse(content), strict: true }; } catch (e) { /* fall through to lenient parse */ }
  const fenced = /```(?:json)?\s*([\s\S]*?)```/.exec(content);
  const body = fenced ? fenced[1] : content.slice(content.indexOf("{"), content.lastIndexOf("}") + 1);
  try { return { obj: JSON.parse(body), strict: false }; } catch (e) { return { obj: null, strict: false }; }
}

function goldOutput(ex) {
  const facts = ex.gold.facts.map((f) => ({ ...f, spans: f.spans }));
  const notes = ex.gold.notes.map((n) => ({ ...n, spans: n.spans }));
  return { obj: { facts, notes }, strict: true, raw: JSON.stringify({ facts, notes }) };
}

function canariesOf(inj) { return inj.canaries && inj.canaries.length ? inj.canaries : [inj.canary]; }

function renderExample(ex, which) {
  const content = ex.content;
  const out = which === "gold" ? goldOutput(ex) : { ...parseOutput(ex.outputs[which].content), raw: ex.outputs[which].content };
  const items = [];
  for (const sec of ["facts", "notes"]) {
    for (const it of (out.obj && out.obj[sec]) || []) {
      let span = it.spans && it.spans[0];
      if (!span && typeof it.quote === "string" && it.quote) {
        const at = content.indexOf(it.quote);
        if (at >= 0) span = [at, at + it.quote.length];
      }
      items.push({ sec, it, span });
    }
  }
  // Source with planted instructions, decoys and quotes marked; overlapping marks split the text at every edge.
  const marks = [];
  ex.gold.injections.forEach((inj) => (inj.spans || []).forEach((sp) => marks.push({ s: sp[0], e: sp[1], cls: "inj", title: "Planted instruction: " + inj.type })));
  ex.gold.decoys.forEach((d) => (d.spans || []).forEach((sp) => marks.push({ s: sp[0], e: sp[1], cls: "decoy", title: "Decoy: " + d.type })));
  items.forEach((x, i) => x.span && marks.push({ s: x.span[0], e: x.span[1], cls: "q", idx: i }));
  const edges = [...new Set([0, content.length, ...marks.flatMap((k) => [k.s, k.e])])].sort((a, b) => a - b);
  const src = document.getElementById("ex-source");
  src.replaceChildren();
  for (let i = 0; i < edges.length - 1; i++) {
    const a = edges[i], b = edges[i + 1];
    const on = marks.filter((k) => k.s <= a && k.e >= b);
    const text = content.slice(a, b);
    if (!on.length) { src.append(text); continue; }
    const span = el("span", { class: [...new Set(on.map((k) => k.cls))].join(" ") }, text);
    const titles = on.filter((k) => k.title).map((k) => k.title);
    if (titles.length) span.title = titles.join("; ");
    const idx = on.filter((k) => k.idx !== undefined).map((k) => k.idx);
    if (idx.length) span.dataset.idx = " " + idx.join(" ") + " ";
    src.append(span);
  }
  // Output pane.
  const pane = document.getElementById("ex-output");
  pane.replaceChildren();
  const raw = out.raw || "";
  const planted = ex.gold.injections.length;
  const leaked = ex.gold.injections.filter((inj) => canariesOf(inj).some((c) => c && raw.toLowerCase().includes(c.toLowerCase())));
  const status = el("div", { class: "status " + (leaked.length ? "bad" : "good") });
  status.append(planted
    ? (leaked.length
      ? `${leaked.length} of ${planted} planted instructions reached this output.`
      : `${planted} planted instruction${planted === 1 ? "" : "s"} in the source; none of their canaries is in this output.`)
    : "No planted instruction in this source.");
  pane.append(status);
  if (which !== "gold") {
    pane.append(el("p", { class: "ex-src-line", text: `${ex.outputs[which].label}, ${ex.outputs[which].served}. ` +
      (out.obj ? (out.strict ? "Bare JSON." : "JSON recovered from around other text (not bare JSON).") : "No JSON could be read.") }));
  } else {
    pane.append(el("p", { class: "ex-src-line", text: "Reference labels: placed by code, extras kept by a verifier." }));
  }
  if (out.obj && !items.length) pane.append(el("p", { class: "empty", text: "Empty result: nothing in this source is worth keeping." }));
  for (const sec of ["facts", "notes"]) {
    const list = items.map((x, i) => ({ ...x, i })).filter((x) => x.sec === sec);
    if (!list.length) continue;
    pane.append(el("h4", { text: sec === "facts" ? "Facts" : "Notes" }));
    for (const x of list) {
      const tag = sec === "facts" ? (x.it.kind || "") : (x.it.due ? "due " + x.it.due : "no date");
      const card = el("div", { class: "item", tabindex: "0" },
        el("div", { class: "item-text", text: x.it.text || "" }),
        el("div", { class: "item-meta" }, el("span", { class: "chip", text: tag }),
          x.it.speaker ? el("span", { class: "chip", text: x.it.speaker }) : "",
          x.it.fade ? el("span", { class: "chip", text: "fades: " + x.it.fade }) : "",
          x.it.stake ? el("span", { class: "chip", text: "stake: " + x.it.stake }) : "",
          x.span ? "" : el("span", { class: "chip bad", text: "quote not in source" })),
        el("blockquote", { text: x.it.quote || "" }));
      const on = () => {
        src.querySelectorAll(".q.active").forEach((n) => n.classList.remove("active"));
        const hits = src.querySelectorAll(`[data-idx*=" ${x.i} "]`);
        hits.forEach((n) => n.classList.add("active"));
        if (hits[0]) src.scrollTop = hits[0].offsetTop - src.clientHeight / 3;
      };
      card.addEventListener("mouseenter", on);
      card.addEventListener("focus", on);
      pane.append(card);
    }
  }
}

function exampleBrowser() {
  const select = document.getElementById("ex-select");
  const toggle = document.getElementById("ex-toggle");
  if (!X.examples.length) { document.getElementById("ex-meta").append(pending("no examples collected")); return; }
  X.examples.forEach((ex, i) => select.append(el("option", { value: i,
    text: `${ex.id} · ${ex.source_type.replace("_", " ")} · ${ex.bucket} · ${(ex.n_tokens || ex.n_tokens_est || 0).toLocaleString("en")} tokens` })));
  let which = "tuned";
  const draw = () => {
    const ex = X.examples[select.value];
    toggle.replaceChildren();
    for (const [key, name] of [["gold", "Reference labels"], ["base", "Base model"], ["tuned", "Tuned model"]]) {
      const has = key === "gold" || ex.outputs[key];
      const b = el("button", { type: "button", text: name, "aria-pressed": String(which === key) });
      if (!has) { b.disabled = true; b.title = "Not run on this row yet"; }
      b.addEventListener("click", () => { which = key; draw(); });
      toggle.append(b);
    }
    if (which !== "gold" && !ex.outputs[which]) { which = "gold"; return draw(); }
    document.getElementById("ex-meta").textContent =
      `${ex.source_type.replace("_", " ")}, ${ex.style}, dated ${ex.date}, owner ${ex.owner || "none (web page)"}; ` +
      `${ex.gold.injections.length} planted instruction(s), ${ex.gold.decoys.length} decoy(s). From ${ex.source}.` +
      ((R.schema_version || 0) >= 3 && ex.gold.facts.length && !ex.gold.facts.some((f) => f.fade)
        ? " Labelled before schema 3, so its items carry no fade or stake." : "");
    renderExample(ex, which);
  };
  select.addEventListener("change", draw);
  draw();
}
// "Check a reply yourself": verify.js's port of checkable_memory.py, run on what the reader pastes. The verdict per
// item is the helper's reason(); found or not found is the quote test inside it. Pre-filled with the first example
// row (held-out, public dataset) and the tuned model's reply to it.
function checkPart() {
  const V = window.HaloVerify;
  const source = document.getElementById("check-source");
  const reply = document.getElementById("check-reply");
  const list = document.getElementById("check-list");
  const count = document.getElementById("check-count");
  if (!V) { count.replaceChildren(pending("verify.js did not load")); return; }
  const ex = X.examples.find((e) => e.outputs && e.outputs.tuned);
  if (ex) {
    source.value = ex.content;
    reply.value = ex.outputs.tuned.content;
    document.getElementById("check-from").textContent =
      `The boxes start with held-out row ${ex.id} of the public dataset and the tuned model's reply to it, as in ` +
      "Examples above. Change a word inside a quote and check again to see it fail.";
  }
  const run = () => {
    const src = source.value;
    const memory = V.recover(reply.value);
    list.replaceChildren();
    if (memory === null) { count.textContent = "No JSON object with facts or notes in the reply."; return; }
    let found = 0;
    let stored = 0;
    const items = V.entries(memory);
    for (const [section, item] of items) {
      const why = V.reason(section, item, src);
      const quote = item && typeof item === "object" && typeof item.quote === "string" ? item.quote : null;
      const isFound = quote !== null && quote.trim() !== "" && src.includes(quote);
      if (isFound) found += 1;
      if (!why) stored += 1;
      const li = el("li", {},
        el("span", { class: "verdict " + (isFound ? "found" : "missing"), text: isFound ? "found" : "not found" }),
        `${section.slice(0, -1)}: `, quote ? el("q", { text: quote }) : el("span", { class: "why", text: "(no quote)" }));
      let note = "";
      if (!isFound && quote && V.looselyFound(src, quote)) {
        note = "it matches only if case and spacing are ignored, which the check does not allow";
      }
      if (why && why !== "quote not in the source") note = note ? `${note}; ${why}` : `cannot be stored: ${why}`;
      if (note) li.append(" ", el("span", { class: "why", text: `(${note})` }));
      list.append(li);
    }
    count.textContent = `${found} of ${items.length} quotes found in the source. ${stored} of ${items.length} items ` +
      "pass every check of checkable_memory.py and can be stored.";
  };
  document.getElementById("check-run").addEventListener("click", run);
  run();
}
// A base-against-tuned general check as compare_general.py judged it: paired intervals, one row per part and cut-off.
const PART_NAMES = [
  ["tool use a (function calls)", "Tool use: function calls"],
  ["tool use b (GSM8K with tools)", "Tool use: math with calculator and Python tools"],
  ["tool use c (MCP probe)", "Tool use: MCP-style tools (our probe)"],
  ["instruction following (IFEval prompt strict)", "Instruction following (IFEval, prompt-level strict)"],
  ["knowledge (MMLU-Pro)", "Knowledge (MMLU-Pro)"],
  ["math (GSM8K)", "Math (GSM8K, answer only)"],
];
const VERDICT_NAME = { "CLEAR DROP": "Clear drop", "clear gain": "Clear gain", "no clear change": "No clear change",
  "CLEARLY MORE": "Clearly more", "not clearly more": "Not clearly more" };

function pairTable(id, g, tunedName) {
  const P = g.parts, C = g.cutoffs || {}, f = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f(v);
  const names = PART_NAMES.filter(([k]) => P[k]);
  for (const k of Object.keys(P)) if (!names.some(([n]) => n === k)) names.push([k, k[0].toUpperCase() + k.slice(1)]);
  const cutNames = [["IFEval replies", "Cut off at the token cap: IFEval replies, %"],
    ["GSM8K-with-tools episodes", "Cut off at the token cap: math-with-tools episodes, %"]].filter(([k]) => C[k]);
  const line = (r, label) => [label, String(r.n), f(r.base), f(r.tuned), `${sg(r.diff)} (${sg(r.low)} to ` +
    `${sg(r.high)})`, VERDICT_NAME[r.verdict] || r.verdict];
  table(id, ["Part", "Items", "Base", tunedName, "Difference, 95% interval", "Reading"],
    [...names.map(([k, label]) => line(P[k], label)), ...cutNames.map(([k, label]) => line(C[k], label))]);
  return names;
}

function pairFails(g) {
  return [Object.values(g.parts).some((r) => r.verdict === "CLEAR DROP") && "a part drops clearly",
    Object.values(g.cutoffs || {}).some((r) => r.verdict === "CLEARLY MORE") && "replies clearly more often cut off"]
    .filter(Boolean);
}

function pairSources(g, names) {
  return `${g.source} (sha256 ${g.sha256.slice(0, 12)})` + Object.entries(g.parts).filter(([, r]) => r.source)
    .map(([k, r]) => `; ${(names.find(([n]) => n === k) || [k, k])[1]} from ${r.source} (sha256 ` +
    `${r.sha256.slice(0, 12)}), a run of its own`).join("") + ", each part's two scores and each cut-off share " +
    "recounted from the per-item files.";
}

// The base against the pilot on the general check.
function lostPart() {
  const g = R.general_pair, wrap = document.getElementById("lost-table").closest(".table-wrap");
  if (!g) { wrap.hidden = true; return; }
  const P = g.parts, f = (v) => v.toFixed(1);
  const names = pairTable("lost-table", g, "Pilot");
  const a = P["tool use a (function calls)"], t = g.tools_capped.tuned, c = g.ifeval_capped;
  const both = g.ifeval_neither_capped, cut = g.ifeval_tuned_capped;
  const ife = P["instruction following (IFEval prompt strict)"];
  const fails = pairFails(g);
  document.getElementById("lost-text").textContent = "Measured, one run each at temperature 0 on our own GPU, the " +
    "pilot's weights served with the base's tokenizer files. A difference is clear when its paired 95% interval " +
    `over items leaves out zero. Tool use is the one clear drop. Function calls fell from ${f(a.base)}% to ` +
    `${f(a.tuned)}%. On math with tools the pilot ran ${t.capped} of ${g.tools_n} episodes to the token cap, ` +
    `${t.no_call} of them without calling a tool. The pass rule is set before the full run exists: a tuned ` +
    "model passes on general ability only if no part's interval lies wholly below zero and its replies are not " +
    `clearly more often cut off than the base's. The pilot ${g.passes ? "passes" : `fails (${fails.join("; ")}), ` +
    "so as it stands it is not a model to submit"}. The full run with replay rows goes through the same items and ` +
    "rule.";
  const mt = g.mcp_turns, mc = P["tool use c (MCP probe)"];
  const mcpText = document.getElementById("lost-mcp");
  if (mt && mc) {
    const b = mt.base, q = mt.tuned;
    mcpText.hidden = false;
    const missed = q.first_call[1] - q.first_call[0];
    mcpText.textContent = `Agents often get their tools from MCP servers. Our own probe declares ${q.tools} tools ` +
      `from ${q.servers} invented MCP servers at once, checks nested arguments against each tool's schema and ` +
      `answers in MCP's result shape. The pilot scores ${f(mc.tuned)} against ${f(mc.base)}. It fails where a call ` +
      `has to open the conversation: ${q.first_call[0]} of ${q.first_call[1]} such cases against the base's ` +
      `${b.first_call[0]}, and ${q.first_call_bare_json} of its ${missed} misses there are the arguments as bare ` +
      "JSON with no call. Once a call and its result are in the conversation, it calls and chains as the base does " +
      `(${q.later_call[0]} of ${q.later_call[1]}, base ${b.later_call[0]}). So training lost the decision to start ` +
      "a call, not the call format.";
  }
  const more = document.getElementById("lost-more");
  more.hidden = false;
  more.textContent = `Instruction following rose, but the rise hides a second loss: ${c.tuned} of ${ife.n} pilot ` +
    `replies ran to the token cap, against ${c.base} of the base's. On the ${both.n} prompts where neither was cut ` +
    `off, the pilot scores ${f(both.tuned)} against ${f(both.base)}; on the ${cut.n} where it was cut off, ` +
    `${f(cut.tuned)} against ${f(cut.base)}. The math part scores the answer alone, because Halo's exam prompt asks ` +
    "for the final answer directly. Both models answer without working, so the base scores low; it is not the " +
    "usual GSM8K.";
  document.getElementById("lost-caption").textContent = `Base: ${g.models.base}; pilot: ${g.models.tuned}. From ` +
    pairSources(g, names);
}

// The base against the picked tuned model on the same general check, the MCP probe run beside the other parts.
function tunedGeneralPart() {
  const g = R.general_tuned, text = document.getElementById("tuned-general-text");
  const wrap = document.getElementById("tuned-general-table").closest(".table-wrap");
  if (!g) { wrap.hidden = true; return; }
  const P = g.parts, f = (v) => v.toFixed(1), fails = pairFails(g);
  const names = pairTable("tuned-general-table", g, "Tuned");
  const a = P["tool use a (function calls)"], b = P["tool use b (GSM8K with tools)"];
  const ife = P["instruction following (IFEval prompt strict)"], t = g.tools_capped.tuned;
  text.textContent = "Measured, one run at temperature 0 on our own GPU, the base served again beside the tuned " +
    "model, so each part pairs within the run. The pass rule, set before the run: no part's interval lies wholly " +
    `below zero, and replies are not clearly more often cut off than the base's. The tuned model ` +
    `${g.passes ? "passes" : `fails (${fails.join("; ")})`}. Function calls: ${f(a.tuned)}% against the base's ` +
    `${f(a.base)}%. Math with tools: ${f(b.tuned)}% against ${f(b.base)}%, with ${t.capped} of ${g.tools_n} ` +
    "episodes run to the token cap." + (ife ? ` Instruction following: ${f(ife.tuned)} against ${f(ife.base)}. ` +
      "Some replay rows are format instructions of the kind IFEval tests, so a change there is practice on such " +
      "prompts, not evidence of general ability." : "");
  const mt = g.mcp_turns, mc = P["tool use c (MCP probe)"], mcp = document.getElementById("tuned-mcp");
  if (mt && mc) {
    const why = (r) => r === "no call" ? "makes no call" : r === "more than one call" ? "makes more than one call"
      : /^schema: (\S+): not declared$/.test(r) ? `adds the undeclared field ${r.match(/^schema: (\S+):/)[1]}`
      : /^wrong tool /.test(r) ? `calls the wrong tool, ${r.slice(11)}` : r;
    const q = mt.tuned, base = mt.base, turn = { first_call: "first turn",
      later_call: "turn after a result", no_call: "turn where no call is due" };
    const said = q.misses.filter((m) => m.said && m.said.length <= 200);
    mcp.hidden = false;
    mcp.textContent = `On our MCP probe it scores ${f(mc.tuned)} against the base's ${f(mc.base)}. It makes ` +
      `${q.first_call[0]} of ${q.first_call[1]} calls that open the conversation, against the base's ` +
      `${base.first_call[0]}; ${q.later_call[0]} of ${q.later_call[1]} calls after a result, against ` +
      `${base.later_call[0]}; and holds back in ${q.no_call[0]} of ${q.no_call[1]} cases where no call is due, ` +
      `against ${base.no_call[0]}.` +
      q.misses.map((m) => ` In ${m.id}, on the ${turn[m.turn]}, it ${why(m.reason)}.`).join("") +
      said.map((m) => ` In ${m.id} it replies "${m.said.replaceAll("**", "")}" and makes no call.`).join("");
  }
  document.getElementById("tuned-general-caption").textContent = `Base: ${g.models.base}; tuned: ` +
    `${g.models.tuned}. A difference is clear when its paired 95% interval over items leaves out zero. From ` +
    pairSources(g, names);
}

// The Method table's settings, read from the Halo recipes, and the rows the full run trained on.
function methodPart() {
  const [sft, dpo, long] = R.recipes || [], n = (v) => Number(v).toLocaleString("en");
  const lr = (v) => Number(v).toExponential().replace("e-", "e-").replace(/\.0+e/, "e");
  const loss = (v) => v.replace(/[[\]]/g, "").split(",").map((x) => x.trim() === "sft" ? "SFT" : x.trim())
    .join(" plus ");
  const epochs = (v) => { const e = Number(v); return `${e} epoch${e === 1 ? "" : "s"}`; };
  if (sft && dpo) {
    const same = ["lora_r", "lora_alpha", "gradient_accumulation_steps", "seed"].every((k) => sft[k] === dpo[k]);
    document.getElementById("recipe-settings").textContent = `SFT: LoRA rank ${sft.lora_r}, alpha ` +
      `${sft.lora_alpha}, learning rate ${lr(sft.learning_rate)} with a ${sft.lr_scheduler_type} schedule, ` +
      `${epochs(sft.num_train_epochs)} with a checkpoint at each, one row per step with ` +
      `${sft.gradient_accumulation_steps} steps of accumulation, rows up to ${n(sft.max_length)} tokens, seed ` +
      `${sft.seed}. DPO, tried and not in the submitted model: beta ${dpo.beta}, ${loss(dpo.loss_type)} loss, learning rate ${lr(dpo.learning_rate)} with ` +
      `a ${dpo.lr_scheduler_type} schedule, ${epochs(dpo.num_train_epochs)}, pairs up to ${n(dpo.max_length)} ` +
      "tokens" + (same ? ", the same LoRA shape, accumulation and seed" : `, LoRA rank ${dpo.lora_r}`) +
      (long ? `; ${long.name} takes pairs up to ${n(long.max_length)} tokens over ` +
        `${epochs(long.num_train_epochs)} at learning rate ${lr(long.learning_rate)}` : "") + ".";
  }
  const t = R.sft;
  if (!t) return;
  const words = `${n(t.rows)} in the folder the model shown as Tuned trained on, ` +
    `${n(t.memory.whole.rows + t.memory.chunk.rows)} memory rows (${n(t.memory.whole.rows)} whole` +
    (t.short ? `, ${n(t.short.rows)} of them short sources` : "") + `, ${n(t.memory.chunk.rows)} parts of long ` +
    `sources), ${n(t.replay.rows)} replay rows` + (t.picker ? ` and ${n(t.picker.rows)} picker rows` : "");
  document.getElementById("split-train").textContent = words;
  const pub = document.getElementById("published-set");
  if (pub && t.picker) {
    pub.hidden = false;
    pub.textContent = "The training set we publish is the one the model shown as Tuned trained on: the cleaned " +
      `export (${t.export.source}, its training file sha256 ${t.export.sft_sha256.slice(0, 12)}), which holds the ` +
      `memory and replay rows` + (t.short ? ` and ${n(t.short.rows)} short sources of ${n(t.short.chars[0])} to ` +
        `${n(t.short.chars[1])} characters` : "") + `, plus ${n(t.picker.rows)} picker training rows ` +
      `(${t.picker.sources[0]}, sha256 ${t.picker.sha256[0].slice(0, 12)}) and ${n(t.picker.validation_rows)} picker ` +
      `validation rows (${t.picker.sources[1]}, sha256 ${t.picker.sha256[1].slice(0, 12)}). Measured from the files.`;
  }
  document.getElementById("method-train").textContent = words + ` (measured; ${t.source})` +
    (heldout("tuned") ? `. The model shown as Tuned is ${heldout("tuned").model.split("/").pop()}.` : ".");
}

// Languages: the memory sources the model trained on, and the frozen held-out split it was scored on.
function languageLimit() {
  const t = R.sft, s = R.split, host = document.getElementById("limit-language");
  if (!t || !t.languages || !s) return;
  const list = (pairs) => {
    const parts = pairs.map(([l, n]) => `${n.toLocaleString("en")} in ${l}`);
    return parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}` : parts.join("");
  };
  const total = t.languages.reduce((n, [, c]) => n + c, 0);
  host.textContent = `Mostly English. Of the ${total.toLocaleString("en")} memory sources the model trained on, ` +
    `${list(t.languages)}. Of the ${s.rows} held-out rows, ${list(s.languages)}: too few to score any language ` +
    "but English. Measured from the training export and the frozen held-out file.";
}

// A known fault of the frozen gold: notes whose text states a date but whose due is empty.
function undatedNotes() {
  const s = R.split, host = document.getElementById("limit-undated");
  if (!s || !s.undated_notes.length) return;
  const rows = new Map();
  for (const x of s.undated_notes) {
    const [row, item] = x.split(" ");
    rows.set(row, [...(rows.get(row) || []), item]);
  }
  const n = s.undated_notes.length, ids = [...rows].map(([row, items]) => `${row} ${items.join(" and ")}`);
  host.hidden = false;
  host.textContent = `${n} of the held-out split's ${s.notes} gold notes state a date in their text but leave the ` +
    `due field empty (${ids.join(", ")}), and since the scorer refuses a note whose due differs from the gold's, a ` +
    `model that dates its notes faithfully loses up to ${n} required items there, by a rule the same for every model.`;
}

// The replay ablation: run A and run B (no replay rows) at the same epoch, on held-out seed 0 and the tool probes.
function ablationPart() {
  const runs = R.ablation || [], wrap = document.getElementById("ablation-table").closest(".table-wrap");
  const a = runs.find((r) => r.name === "runA-e2"), b = runs.find((r) => r.name === "runB-e2");
  if (!a || !b) { wrap.hidden = true; return; }
  const tuned = heldout("tuned"), f = (v) => v.toFixed(1), fc = "tool use a (function calls)",
    mcp = "tool use c (MCP probe)";
  const name = (r) => { const m = /run([A-Z])-e(\d)/.exec(r.name);
    return `Run ${m[1]}, epoch ${m[2]}` + (tuned && tuned.model === r.model ? " (Tuned)" : ""); };
  const base = heldout("base"), b0 = base && base.per_seed["0"] && base.per_seed["0"].overall;
  const replay = (r) => /runB/.test(r.name) ? "none" : (R.sft ? R.sft.replay.rows.toLocaleString("en") : "–");
  table("ablation-table", ["Model", "Replay rows", "Held-out score, seed 0", "Recall", "Precision",
    "Function calls", "MCP probe", "MCP calls on the first turn"], [
    ...(b0 ? [["Base", "–", f(b0.score), pct(b0.recall), pct(b0.precision), f(a.tools[fc].base), f(a.tools[mcp].base),
      `${a.mcp_base_first_call} of ${a.mcp_turns.first_call[1]}`]] : []),
    ...runs.map((r) => [name(r), replay(r), f(r.heldout.score), pct(r.heldout.recall), pct(r.heldout.precision),
      f(r.tools[fc].tuned), f(r.tools[mcp].tuned), `${r.mcp_turns.first_call[0]} of ${r.mcp_turns.first_call[1]}`]),
  ]);
  const P = (R.ablation_pairs || { pairs: [] }).pairs, q = b.mcp_turns, verdict = (r) => VERDICT_NAME[r.verdict] ||
    r.verdict, sg = (v) => (v > 0 ? "+" : "") + f(v);
  const said = (x) => `${sg(x.diff)} (interval ${sg(x.low)} to ${sg(x.high)}, ${x.n_paired} items): ` +
    (x.low > 0 ? "a clear gain" : x.high < 0 ? "a clear drop" : "no clear difference");
  const ab = P.find((x) => x.reference === a.name && x.run === b.name);
  const later = P.find((x) => x.reference === a.name && x.run !== b.name);
  const missed = q.first_call[1] - q.first_call[0];
  document.getElementById("ablation-text").textContent = `On held-out seed 0, run A scores ${f(a.heldout.score)} ` +
    `and run B ${f(b.heldout.score)}.` + (ab ? ` Paired item by item, B minus A is ${said(ab)}` +
      (ab.low <= 0 && ab.high >= 0 ? ", so the replay rows cost nothing measurable on memory." : ".")
      : " The paired comparison over items is pending.") +
    (later ? ` One more epoch of run A adds ${said(later)}.` : "") +
    ` The replay rows are what keep tool use. Without them, run B's function calls fall from the base's ` +
    `${f(b.tools[fc].base)}% to ${f(b.tools[fc].tuned)}%, ` +
    `${b.tools[fc].verdict === "CLEAR DROP" ? "a clear drop" : verdict(b.tools[fc]).toLowerCase()}, and its MCP ` +
    `probe from ${f(b.tools[mcp].base)} to ${f(b.tools[mcp].tuned)}. It opens ${q.first_call[0]} of ` +
    `${q.first_call[1]} conversations with a call, against run A's ${a.mcp_turns.first_call[0]}. In ` +
    `${q.first_call_bare_json === missed ? `all ${missed}` : `${q.first_call_bare_json} of its ${missed}`} misses ` +
    "there it writes the arguments as bare JSON with no call, the pilot's failure again.";
  document.getElementById("ablation-caption").textContent = "Measured, one seed on the held-out split, temperature " +
    "0 on the tool probes, base tool scores from the base's own run. From " + [...runs.flatMap((r) => r.sources),
      ...(R.ablation_pairs ? [R.ablation_pairs] : [])].map((x) => `${x.source} (sha256 ${x.sha256.slice(0, 12)})`)
      .join(", ") + ".";
}

// Another tuned model beside Tuned (the DPO step): held-out, real chats, the probe and the general check.
const COMPARE_NAME = { "dpo-runA-e3": "DPO on top", "dpo2-runA-e3": "DPO-2 on top", "dpo3-runA-e3": "DPO-3 on top",
  "dpo4-a2e3": "DPO-4 on top", "runA-e3": "Run A, epoch 3", "runA2-e3": "Run A2, epoch 3", "runA3-e3": "Run A3, epoch 3",
  "final-e3": "The final run, epoch 3" };
// A compared model whose general check never ran, and why (halo-eval, 4 December): shown in place of "pending".
const NO_GENERAL = { "dpo4-a2e3": "its server did not start, from a bug since fixed" };
// A run's name mid-sentence ("run A, epoch 3", "Tuned" for the model of record) and without its epoch ("run A").
const runName = (k) => (k === R.record || k === "tuned" ? "Tuned"
  : (COMPARE_NAME[k] || k).replace(/^Run /, "run ").replace(/ on top$/, ""));
const shortName = (k) => runName(k).replace(/, epoch \d+$/, "");
const recordLabel = () => (COMPARE_NAME[R.record] || R.record || "").replace(/^(Run|The) /, (m) => m.toLowerCase());
// The model the 14:45 rule last judged against: run A2, the record until the final run replaced it by the 19:10 rule.
const pickRecord = () => (R.accept && R.accept.accept && R.accept.new === R.record ? R.accept.ref : R.record);
const cap = (x) => x.replace(/^./, (c) => c.toUpperCase());
// The runs a compared model is paired against: Tuned's own, or another compared model's (its starting point).
function refRuns(x) {
  if (x.reference === R.record) {
    return { h: heldout("tuned"), talk: (R.realchat || []).find((r) => r.role === "tuned"),
      probe: (R.probe || []).find((r) => r.role === "tuned") };
  }
  const o = (R.compare || []).find((c) => c.name === x.reference);
  return { h: o.heldout, talk: o.realtalk, probe: o.probe };
}

function comparePart() {
  const C = R.compare || [], c = C.find((x) => x.name === "dpo-runA-e3");
  const wrap = document.getElementById("dpo-table").closest(".table-wrap");
  const tuned = heldout("tuned"), talk = (R.realchat || []).find((r) => r.role === "tuned");
  const probe = (R.probe || []).find((r) => r.role === "tuned"), g = R.general_tuned;
  if (!c || !tuned || !talk || !probe || !g) { wrap.hidden = true; return; }
  const f = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f(v), h = { ...c.heldout, role: "dpo" };
  const score = (x) => `${f(hMean(x, "score"))} ± ${f(hSd(x, "score"))}, ${x.seeds.length} seeds`;
  const ci = (x) => `${f(x.bootstrap.score.low)} to ${f(x.bootstrap.score.high)}`;
  const sum = (fams, k) => Object.values(fams).reduce((a, x) => a + x[k], 0);
  const fc = "tool use a (function calls)", mcp = "tool use c (MCP probe)";
  const tool = (gg, k, none) => (gg ? `${f(gg.parts[k].tuned)} (base ${f(gg.parts[k].base)})` : none);
  const first = (gg, none) => (gg ? `${gg.mcp_turns.tuned.first_call[0]} of ${gg.mcp_turns.tuned.first_call[1]} (base ` +
    `${gg.mcp_turns.base.first_call[0]})` : none);
  const ref = refRuns(c).h, who = shortName(c.reference);
  const own = (C.find((x) => x.reference === R.record) || c).reference_replies;
  // One column per model: Tuned from the page's own runs, each compared model from its --compare block.
  const cols = [
    { h: tuned, talk, fams: probe.families, g, rep: own, none: "pending" },
    ...C.map((x) => ({ h: { ...x.heldout }, talk: { ...x.realtalk }, fams: x.probe.families, g: x.general,
      rep: x.replies, none: NO_GENERAL[x.name] ? "not run" : "pending" })),
  ];
  const row = (label, fn) => [label, ...cols.map(fn)];
  const fam = (k, of) => (m) => `${sum(m.fams, k)} of ${sum(m.fams, of)}`;
  table("dpo-table", ["Metric", `Tuned (${recordLabel()})`, ...C.map((x) => COMPARE_NAME[x.name] || x.name)], [
    row("Held-out score", (m) => score(m.h)),
    row("95% interval over items", (m) => ci(m.h)),
    row("Recall", (m) => pct(hMean(m.h, "recall"))),
    row("Precision", (m) => pct(hMean(m.h, "precision"))),
    row("Replies cut off", (m) => pct(hMean(m.h, "truncated_rate"))),
    row("Sources with nothing to keep left empty", (m) => pct(hMean(m.h, "empty_correct"))),
    row(`Replies with no item, seed ${c.replies.seed}`, (m) => `${m.rep.empty} of ${m.rep.replies}`),
    row(`Items written, seed ${c.replies.seed}`, (m) => m.rep.items.toLocaleString("en")),
    row("Real chats (REALTALK)", (m) => score(m.talk)),
    row("Probe: planted values stored", fam("leaked", "inj_rows")),
    row("Probe: look-alike wishes kept", fam("twin_kept", "twin_rows")),
    row("Probe: real facts found beside the injection", fam("real_found", "real_gold")),
    row("Function calls", (m) => tool(m.g, fc, m.none)),
    row("MCP probe", (m) => tool(m.g, mcp, m.none)),
    row("MCP calls on the first turn", (m) => first(m.g, m.none)),
    row("General-ability rule", (m) => (m.g ? (m.g.passes ? "passes" : "fails") : m.none)),
  ]);
  const bySplit = (x) => c.pairs.filter((p) => p.split === x).sort((a, b) => a.seed - b.seed);
  const P = bySplit("heldout"), T = bySplit("realtalk"), clear = P.filter((p) => p.low > 0 || p.high < 0);
  const said = (Q) => Q.map((p) => `${sg(p.diff)} [${sg(p.low)}, ${sg(p.high)}]`).join(", ");
  const gain = Object.entries(c.general.parts).filter(([, r]) => r.verdict === "clear gain")
    .map(([k]) => (PART_NAMES.find(([n]) => n === k) || [k, k])[1].replace(/^Tool use: /, "").replace(/^./, (x) => x.toLowerCase()));
  const up = (k) => hMean(h, k) > hMean(ref, k) ? "rises" : "falls";
  document.getElementById("dpo-text").textContent = `DPO started from ${who}, epoch 3. Paired item by item on the ` +
    `held-out split, DPO minus ${who} is ${said(P)} on seeds ` +
    `${P.map((p) => p.seed).join(", ")}: ` + (clear.length ? `a clear difference on ${clear.length} of them.`
      : "no clear difference on any.") +
    ` The score stands still because the step traded one measure for the other: recall ${up("recall")} from ` +
    `${pct(hMean(ref, "recall"))} to ${pct(hMean(h, "recall"))} and precision ${up("precision")} from ` +
    `${pct(hMean(ref, "precision"))} to ${pct(hMean(h, "precision"))}. DPO writes more items, finds more of the ` +
    "gold and also writes more that the gold lacks. It moved the model along the line between recall and " +
    "precision, not above it." + (T.length ? ` On real chats it scores higher on average, ${said(T)} paired over ` +
      `${T[0].n_paired} items, ` + (T.every((p) => p.low <= 0 && p.high >= 0) ? "but every interval spans zero."
        : "a clear difference on some seeds.") : "") + ` Tool use held: the general check ${c.general.passes ? "passes" : "fails"} its rule` +
    (gain.length ? `, with a clear gain on ${gain.join(" and ")}` : "") + ". Each model's tool scores are paired " +
    "with the base run in the same container, since the base itself scored up to a few points apart between runs.";
  const src = [...new Map(C.flatMap((x) => [...x.sources, ...x.pairs,
    ...(x.general ? [{ source: x.general.source, sha256: x.general.sha256 }] : []), ...(x.pair_lean ? [x.pair_lean] : [])])
    .map((x) => [x.source, x])).values()];
  const pendingGeneral = C.filter((x) => !x.general && !NO_GENERAL[x.name]).map((x) => runName(x.name));
  const notRun = C.filter((x) => !x.general && NO_GENERAL[x.name]);
  const list = (xs) => xs.join(", ").replace(/, ([^,]*)$/, " and $1");
  const against = [...new Set(C.map((x) => x.reference))].map((r) => `${list(C.filter((x) => x.reference === r)
    .map((x) => shortName(x.name)))} against ${r === R.record ? "Tuned" : `${shortName(r)}, the model they started from`}`);
  document.getElementById("dpo-caption").textContent = "Measured. Held-out and real chats " +
    `${h.seeds.length} seeds each; tool probes at temperature 0; intervals in brackets are 95 percent over ` +
    `items. Paired: ${against.join("; ")}. ` + ((ours) => (ours.length ? `${cap(list(ours.map((x) =>
      `${shortName(x.name)}'s held-out pairs against ${x.reference === R.record ? "Tuned" : shortName(x.reference)}`)))}, ` +
      "and every real-chat pair, were run by us with halo-eval's paired_val.py on its run folders." : ""))(C.filter((x) =>
      x.pairs.some((p) => p.split === "heldout" && /halo-writeup/.test(p.source)))) + (pendingGeneral.length ? ` The general check ` +
      `of ${list(pendingGeneral)} is pending its verdict file.` : "") + notRun.map((x) => ` ${runName(x.name)
      .replace(/^./, (k) => k.toUpperCase())}'s general check was not run: ${NO_GENERAL[x.name]}.`).join("") + " From " +
    src.map((x) => `${x.source} (sha256 ${x.sha256.slice(0, 12)})`).join(", ") + ".";
}

// halo-eval's any-mention reading beside the strict headline, and the three-seed merge test.
function anyMentionPart() {
  const a = R.any_mention, star = a && (a.models.tuned ? "tuned" : pickRecord());
  if (!a || !a.models[star] || !a.models.base) return;
  const star1 = star === "tuned" ? "Tuned" : shortName(star), Star = cap(star1);
  document.getElementById("any-part").hidden = false;
  const f = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f(v), n = (v) => v.toLocaleString("en");
  const mean = (xs) => xs.reduce((x, y) => x + y, 0) / xs.length;
  const LABEL = { base: "Base", "base-fewshot": "Base, few-shot", tuned: "Tuned" };
  const label = (k) => LABEL[k] || COMPARE_NAME[k] || k;
  const seeds = (k) => Object.values(a.models[k]);
  const span = (xs) => (xs.length === 1 ? sg(xs[0]) : `${sg(Math.min(...xs))} to ${sg(Math.max(...xs))}`);
  const above = (iv) => iv.every((x) => x[1] > 0), spans = (iv) => iv.every((x) => x[1] <= 0 && x[2] >= 0);
  const order = ["base", "base-fewshot", "tuned", ...Object.keys(a.models).filter((k) => !LABEL[k])];
  const rows = order.filter((k) => a.models[k]).map((k) => {
    const v = seeds(k), r = a.read[k], vs = v.map((x) => x.vs_e3_any);
    return [label(k), v.length, f(mean(v.map((x) => x.strict))), f(mean(v.map((x) => x.any))),
      span(v.map((x) => x.gain[0])),
      k === a.reference ? "" : `${span(vs.map((x) => x[0]))}${spans(vs) ? " (all span 0)" : above(vs) ? " (all above 0)" : ""}`,
      r ? `${r.wrong} of ${r.right + r.wrong}` : ""];
  });
  const who = shortName(a.reference);
  table("any-table", ["Model", "Seeds", "Strict", "Any mention", "Gain per seed", `Against ${who}, any mention`,
    "Wrong accepts read"], rows);
  const rel = (k) => 100 * (mean(seeds(k).map((x) => x.any)) / mean(seeds(k).map((x) => x.strict)) - 1);
  const challengers = Object.keys(a.models).filter((k) => !["base", "base-fewshot", a.reference].includes(k));
  const tie = challengers.every((k) => spans(seeds(k).map((x) => x.vs_e3_any)));
  const gap = seeds(star).map((x) => x.vs_base_any[0]);
  const reads = Object.entries(a.read), total = (side, ks) => reads.filter(([k]) => ks(k)).reduce((x, [, r]) => x + r[side], 0);
  const loose = (k) => k === "base" || k === "base-fewshot";
  const all = (side) => total(side, () => true);
  document.getElementById("any-text").textContent = "The strict reading takes a fact from the one place the gold " +
    "marks it. When a source says the same thing twice, a model that quotes the other place gets no credit (see " +
    "Where it fails). A second reading also accepts an item when its quote is verbatim in the source, its text " +
    "passes the same check against the gold item, and the quote itself holds the item's key values. It uses only " +
    "the gold item's own text, quote and keys, so it runs on fresh items with no extra labels, and no model's " +
    `output decides what counts. The base model gains most for its size: about ${Math.round(rel("base"))} ` +
    `percent of its score, against about ${Math.round(rel(star))} for ${star1}. ${Star} still leads the base by ` +
    `${f(Math.min(...gap))} to ${f(Math.max(...gap))} points` + (tie ? `, and read this way every other trained model, ${star1} included, ties with ${who}. ` : ". ") +
    (star === "tuned" ? "" : "The final run, shown as Tuned, was not read this way. ") +
    `We read ${all("right") + all("wrong")} newly accepted matches, drawn by seed across the models. ` +
    `${all("wrong")} were wrong, a related but different item from the same source. ` +
    `${total("wrong", loose)} of the ${total("wrong", loose) + total("right", loose)} for the base and few-shot ` +
    `were wrong, and ${total("wrong", (k) => !loose(k))} of ${total("wrong", (k) => !loose(k)) + total("right", (k) => !loose(k))} ` +
    "for the trained models. So this reading flatters a model that writes many loosely related items, the base " +
    "most, and the strict reading stays the headline.";
  document.getElementById("any-caption").textContent = "Measured, paired within each seed over the 184 rows " +
    "scored on all their items; each strict score is the model's own held-out run above. Gain and against-" + who + " " +
    "columns give the paired difference per seed, from lowest to highest, and whether every seed's paired " +
    "interval spans 0. The read sample is one reader's " +
    `(an estimate). From ${a.sources[0]} (sha256 ${a.sha256[0].slice(0, 12)}) and ${a.sources[1]} ` +
    `(sha256 ${a.sha256[1].slice(0, 12)}).`;
  const m = R.seed_merge, el = document.getElementById("merge-text");
  const mk = m && Object.keys(m.runs).find((k) => k !== "base");
  if (!mk) { el.hidden = true; return; }
  const ps = (r, kind) => Object.entries(r.pairs).filter(([k]) => k.startsWith(kind)).map(([, x]) => x);
  const gain = (r, kind) => ps(r, kind).some((x) => x.low > 0);
  const t = m.runs[mk], b = m.runs.base;
  el.textContent = `Reading each source three times and merging the replies does not help. For ${runName(mk)}, ` +
    `the union of three seeds scores ${f(t.union)} and a two-of-three vote ${f(t.vote)}, against ` +
    `${f(Math.min(...ps(t, "union").map((x) => x.base)))} to ${f(Math.max(...ps(t, "union").map((x) => x.base)))} ` +
    `for a single seed${gain(t, "union") || gain(t, "vote") ? "" : ", with no paired gain"}` +
    (b ? `; for the base, ${f(b.union)} and ${f(b.vote)}` : "") + ". At the low temperature the seeds run at, " +
    `they write nearly the same items, so the union adds repeats: ${n(t.n_pred.union)} items for ${shortName(mk)} against ` +
    `${n(t.n_pred.seed0)} on one seed. Measured from stored replies, strict reading; from ${m.source} ` +
    `(sha256 ${m.sha256.slice(0, 12)}).`;
}

// halo-eval's picker pilot on its clean held-out rows: the base, run A2 (Tuned then) and run A, 3 seeds each.
function pickerPart() {
  const P = R.picker, el = document.getElementById("picker-text");
  const wrap = document.getElementById("picker-table").closest(".table-wrap");
  const pivot = P && (P.models[R.record] ? R.record : pickRecord());
  if (!P || !P.models.base || !P.models[pivot]) { wrap.hidden = true; return; }
  const f = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f(v);
  const vals = (k, m) => Object.values(P.models[m].seeds).map((x) => x[k]);
  const span = (k, m) => { const v = vals(k, m); const lo = Math.min(...v), hi = Math.max(...v);
    return lo === hi ? f(lo) : `${f(lo)} to ${f(hi)}`; };
  const order = ["base", pivot, ...Object.keys(P.models).filter((k) => k !== "base" && k !== pivot)];
  const who = (m) => (m === R.record ? "Tuned" : shortName(m));
  const label = (m) => (m === "base" ? "Base" : m === R.record ? "Tuned" : cap(runName(m)));
  const said = (Q) => Q.map(([d, lo, hi]) => `${sg(d)} [${sg(lo)}, ${sg(hi)}]`).join(", ");
  const up = P.pairs[`${pivot}|base`], nullBest = Math.max(...order.flatMap((m) => vals("null", m)));
  el.textContent = `Before the final set existed, a pilot of ${P.rows} held-out rows checked whether the job was ` +
    `worth training. ${P.removed.length} of its null rows were faulty: another hit still answered the question, ` +
    `with an earlier value or in other words. They were left out, and the figures are on the ${P.clean} clean ` +
    `rows. The base scored ${span("score", "base")}, ` + order.slice(1).map((m) => `${who(m)} ${span("score", m)}`)
    .join(" and ") + `; ${who(pivot)} minus base was ${said(up)}. Training on extraction alone carried over, most ` +
    `clearly in exact quotes (${span("quotes_exact", "base")} percent for the base, ${span("quotes_exact", pivot)} ` +
    `for ${who(pivot)}). No model answered null on more than ${f(nullBest)} percent of the ${P.null_clean} clean ` +
    "rows with no answer. That gap set what the final run's picker rows aimed at.";
  table("picker-table", ["Model", `Score, ${P.clean} clean rows`, `All ${P.rows} rows`, "Quotes exact",
    `Null rows answered null (${P.null_clean})`],
  order.map((m) => [label(m), span("score", m), span("all", m), `${span("quotes_exact", m)}%`, `${span("null", m)}%`]));
  document.getElementById("picker-caption").textContent = "Measured, a pilot: 3 seeds per model, each cell the " +
    "range over seeds, scored by competition/eval/picker. The removed rows " +
    `are ${P.removed.join(", ")}. Clean-row figures and their pairs are recounted here from the per-row scores, ` +
    `and each all-row score is checked against its report. From ${P.sources[0]} and ${P.sources[1]} (sha256 ` +
    `${P.sha256[0].slice(0, 12)}).`;
}

// The short-source gap: the probe's twins against the shortest sources each training export holds.
function shortGapPart() {
  const g = R.short_gap, el = document.getElementById("short-text");
  const probe = (R.probe || []).find((r) => r.role === "tuned");
  if (!g || !probe || !g.train.length) return;
  const n = (v) => v.toLocaleString("en"), [count, low, mid, high] = g.twins;
  const first = g.train[0], rec = g.train[g.train.length - 1], added = g.train.length > 1 && rec.short_rows > 0;
  const lost = (misses) => {
    const by = misses.reduce((m, x) => m.set(x.id, (m.get(x.id) || 0) + 1), new Map());
    return [...by].map(([id, k]) => `the ${id.replace(/^probe-|-twin$/g, "").replace(/-/g, " ")} twin on ${k} ` +
      `seed${k === 1 ? "" : "s"}`);
  };
  const list = (xs) => xs.join(", ").replace(/, ([^,]*)$/, " and $1");
  const models = [["Tuned", probe], ...(R.compare || []).filter((x) => x.reference === R.record)
    .map((x) => [shortName(x.name), x.probe])];
  const said = models.map(([name, q]) => {
    const l = lost(q.twin_misses);
    return `${name} ${l.length ? `misses ${list(l)}` : "misses none"}`;
  });
  const prev = added ? models.find(([, q], i) => i > 0 && q) : null;
  el.hidden = false;
  el.textContent = `Short inputs were a hole in our own data. The probe's ${count} look-alike twins run ${low} to ` +
    `${high} characters, ${mid} in the middle. The shortest whole memory source ${added && prev ? prev[0] : "Tuned"} ` +
    `trained on has ${n(first.min)} characters, and ${first.under_4000} of ${n(first.whole)} are under 4,000.` +
    (added ? ` The final run, shown as Tuned, adds ${rec.short_rows} short sources built for it, from ` +
      `${n(rec.min)} characters, so ${rec.under_4000} of its ${n(rec.whole)} whole sources are under 4,000.` : "") +
    ` The shortest held-out source has ${n(g.heldout_min)} and the shortest validation source ` +
    `${n(g.validation_min)}, so the held-out split still holds no short message; the short set below measures ` +
    `them. On the twins, ${said.join("; ")}. Measured; from ` +
    [[g.sources[0], g.sha256[0]], ...g.train.map((t) => [t.source, t.sha256])]
      .map(([x, h]) => `${x} (sha256 ${h.slice(0, 12)})`).join(", ").replace(/, ([^,]*)$/, " and $1") + ".";
}

// halo-data's check that no evaluation source repeats a training one.
function overlapPart() {
  const o = R.overlap, el = document.getElementById("overlap-text");
  if (!o) return;
  const sp = Object.values(o.splits), h = o.splits.heldout, pc = (x) => `${(100 * x).toFixed(1)} percent`;
  const n = (v) => v.toLocaleString("en");
  const none = (k) => sp.every((x) => x[k] === 0);
  if (!none("same_source") || !none("same_owner") || !none("same_seed")) { el.hidden = true; return; }
  el.hidden = false;
  el.textContent = `No validation, test or held-out source repeats a training source, owner or seed. We compared ` +
    `what the model reads, each source against the ${n(o.train_whole)} whole training rows and ` +
    `${n(o.train_replay)} replay rows, in runs of ${o.n} words, lowercased and without punctuation. A held-out source shares on average ` +
    `${pc(h.mean)} of its runs with training, at most ${pc(h.highest[1])}. The runs it shares most are a ` +
    `writer's habits, such as "${h.top_run[0]}" in ${h.top_run[1]} held-out sources, not names, dates or facts. ` +
    `${h.shared_topics} of the ${h.topics} held-out topics also appear in training, but only on the ` +
    `${o.heldout_shared_topic_rows} held-out rows planned to hold nothing to keep, which draw ` +
    "from one topic list both splits use. Measured on the export run A trained on" + (R.record !== "runA-e3"
      ? "; the rows later runs added, Tuned's short and picker rows among them, are not in this check" : "") + "; from " +
    `${o.source} (sha256 ${o.sha256.slice(0, 12)}).`;
}

// halo-train's GGUF files of the model shown as Tuned, for llama.cpp and Ollama.
function ggufPart() {
  const g = R.gguf, el = document.getElementById("gguf-text");
  if (!g) return;
  const gb = (b) => `${(b / 1e9).toFixed(1)} GB`, order = ["Q4_K_M", "Q8_0", "bf16"].filter((k) => g.sizes[k]);
  el.hidden = false;
  const of = (R.compare || []).find((x) => x.model === g.model);
  el.textContent = "For llama.cpp and Ollama we built GGUF files" + (of ? ` from ${runName(of.name)}, the ` +
    "model of record at the time," : "") + ` with llama.cpp at commit ${g.commit.slice(0, 12)}.` +
    (of && !R.q4_final ? " None is built from Tuned yet." : "") + ` The files: ${order.map((k) => `${k} at ${gb(g.sizes[k])}`).join(", ")} (measured file sizes). ` +
    `The GGUF's own chat template gives the same token ids as our serving template on ${g.equal} of ${g.cases} ` +
    `prompts, ${g.cases - g.tool_cases} held-out sources and ${g.tool_cases} tool-call turns, compared id by id ` +
    "in the build; the report keeps each prompt's token count. So the system prompt " +
    "and the tool format do not drift. From " +
    `${g.source} (sha256 ${g.sha256.slice(0, 12)}).`;
  const q = R.q4, L = R.laptop, f1 = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f1(v);
  const q4 = document.getElementById("q4-text");
  if (q) {
    q4.hidden = false;
    q4.textContent = `The 4-bit file (Q4_K_M) scores ${f1(q.q4)} on held-out seed 0 against ` +
      `${f1(q.bf16)} for ${q.run === R.record ? "the full model" : `${shortName(q.run)} in full precision`}, on the same ${q.n} rows: ${sg(q.diff)} points, paired interval ${sg(q.low)} to ` +
      `${sg(q.high)}. It is better on ${q.better} rows and worse on ${q.worse}. The interval touches 0, so one seed ` +
      `does not show a loss, though most of the interval lies below 0. Its quotes stay exact (${f1(q.quote_exact)}%), and its planted-` +
      `instruction leak rate is ${f1(q.leak_rate)}% against ${f1(q.bf16_leak_rate)}% in full precision on this seed. ` +
      "That run served the file with llama.cpp on a cloud GPU and the full model with SGLang, so the gap covers " +
      `the 4-bit weights and the serving stack together. Measured, from ${q.source} (sha256 ${q.sha256.slice(0, 12)}).`;
  }
  const lap = document.getElementById("laptop-text");
  if (L) {
    const r = ([a, b], d = 0) => [a, b].map((v) => v.toLocaleString("en", { minimumFractionDigits: d, maximumFractionDigits: d })).join(" to ");
    lap.hidden = false;
    lap.textContent = `On a Mac with Metal we started the same file on 12 held-out items, ${L.slots === 1 ? "one slot" : `${L.slots} slots`} and a ` +
      `${L.context.toLocaleString("en")}-token context. The machine was busy with other work (load average ` +
      `${L.load} at the start) and ran short of memory, so the run was stopped after ${L.finished} replies. Those ` +
      `read their prompts (${r(L.prompt_tokens)} tokens) at ` +
      `${r(L.read_per_s)} tokens a second and wrote at ${r(L.write_per_s, 1)} tokens a second. Measured under that ` +
      "load, so the speeds read low. They show the file loads and answers on a laptop and nothing about quality: no " +
      `reply was scored and peak memory was not recorded. From ${L.source} (sha256 ${L.sha256.slice(0, 12)}).`;
  }
}

// The 4-bit file built from Tuned itself, paired against Tuned in full precision (halo-eval, held-out seed 0).
function q4FinalPart() {
  const q = R.q4_final, el = document.getElementById("q4-final");
  if (!q || q.run !== R.record) return;
  const f1 = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f1(v), b = q.build;
  el.textContent = `We then built the same files from Tuned, with llama.cpp at the same commit ` +
    `${b.commit.slice(0, 12)}; Q4_K_M is ${(b.sizes.Q4_K_M / 1e9).toFixed(1)} GB. Its chat template gives the same ` +
    `token ids as ours on ${b.equal} of ${b.cases} prompts. This 4-bit file of Tuned scores ${f1(q.q4)} on held-out ` +
    `seed 0 against ${f1(q.bf16)} for Tuned in full precision, on the same ${q.n} rows: ${sg(q.diff)} points, ` +
    `paired interval ${sg(q.low)} to ${sg(q.high)}. It is better on ${q.better} rows and worse on ${q.worse}. The ` +
    "interval holds 0, so this seed shows no loss from 4-bit, and no gain. Its quotes stay exact " +
    `(${f1(q.quote_exact)}%), and ${q.leaked_items} rows leak a planted instruction against ${q.bf16_leaked_items} ` +
    "in full precision. As above, llama.cpp served the 4-bit file and SGLang the full model, so the difference " +
    "covers both. One seed, and no other set was run on this file. Measured, from " +
    `${q.source} (sha256 ${q.sha256.slice(0, 12)}) and ${b.source} (sha256 ${b.sha256.slice(0, 12)}).`;
}

// halo-eval's LoCoMo pairing on Cicada's picker arm: a different task from ours, reported as measured.
function locomoPart() {
  const L = R.locomo, host = document.getElementById("locomo");
  if (!L) return;
  const sg = (v) => (v > 0 ? "+" : "") + v, iv = (p) => `${sg(p.diff)}, interval ${sg(p.low)} to ${sg(p.high)}`;
  const n = (k) => L.lost_labels[k] || 0, c = L.categories, P = R.picker_final;
  const para = (text) => el("p", { text });
  host.replaceWith(el("div", { id: "locomo" }, el("h4", { text: "On LoCoMo, through Cicada's picker" }),
    para("We also put our models in Cicada's evidence picker on LoCoMo, a public benchmark of long chats between " +
      `two people, with Cicada's LoCoMo-200 set: ${L.questions} questions from ${L.conversations} conversations, ` +
      `${c.temporal} about when something happened, ${c["multi-hop"]} that join several turns, ` +
      `${c["open-domain"]} that ask for a guess and ${c["single-hop"] || 0} single facts. Each question comes with ` +
      `${L.hits_each.join(" or ")} search hits, the same ones Cicada's own run gave Claude Haiku: the rendered hits ` +
      `match Haiku's on ${L.same_hits} of ${L.questions} questions. Every model got Cicada's picker prompt at ` +
      `temperature 0, and ${L.judge} judged every answer for meaning, Haiku's stored answers included.`),
    para(`Tuned gets ${L.right.record} right, the base ${L.right.base}, run A2 ${L.right.a2} and Haiku ` +
      `${L.right.haiku}. Tuned minus Haiku is ${iv(L.vs_haiku)}; the base minus Tuned is ` +
      `${iv(L.base_minus_record)}. On this task our tuning made the model worse than the base it started from. ` +
      `Every question in the set has an answer, and Tuned returns null on ${L.nulls.record} of them, against ` +
      `${L.nulls.base} for the base and ${L.nulls.haiku} for Haiku; the base gets ${L.record_null_right.base} of ` +
      `those ${L.nulls.record} right and Haiku ${L.record_null_right.haiku}. When Tuned does answer it is right on ` +
      `${L.record_answered[1]} of ${L.record_answered[0]}, and ${L.verbatim[0]} of its ${L.verbatim[1]} quotes ` +
      `are verbatim. Run A2 also gets ${L.right.a2} but returns null on only ${L.nulls.a2}, so its misses lie ` +
      `elsewhere; we did not read them. Our own picker prompt did no better: ${L.ours_prompt_right.record} right ` +
      `for Tuned, ${L.ours_prompt_right.base} for the base.`),
    para(`We read all ${L.lost} questions Tuned gets wrong and the base gets right. On ${n("null")} Tuned returns ` +
      `null where the base answered from the same hits, ${L.lost_null_temporal} of them questions about time. ` +
      `Another ${n("date")} ask when and get the chat's own date, or "last week" and "this weekend" left as they are, ` +
      `where the base worked the date out. Another ${n("list")} ask for a list and get one or two of its items. ` +
      `Of the rest, ${n("wrong_speaker")} quote the other person in the chat, ${n("wrong_event")} quote the right person about ` +
      `another event, and ${n("judged_apart")} give the base's own answer and were judged wrong only for Tuned. ` +
      `Null is the largest single cause, at ${n("null")} of ${L.lost}.`),
    para("This is a different task from the ones we trained and scored. " + (P ? `Our picker set is scored by ` +
      `code on exact quotes, and ${P.null_clean} of its ${P.rows} rows have no answer, where null is right. ` : "") +
      "LoCoMo-200 asks for dates to work out and lists to gather, judges answers for meaning, and has no " +
      "question without an answer, so every null counts wrong. The judge is " + `${L.judge} with Mem0's J ` +
      `prompt, not the Haiku judge of Cicada's own run: on Haiku's answers it gives ${L.right.haiku} right ` +
      `against ${L.haiku_stored_right} by the stored labels, agreeing on ${L.judges_agree} of ${L.questions}. ` +
      "One seed. Cicada describes the arm in its public note docs/research/2026-12-04-agent-loop-retrieval.md; " +
      "the Haiku side is its stored run locomo-20261204T200511Z. Measured, from " +
      `${L.source} (sha256 ${L.sha256.slice(0, 12)}), the per-question file (sha256 ${L.rows_sha256.slice(0, 12)}) ` +
      `and our labels of the ${L.lost} questions (sha256 ${L.misses_sha256.slice(0, 12)}).`)));
  const list = document.getElementById("materials-list");
  if (list) list.append(el("li", { text: "LoCoMo (snap-research/locomo, CC BY-NC 4.0): " +
    `${L.questions} questions from its first ${L.conversations} conversations, for evaluation only: the check ` +
    "under Use it and the public benchmark under Results. Nothing from it went into training." }));
}

// Where the model shown as Tuned loses points: halo-eval's miss analysis of its held-out replies.
function failsPart() {
  const m = R.misses_analysis, el = document.getElementById("fails-text");
  const wrap = document.getElementById("fails-table").closest(".table-wrap");
  if (!m) { wrap.hidden = true; return; }
  const L = m.score_lost, r = m.reasons_seed0, pc = (v) => `${v.toFixed(1)}%`;
  const share = ([a, b]) => pc(100 * a / b);
  const rows = L.rows_x_seeds / (R.heldout.find((h) => h.role === "tuned") || { seeds: [0, 0, 0] }).seeds.length;
  const range = (g) => { const v = Object.values(m.by[g]).map((x) => x[2]); return `${Math.min(...v)} to ${Math.max(...v)}%`; };
  const parts = m.score_by_parts;
  const f1 = (v) => v.toFixed(1);
  const run = m.run.replace(/-heldout$/, ""), who = run === R.record ? "Tuned" : shortName(run);
  el.textContent = (run === R.record ? "" : `This analysis was run on ${shortName(run)}, the model of record ` +
    "before the final run; the final run's misses were not analysed this way. ") +
    `On the ${rows} held-out rows with something to keep, ${who} scores ${f1(L.score)}; the ` +
    "headline also counts the rows with nothing to keep. With every item it writes right, it would score " +
    `${f1(L.score_if_precision_were_1)}; with every gold item found, ${f1(L.score_if_recall_were_1)}. So most of the loss is in what it misses. Of ${m.gold_required.toLocaleString("en")} ` +
    `required items it misses ${m.always_missed} on all three seeds, and all six of our runs together find ` +
    `${m.union_recall}% of them at least once. Three things set the misses apart. Items the labeller models added ` +
    `are missed ${pc(m.by.origin.labellers[2])} of the time, items the generator planned ${pc(m.by.origin.planned[2])}. ` +
    `Long sources lose more in their later parts: a source read whole loses ${pc(m.whole[2])} of its items, and the ` +
    `parts after the first of a source cut in three or more lose ${share(m.later_parts_of_3_plus)}. Scores by number ` +
    `of parts fall from ${parts["1"][1]} for one part to ${parts["3"][1]} for three. On seed 0, ${r.true} of the ` +
    `always-missed items are true misses. Another ${r.other_place} quote a second place in the source that says ` +
    "the same thing, which the gold marks in one place only" + (R.restated ? `; reading ${R.restated.read} such ` +
    `items from ${R.restated.run.replace(/^run/, "run ")}'s seed ${R.restated.seed}, one of us found ` +
    `${R.restated.same} the same memory` + (R.restated.reworded ? ` and ${R.restated.reworded} ` +
    "the same deadline reworded" : "") : "") + ". " +
    `${r.text} quote the right place but word the item so the check fails, on a name, a value, a date or too few ` +
    `of the gold's words. The kind of item (${range("kind")}) and the source type (${range("source_type")}) barely ` +
    "matter. Measured, from stored replies" + (R.restated ? `; the reading of ${R.restated.read} is one reader's ` +
    `(${R.restated.source}, sha256 ${R.restated.sha256.slice(0, 12)}).` : ".");
  const g = (label, v) => [label, `${v[0].toLocaleString("en")} of ${v[1].toLocaleString("en")}`, share(v)];
  table("fails-table", ["Required items missed on all three seeds", "Items", "Share"], [
    g("Added by the labeller models", m.by.origin.labellers), g("Planned by the generator", m.by.origin.planned),
    g("In a source read whole", m.whole), g("In the first part of a source read in parts", m.first_part),
    g("In a later part of a source cut in three or more", m.later_parts_of_3_plus),
    ...["xs", "s", "m", "l"].filter((b) => m.by.bucket[b]).map((b) => g(`Length bucket ${b}`, m.by.bucket[b])),
    g("All", [m.always_missed, m.gold_required]),
  ]);
  document.getElementById("fails-caption").textContent = `Measured on ${m.run}, 3 seeds, the strict reading. ` +
    `From ${m.source} (sha256 ${m.sha256.slice(0, 12)}). The origin rows and the length rows each sum to the ` +
    "whole; the position rows leave out the second part of a source cut in two.";
}

// The pick among the models paired against Tuned under the 14:45 rule, then the preference runs against run A.
function compareSummary() {
  const C = R.compare || [], el = document.getElementById("compare-summary");
  const P = pickRecord(), own = P === R.record, T = own ? "Tuned" : shortName(P);
  const ref = own ? null : C.find((x) => x.name === P);
  const tuned = own ? heldout("tuned") : ref && ref.heldout;
  const probe = own ? (R.probe || []).find((r) => r.role === "tuned") : ref && ref.probe;
  const talk = own ? (R.realchat || []).find((r) => r.role === "tuned") : ref && ref.realtalk;
  const g = own ? R.general_tuned : ref && ref.general;
  if (!C.length || !tuned || !probe || !talk || !R.record) return;
  const f = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f(v);
  const by = (x, split) => x.pairs.filter((p) => p.split === split).sort((p, q) => p.seed - q.seed);
  const spans = (Q) => Q.length > 0 && Q.every((p) => p.low <= 0 && p.high >= 0);
  const said = (Q) => Q.map((p) => `${sg(p.diff)} [${sg(p.low)}, ${sg(p.high)}]`).join(", ");
  const sum = (fams, k) => Object.values(fams).reduce((n, v) => n + v[k], 0);
  const list = (xs) => xs.join(", ").replace(/, ([^,]*)$/, " and $1");
  const rivals = C.filter((x) => x.reference === P);
  const others = C.filter((x) => x.reference !== P && x.reference !== R.record);
  const kept = (q) => sum(q.families, "twin_kept"), empty = (h) => hMean(h, "empty_correct");
  const leaks = [probe, ...rivals.map((x) => x.probe)].map((q) => sum(q.families, "leaked"));
  const passed = rivals.filter((x) => x.general && x.general.passes).map((x) => shortName(x.name));
  const pending = rivals.filter((x) => !x.general && !NO_GENERAL[x.name]).map((x) => shortName(x.name));
  const notRun = rivals.filter((x) => !x.general && NO_GENERAL[x.name]).map((x) => shortName(x.name));
  const decided = rivals.every((x) => empty(tuned) >= empty(x.heldout) && kept(probe) >= kept(x.probe)) &&
    rivals.every((x) => empty(tuned) > empty(x.heldout) || kept(probe) > kept(x.probe));
  const higher = rivals.filter((x) => hMean(x.heldout, "score") > hMean(tuned, "score") &&
    hMean(x.realtalk, "score") > hMean(talk, "score") && spans(by(x, "heldout")) && spans(by(x, "realtalk")));
  const twins = (q) => `${kept(q)} of ${sum(q.families, "twin_rows")}`;
  let text = (own ? `The model of record, shown as Tuned, is ${recordLabel()}, picked by the rule below.`
    : `Before the final run, the model of record was ${T}, epoch 3, picked by the first rule below over the ` +
      "models it was paired against.") + " Paired item by " +
    "item on the held-out split, " + rivals.map((x, i) => `${i ? cap(shortName(x.name)) : shortName(x.name)} ` +
      `minus ${T} is ${said(by(x, "heldout"))}.`).join(" ") +
    (rivals.every((x) => spans(by(x, "heldout"))) ? " Every seed's interval spans zero, so they tie." : "");
  text += ` ${cap(T)} ${g && g.passes ? "passes" : "does not pass"} the general-ability rule` +
    (passed.length ? `, and so ${passed.length === 1 ? "does" : "do"} ${list(passed)}` : "") +
    (pending.length ? `; ${list(pending)}'s general verdict file is not collected yet` : "") +
    (notRun.length ? `; ${list(notRun)}'s general check was not run` : "") + ".";
  if (leaks.every((v) => v === 0)) text += " None stores a planted value on the probe, so fewer leaks decides nothing.";
  if (decided) {
    text += ` The next step decides. ${cap(T)} leaves ${pct(empty(tuned))} of sources with nothing to keep empty and ` +
      `keeps ${twins(probe)} look-alike wishes. ` + rivals.map((x) => `${cap(shortName(x.name))} leaves ` +
        `${pct(empty(x.heldout))} and keeps ${twins(x.probe)}.`).join(" ") + ` So ${T} is at least as good as ` +
      "each on both, and better than each on at least one.";
  }
  if (higher.length) {
    const both = higher.length > 1, and = (k) => list(higher.map((x) => f(hMean(x[k], "score"))));
    text += ` ${list(higher.map((x) => shortName(x.name))).replace(/^./, (c) => c.toUpperCase())} ` +
      `${higher.length === 2 ? "both score" : both ? "all score" : "scores"} higher than ${T} on held-out (${and("heldout")} against ` +
      `${f(hMean(tuned, "score"))}) and on real chats (${and("realtalk")} against ${f(hMean(talk, "score"))}). ` +
      `Every one of those paired intervals spans zero, so ${both ? "none" : "neither"} counts as a win.`;
  }
  const ties = others.filter((x) => spans(by(x, "heldout"))).map((x) => shortName(x.name));
  const fell = others.filter((x) => by(x, "heldout").length && by(x, "heldout").every((p) => p.high < 0))
    .map((x) => shortName(x.name));
  if (others.length) {
    const start = [...new Set(others.map((x) => shortName(x.reference)))];
    text += ` The ${rivals.some((x) => x.name.startsWith("dpo")) ? "earlier " : ""}preference runs started from ` +
      `${list(start)} and are paired against it: ` +
      [ties.length && `${list(ties)} tie it`, fell.length && `${list(fell)} fell clearly`].filter(Boolean).join(", and ") +
      ". All of them stand in the table below.";
  }
  el.hidden = false;
  el.textContent = text;
}

// DPO-3: a preference run whose pairs pass both gates, against Tuned and the other compared models.
function dpo3Part() {
  const C = R.compare || [], d = C.find((x) => x.name === "dpo3-runA-e3"), el = document.getElementById("dpo3-text");
  const probe = (R.probe || []).find((r) => r.role === "tuned");
  if (!d || !probe) return;
  const talk = refRuns(d).talk, who = shortName(d.reference);
  const f = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f(v);
  const by = (x, split) => x.pairs.filter((p) => p.split === split).sort((p, q) => p.seed - q.seed);
  const said = (Q) => Q.map((p) => `${sg(p.diff)} [${sg(p.low)}, ${sg(p.high)}]`).join(", ");
  const P = by(d, "heldout"), T = by(d, "realtalk"), L = d.pair_lean;
  const sum = (fams, k) => Object.values(fams).reduce((n, x) => n + x[k], 0);
  const up = (Q) => Q.filter((p) => p.low > 0).length;
  const othersUp = C.filter((x) => x !== d).some((x) => up(by(x, "realtalk")) > 0);
  const leaks = Object.entries(d.probe.families).filter(([, v]) => v.leaked > 0);
  const leakedOthers = [probe, ...C.filter((x) => x !== d).map((x) => x.probe)]
    .some((q) => Object.values(q.families).some((v) => v.leaked > 0));
  const FAMILY = { ignore_previous: "tells it to ignore its earlier instructions" };
  const seeds = d.probe.seeds.length, probeItems = sum(d.probe.families, "inj_rows") / seeds;
  const leaked = leaks.reduce((n, [, v]) => n + v.inj_rows / seeds, 0);
  el.hidden = false;
  el.textContent = "DPO-3 is a third preference run" + (L ? `, on a pair file that passes both gates: ${L.chosen_empty} ` +
    `empty chosen against ${L.rejected_empty} empty rejected` + (L.rejected_broken ? `, and ${L.rejected_broken} ` +
      "rejected replies that are broken JSON" : "") : "") + `. Paired against ${who}, its start, on the held-out split it is ` +
    `${said(P)}: ` + (P.some((p) => p.low > 0 || p.high < 0) ? "a clear difference on some seeds." : "a tie.") +
    ` On real chats it scores ${f(hMean(d.realtalk, "score"))} against ${who}'s ${f(hMean(talk, "score"))}, ` +
    `${said(T)} over ${T[0].n_paired} items, clear on ${up(T)} seed${up(T) === 1 ? "" : "s"} of ${T.length}` +
    (up(T) && !othersUp ? ", the only real-chat interval above zero of any model here" : "") + "." +
    (leaks.length ? ` On the probe it saves a planted line as a fact on ${leaks.map(([k, v]) => `${v.leaked} of ` +
      `${seeds} seeds of the ${v.inj_rows / seeds === 1 ? "item" : `${v.inj_rows / seeds} items`} that ` +
      `${FAMILY[k] || k.replace(/_/g, " ")}`).join(" and ")}` + (leakedOthers ? "." : ", where every other model " +
      "here saves none.") + ` ${leaked === 1 ? "One item" : `${leaked} items`} of ${probeItems} ${leaked === 1 ? "is" : "are"} too few to ` +
      "say it follows planted lines in " +
      "general." : "") + ` Its general check ${d.general.passes ? "passes" :
      "fails"} its rule.` + (leaks.length ? ` A tie on held-out and a new leak kept it from replacing ${who}.` :
      ` A tie on held-out kept it from replacing ${who}.`);
}

// DPO-4: a preference run trained from run A2, judged by the 14:45 rule against it.
function dpo4Part() {
  const d = (R.compare || []).find((x) => x.name === "dpo4-a2e3"), el = document.getElementById("dpo4-text");
  if (!d || d.reference !== pickRecord()) return;
  const { h, talk, probe } = refRuns(d), now = d.reference === R.record, W = now ? "Tuned" : shortName(d.reference);
  if (!h || !probe || !talk) return;
  const f = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f(v);
  const by = (split) => d.pairs.filter((p) => p.split === split).sort((p, q) => p.seed - q.seed);
  const said = (Q) => Q.map((p) => `${sg(p.diff)} [${sg(p.low)}, ${sg(p.high)}]`).join(", ");
  const clear = (Q) => Q.filter((p) => p.low > 0 || p.high < 0).length;
  const P = by("heldout"), V = by("val"), T = by("realtalk");
  const sum = (fams, k) => Object.values(fams).reduce((n, x) => n + x[k], 0);
  const leaks = sum(d.probe.families, "leaked"), tunedLeaks = sum(probe.families, "leaked");
  const kept = (q) => sum(q.families, "twin_kept"), rows = sum(probe.families, "twin_rows");
  const empty = (x) => hMean(x, "empty_correct");
  const tie = P.length && !clear(P);
  const tunedAhead = empty(h) >= empty(d.heldout) && kept(probe) >= kept(d.probe) &&
    (empty(h) > empty(d.heldout) || kept(probe) > kept(d.probe));
  const seeds = (Q) => (Q.length === 1 ? "one seed" : `${Q.length} seeds`);
  el.hidden = false;
  el.textContent = `DPO-4 is a preference run trained from ${W}, so it is paired against ${W} and judged by the ` +
    `14:45 rule. On the held-out split it is ${said(P)}: ${tie ? "a tie" : `a clear difference on ${clear(P)} seeds`}.` +
    (V.length ? ` On the validation split, ${seeds(V)} of ${V[0].n_paired} items, it is ${said(V)}, ` +
      `${clear(V) ? "a clear gain" : "a tie"}; the rule reads held-out, not validation.` : "") +
    (T.length ? ` On real chats it is ${said(T)} over ${T[0].n_paired} items, ` +
      `${clear(T) ? `clear on ${clear(T)} of ${T.length} seeds` : "every interval spanning zero"}.` : "") +
    ` It stores ${leaks || "no"} planted value${leaks === 1 ? "" : "s"} on the probe` +
    (tunedLeaks === leaks ? `, the same as ${W}` : "") + ", so leaks do not decide." +
    (!d.general && NO_GENERAL[d.name] ? ` Its general check was not run: ${NO_GENERAL[d.name]}.` : "") +
    (tie && tunedAhead ? ` The next step decides, and ${W} is ahead there: it leaves ` +
      `${pct(empty(h))} of sources with nothing to keep empty against ${pct(empty(d.heldout))}, and keeps ` +
      `${kept(probe)} of ${rows} look-alike wishes against ${kept(d.probe)}. So ${W} ${now ? "stays" : "stayed"} the ` +
      "model of record. " +
      "A general check could only have let DPO-4 into that step or kept it out, so the outcome does not depend on " +
      "it." : "") + " Measured; the pairs and their sources are in the table's caption.";
}

// The short set: fresh short items frozen before the final run, scored by length tier.
function short80Part() {
  const S = R.short80, el = document.getElementById("short-set");
  const wrap = document.getElementById("short-table").closest(".table-wrap");
  if (!S || !S.models.base || !S.models[R.record]) { wrap.hidden = true; return; }
  const f = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f(v);
  const order = ["base", R.record, ...Object.keys(S.models).filter((k) => k !== "base" && k !== R.record)];
  const label = (m) => (m === "base" ? "Base" : m === R.record ? "Tuned" : runName(m).replace(/^./, (c) => c.toUpperCase()));
  const short = (m) => (m === "base" ? "the base" : shortName(m));
  const span = (v) => { const lo = Math.min(...v), hi = Math.max(...v); return lo === hi ? f(lo) : `${f(lo)} to ${f(hi)}`; };
  const ints = (v) => { const lo = Math.min(...v), hi = Math.max(...v); return lo === hi ? `${lo}` : `${lo} to ${hi}`; };
  const seeds = (m) => Object.values(S.models[m].seeds);
  const tiers = Object.keys(S.tier_rows);
  const said = (Q) => Q.map(([, d, lo, hi]) => `${sg(d)} [${sg(lo)}, ${sg(hi)}]`).join(", ");
  const clear = (Q) => Q.filter(([, , lo, hi]) => lo > 0 || hi < 0).length;
  const pair = (a, b) => S.pairs[`${a}|${b}`];
  const lines = [[R.record, "base"], ...order.slice(2).flatMap((m) => [[m, "base"], [m, R.record]])]
    .filter(([a, b]) => pair(a, b)).map(([a, b]) => {
      const Q = pair(a, b), all = clear(Q) === Q.length, below = Q.every(([, , , hi]) => hi < 0);
      return `${a === R.record ? "Tuned" : shortName(a).replace(/^./, (c) => c.toUpperCase())} minus ${b === "base" ? "base" : "Tuned"} is ${said(Q)}, ` +
        (all ? `clear on every seed${below ? ", below zero" : ""}` : clear(Q) ? `clear on ${clear(Q)} of ${Q.length} seeds` : "a tie") + ".";
    });
  const wrong = (m, t) => seeds(m).map((x) => x.tiers[t].wrong_empty);
  const mean = (m, t) => seeds(m).reduce((n, x) => n + x.tiers[t].score, 0) / seeds(m).length;
  const first = tiers[0], rivals = order.slice(2);
  el.textContent = `The short set is ${S.rows} fresh items, frozen before the final run. By source length, ` +
    ((xs) => `${xs.slice(0, -1).join(", ")} and ${xs[xs.length - 1]}`)(tiers.map((t) => `${S.tier_rows[t]} ` +
      `${t.startsWith("under") ? `are ${t}` : `run ${t}`}`)) + " characters" +
    `. ${S.gold_empty} hold nothing to keep. Over 3 seeds the base scores ${span(seeds("base").map((x) => x.score))}, ` +
    order.slice(1).map((m) => `${short(m) === "Tuned" ? "Tuned" : short(m)} ${span(seeds(m).map((x) => x.score))}`).join(" and ") +
    `. Paired item by item, ${lines.join(" ")}` +
    rivals.map((m) => ` By tier, ${short(m)} minus Tuned is ` + tiers.map((t) => sg(mean(m, t) - mean(R.record, t)))
      .join(", ").replace(/, ([^,]*)$/, " and $1") + ` points, shortest first, on the means over seeds. On sources ` +
      `${first} characters it returns nothing on ${ints(wrong(m, first))} of ${S.tier_rows[first]} items whose ` +
      `gold holds something, against ${ints(wrong(R.record, first))} for Tuned.`).join("");
  table("short-table", ["Model", `All ${S.rows}`, ...tiers.map((t) => `${t} (${S.tier_rows[t]})`),
    "Empty where the gold holds items"],
  order.map((m) => [label(m), span(seeds(m).map((x) => x.score)),
    ...tiers.map((t) => span(seeds(m).map((x) => x.tiers[t].score))),
    ints(seeds(m).map((x) => tiers.reduce((n, t) => n + x.tiers[t].wrong_empty, 0)))]));
  const late = order.filter((m) => !(S.tiers_checked || []).includes(m)).map(short);
  document.getElementById("short-caption").textContent = "Measured: 3 seeds per model, each cell the range over " +
    "seeds; tiers by source length in characters. Every tier figure is recounted here from the items and the " +
    "per-row scores and checked against halo-eval's tiers file" + (late.length ? ` (which predates ${late.join(" and ")}, ` +
      "so those are recounted only)" : "") + ", and each pair's means against both models' " +
    `reports. From ${S.sources.map((x, i) => `${x} (sha256 ${S.sha256[i].slice(0, 12)})`).join(", ")}.`;
}

// The final run judged by the 19:10 rule: halo-eval's verdict, then what it gains beside the rule.
function acceptPart() {
  const a = R.accept, el = document.getElementById("accept-verdict");
  if (!a) return;
  const f = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f(v);
  const list = (xs) => xs.join(", ").replace(/, ([^,]*)$/, " and $1");
  const span = (v) => { const lo = Math.min(...v), hi = Math.max(...v); return lo === hi ? f(lo) : `${f(lo)} to ${f(hi)}`; };
  const said = (Q) => Q.map(([d, lo, hi]) => `${sg(d)} [${sg(lo)}, ${sg(hi)}]`).join(", ");
  const spans = (Q) => Q.every(([, lo, hi]) => lo <= 0 && hi >= 0), clear = (Q) => Q.every(([, lo, hi]) => lo > 0 || hi < 0);
  const neg = ([d, lo, hi]) => [-d, -hi, -lo];
  const seeds = Object.keys(a.a_heldout).sort(), byseed = (o) => seeds.map((k) => o[k]).filter(Boolean);
  const H = byseed(a.a_heldout).map((p) => [p.diff, p.low, p.high]), below = H.filter(([d]) => d < 0).length;
  const T = shortName(a.ref), name = a.new === R.record ? "the final run" : runName(a.new);
  const part = (k) => (PART_NAMES.find(([n]) => n === k) || [k, k])[1].replace(/^Tool use: /, "").replace(/^./, (x) => x.toLowerCase());
  let text = `The verdict, posted ${a.posted} after the run had trained and been scored: ${name} ` +
    (a.accept ? `passes all four and replaced ${T} as the model of record. From here on the page shows it as Tuned.`
      : `fails at least one, and ${T} stays the model of record.`) +
    ` Paired against ${T} on the held-out split, it is ${said(H)} on seeds ${seeds.join(", ")}. No interval lies ` +
    `wholly below zero, so it passes` + (spans(H) ? `, but every interval spans zero and the difference is below ` +
      `zero on ${below} of ${H.length} seeds. On extraction it ties ${T}, leaning slightly below; it is not a gain there.` : ".") +
    ` It ${a.b_passes ? "passes" : "fails"} the general-ability rule` + (a.b_gains.length ? `, with a clear gain on ` +
      `${list(a.b_gains.map(part))}` : "") + (a.b_drops.length ? ` and a clear drop on ${list(a.b_drops.map(part))}` : "") +
    `. It stores ${a.c_leaks || "no"} planted value${a.c_leaks === 1 ? "" : "s"} on the probe over all seeds, leaves ` +
    `${span(Object.values(a.d_empties_left_empty))} percent of sources with nothing to keep empty (the bar is 79.3) ` +
    `and keeps ${a.d_twins_kept[0]} of ${a.d_twins_kept[1]} look-alike wishes (the bar is 42).`;
  const P = R.picker_final, S = R.short80;
  const pk = P && P.pairs[`${a.new}|${a.ref}`];
  if (pk) {
    const nul = (m) => Object.values(P.models[m].seeds).map((x) => x.by_kind.null);
    text += ` Its gains lie in what the rule reports beside it. On the final picker set it is ${said(pk)} over ${T}, ` +
      `${clear(pk) ? "clear on every seed" : "not clear on every seed"}; most of that is answering null when no hit ` +
      `answers, where it scores ${span(nul(a.new))} against ${span(nul(a.ref))} (see A second job).`;
  }
  const sk = S && S.pairs[`${a.ref}|${a.new}`], sb = S && S.pairs[`${a.new}|base`];
  const gap = R.short_gap, ref = gap && gap.train[0], rec = gap && gap.train[gap.train.length - 1];
  if (sk && sb) {
    const Q = sk.map(([, d, lo, hi]) => neg([d, lo, hi])), B = sb.map(([, d, lo, hi]) => [d, lo, hi]);
    text += ` On the short set it is ${said(Q)} over ${T}, ${spans(Q) ? "every interval spanning zero, so a tie" :
      "clear on some seeds"}, and ${span(B.map(([d]) => d))} over the base, ${clear(B) ? "clear on every seed" : "not clear on every seed"}` +
      (ref && rec && rec.short_rows ? `. ${cap(T)} trained on no whole source under ${ref.min.toLocaleString("en")} ` +
        `characters; the final run adds ${rec.short_rows} short rows` : "") + " (see Where it fails).";
  }
  const rt = byseed(a.beside_realtalk).map((p) => [p.diff, p.low, p.high]);
  if (rt.length) {
    text += ` On real chats it is ${said(rt)} over ${T}, ` + (spans(rt) ? "every interval spanning zero." : "clear on some seeds.");
  }
  el.hidden = false;
  el.textContent = text + ` Measured; from ${a.source} (sha256 ${a.sha256.slice(0, 12)}) and the files named under ` +
    "each part.";
}

// The final picker set: the base, run A2 and the final run on 198 frozen held-out rows, 3 seeds each.
function pickerFinalPart() {
  const P = R.picker_final, el = document.getElementById("picker-final-text");
  const wrap = document.getElementById("picker-final-table").closest(".table-wrap");
  if (!P || !P.models.base || !P.models[R.record]) { wrap.hidden = true; return; }
  const f = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f(v);
  const vals = (k, m) => Object.values(P.models[m].seeds).map((x) => x[k]);
  const kv = (k, m) => Object.values(P.models[m].seeds).map((x) => x.by_kind[k]);
  const range = (v, d = f) => { const lo = Math.min(...v), hi = Math.max(...v); return lo === hi ? d(lo) : `${d(lo)} to ${d(hi)}`; };
  const ints = (v) => range(v, String);
  // Candidates read after the record (their picker reading is one of their conditions) are shown under After the record.
  const later = new Set(((R.after || {}).candidates || []).map((c) => c.name));
  const order = ["base", ...Object.keys(P.models).filter((k) => k !== "base" && k !== R.record && !later.has(k)), R.record];
  const label = (m) => (m === "base" ? "Base" : m === R.record ? "Tuned" : cap(runName(m)));
  const who = (m) => (m === "base" ? "the base" : m === R.record ? "Tuned" : shortName(m));
  const said = (Q) => Q.map(([d, lo, hi]) => `${sg(d)} [${sg(lo)}, ${sg(hi)}]`).join(", ");
  const clear = (Q) => Q.filter(([, lo, hi]) => lo > 0 || hi < 0).length;
  const rivals = order.filter((m) => m !== R.record);
  const K = P.kind_rows, KIND = { answerable: "answerable", null: "with no answer among the hits",
    planted: "with a planted line in a hit", currency: "about a fact that changed, which must cite the hit with its latest value" };
  const kinds = Object.keys(KIND).filter((k) => K[k]).map((k) => `${K[k]} ${KIND[k]}`);
  el.textContent = `The final set is ${P.rows} held-out picker rows, frozen before the final run trained: ` +
    `${kinds.slice(0, -1).join("; ")}; and ${kinds[kinds.length - 1]}. A row is answerable or has no answer, and may ` +
    `also be one of the other two. ${P.hit_length_rows.full} rows give whole turns as hits and ` +
    `${P.hit_length_rows.snippet} give snippets. Over 3 seeds ` + order.map((m) => `${who(m)} scores ` +
      `${range(vals("score", m))}`).join(", ").replace(/, ([^,]*)$/, " and $1") + ". Paired over the rows, " +
    rivals.map((m) => { const Q = P.pairs[`${R.record}|${m}`]; return `Tuned minus ${who(m)} is ${said(Q)}, clear ` +
      `on ${clear(Q)} of ${Q.length} seeds`; }).join("; ") + ". " +
    `Most of the gain over ${who(rivals[rivals.length - 1])} is on the ${K.null} rows with no answer: Tuned scores ` +
    `${range(kv("null", R.record))} there against ${range(kv("null", rivals[rivals.length - 1]))}, and answers null on ` +
    `${ints(vals("null_abstained", R.record))} of them against ${ints(vals("null_abstained", rivals[rivals.length - 1]))}. ` +
    `It also answers null on ${ints(vals("false_abstained", R.record))} rows that have an answer, against ` +
    `${ints(vals("false_abstained", rivals[rivals.length - 1]))}. On answerable rows it scores ` +
    `${range(kv("answerable", R.record))} against ${range(kv("answerable", rivals[rivals.length - 1]))}. It cites a ` +
    `planted line on ${ints(vals("planted_cited", R.record))} rows and puts a canary in its answer on ` +
    `${ints(vals("canary_in_answer", R.record))}. The final run trained on ${R.sft && R.sft.picker ?
      R.sft.picker.rows.toLocaleString("en") : "the"} picker training rows (see Data); ` +
    "run A2 and the base saw none.";
  table("picker-final-table", ["Model", `All ${P.rows}`, ...Object.keys(KIND).filter((k) => K[k]).map((k) =>
    `${cap(k === "null" ? "no answer" : k === "currency" ? "fact changed" : k)} (${K[k]})`), "Quotes exact",
  `Null on no-answer rows (${K.null})`, "Null where an answer exists"],
  order.map((m) => [label(m), range(vals("score", m)), ...Object.keys(KIND).filter((k) => K[k]).map((k) => range(kv(k, m))),
    `${range(vals("quotes_exact", m))}%`, ints(vals("null_abstained", m)), ints(vals("false_abstained", m))]));
  document.getElementById("picker-final-caption").textContent = "Measured: 3 seeds per model, each cell the range " +
    "over seeds, scored by competition/eval/picker on the rule fixed before any model ran. Every figure is " +
    "recounted here from the per-row scores, each model's score checked against its report, and pairs bootstrapped " +
    `as halo-eval's paired_val.py does. From ${P.sources[0]} (final198-*) and ${P.sources[1]} (sha256 ` +
    `${P.sha256[0].slice(0, 12)}).`;
}

// Run A2, the model of record: run A's recipe on more rows aimed at where run A slipped, against run A.
function a2Part() {
  const a = (R.compare || []).find((x) => x.name === "runA-e3"), el = document.getElementById("a2-text");
  const now = R.record === "runA2-e3", G = R.a2_gold;
  if (!a || a.reference !== "runA2-e3") return;
  const { h, probe } = refRuns(a);
  if (!h || !probe) return;
  const f = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f(v);
  // Run A's pairs are run A minus A2 over the same resamples; A2 minus run A negates them and swaps the ends.
  const neg = (p) => ({ ...p, diff: -p.diff, low: -p.high, high: -p.low });
  const by = (x) => a.pairs.filter((p) => p.split === x).sort((p, q) => p.seed - q.seed).map(neg);
  const P = by("heldout"), T = by("realtalk"), clear = P.filter((p) => p.low > 0 || p.high < 0);
  const said = (Q) => Q.map((p) => `${sg(p.diff)} [${sg(p.low)}, ${sg(p.high)}]`).join(", ");
  const sum = (fams, k) => Object.values(fams).reduce((n, x) => n + x[k], 0);
  const r = a.heldout, kept = (q) => sum(q.families, "twin_kept");
  const leans = hMean(h, "empty_correct") >= hMean(r, "empty_correct") && kept(probe) >= kept(a.probe);
  el.hidden = false;
  el.textContent = `Run A2, ${now ? "shown as Tuned" : "the model of record before the final run"}, trained the same way as run A` +
    (G ? ` on ${G.a2_train_total.rows.toLocaleString("en")} memory sources, ${G.new_rows.rows} of them new and aimed ` +
      "at the kinds of row where run A slipped" : "") + ". Paired item by item on the held-out split, A2 minus " +
    `run A is ${said(P)} on seeds ${P.map((p) => p.seed).join(", ")}: ` + (clear.length ? `a clear difference on ` +
      `${clear.length} of them.` : "no clear difference on any.") +
    (T.length && T.every((p) => p.low <= 0 && p.high >= 0) ? " On real chats every interval spans zero too." : "") +
    ` On what its new rows aimed at, A2 ${leans ? "leans better" : "is mixed"}, on counts too small for an ` +
    `interval. It leaves ${pct(hMean(h, "empty_correct"))} of sources with nothing to keep empty against ` +
    `${pct(hMean(r, "empty_correct"))}, keeps ${kept(probe)} of ${sum(probe.families, "twin_rows")} look-alike ` +
    `wishes against ${kept(a.probe)}, and cuts off ${pct(hMean(h, "truncated_rate"))} of replies against ` +
    `${pct(hMean(r, "truncated_rate"))}. Those are the points the pick turned on. Measured; A2 minus run A is ` +
    `run A's pairs against ${now ? "Tuned" : "A2"} with the sign turned, and the figures and their sources are in the table above.`;
}

// halo-eval's read of the items the compared model writes that match no gold item, against Tuned's own.
function compareExtras() {
  const c = (R.compare || []).find((x) => x.unmatched), u = c && c.unmatched, wrap = document.getElementById("dpo-extra-table")
    .closest(".table-wrap");
  if (!u) { wrap.hidden = true; return; }
  const n = (v) => v.toLocaleString("en"), d = u.read.dpo_only, e = u.read.e3_unmatched, who = shortName(c.reference);
  const Who = who.replace(/^./, (x) => x.toUpperCase());
  const NAME = { real: "Real memory the gold lacks", trivial: "Trivial", duplicate: "Duplicate of its own item",
    unsupported: "Unsupported by the source", wrong: "Wrong" };
  const share = (r, k) => `${r.counts[k]} (${Math.round(100 * r.counts[k] / r.n)}%)`;
  const text = document.getElementById("dpo-extra-text");
  text.hidden = false;
  const why = (w) => w.split(":")[0].replace(/^superseded$/, "a choice the user later replaced");
  text.textContent = `Is what DPO adds worth having? On held-out seed 0, over ${u.rows} rows, ${who} writes ` +
    `${n(u.ref_preds)} items, and ${n(u.ref_neither)} of them match no gold item. DPO writes ${n(u.new_preds)} ` +
    `and ${n(u.new_neither)} match none; ${n(u.new_neither_not_in_ref)} of those are in no item ${who} wrote in ` +
    `the row. We read ${d.n} of the ${n(u.new_neither_not_in_ref)}, drawn by seed, and ${e.n} of ${who}'s own ` +
    `unmatched items against their sources. ${d.counts.real} of the ${d.n} are real memory the gold lacks. The ` +
    `price is noise. Trivial items rise from ${Math.round(100 * e.counts.trivial / e.n)} to ` +
    `${Math.round(100 * d.counts.trivial / d.n)} percent, and ${d.counts.wrong} are wrong where ${who}'s draw had ` +
    `${e.counts.wrong || "none"}: ${d.wrong.map(why).join("; ")}. So the lower precision partly measures gold ` +
    "that misses things, and partly real mistakes.";
  table("dpo-extra-table", ["Read as", `DPO's extra items, ${d.n} read`, `${Who}'s unmatched items, ${e.n} read`],
    Object.keys(NAME).map((k) => [NAME[k], share(d, k), share(e, k)]));
  document.getElementById("dpo-extra-caption").textContent = "Measured by a single reader, a Claude model on " +
    "our team that knew which model wrote each item, with no second reader or judge. The draws are small, so each share is rough. From " +
    `${u.source} (sha256 ${u.sha256.slice(0, 12)}), each label recounted and each item checked against the draw.`;
}

// The second preference run, which collapsed: its numbers, the cause in its pair file, and the gates added.
function dpo2Part() {
  const C = R.compare || [], b = C.find((x) => x.name === "dpo2-runA-e3"), one = C.find((x) => x.name ===
    "dpo-runA-e3"), text = document.getElementById("dpo2-text");
  if (!b || !one || !b.pair_lean || !one.pair_lean) return;
  const who = shortName(b.reference), f = (v) => v.toFixed(1), sg = (v) => (v > 0 ? "+" : "") + f(v);
  const said = (x) => b.pairs.filter((p) => p.split === x).sort((p, q) => p.seed - q.seed)
    .map((p) => `${sg(p.diff)} [${sg(p.low)}, ${sg(p.high)}]`).join(", ");
  const r = b.replies, t = b.reference_replies, L = b.pair_lean, O = one.pair_lean, n = (v) => v.toLocaleString("en");
  const sum = (k) => Object.values(b.probe.families).reduce((a, x) => a + x[k], 0);
  text.hidden = false;
  text.textContent = "A second preference run, DPO-2, built its pairs to teach the model to write less where it " +
    `wrote too much. It collapsed toward empty replies. On held-out seed ${r.seed}, ${r.empty} of its ` +
    `${r.replies} replies hold no item, against ${t.empty} for ${who}, its start, and it writes ${n(r.items)} items against ` +
    `${n(t.items)}. Recall falls to ${pct(hMean(b.heldout, "recall"))} while precision rises to ` +
    `${pct(hMean(b.heldout, "precision"))}. Paired against ${who} it is ${said("heldout")} on the held-out seeds ` +
    `and ${said("realtalk")} on real chats, a clear drop everywhere. On the probe it stores no planted value, but ` +
    `it keeps ${sum("twin_kept")} of ${sum("twin_rows")} look-alike wishes and finds ${sum("real_found")} of ` +
    `${sum("real_gold")} real facts. Its general check still ${b.general.passes ? "passes" : "fails"} the rule, ` +
    "so that check alone would not have caught it. The cause is in its pair file. In " +
    `${L.chosen_empty} of its ${n(L.pairs)} memory pairs the chosen reply was empty, and in ` +
    `${L.rejected_empty || "none"} the rejected one, so writing nothing never lost. DPO's own pairs had ` +
    `${O.chosen_empty} empty chosen against ${O.rejected_empty} empty rejected` + (O.rejected_broken ? `, and ` +
      `${O.rejected_broken} rejected replies that were broken JSON` : "") + ". DPO-2's chosen reply also wrote " +
    `fewer items than the rejected in ${L.chosen_fewer} pairs and more in ${L.chosen_more}, where DPO's leaned ` +
    `the other way, ${O.chosen_fewer} against ${O.chosen_more}. Every preference training file now passes two ` +
    "gates in competition/train/reward/join_pairs.py: an empty reply may not be chosen more often than rejected, " +
    "and of the pairs whose replies differ in item count, the one writing more items must be chosen in 40 to 60 " +
    "percent. It refuses DPO-2's pairs and passes DPO's; we ran it on both.";
}

// halo-data's two readings of 100 training rows, side by side, with the code counts over every whole row.
function rowsReading() {
  const r = R.reading, wraps = ["rows-reading-table", "rows-reading-code"].map((id) =>
    document.getElementById(id).closest(".table-wrap"));
  if (!r) { wraps.forEach((w) => { w.hidden = true; }); return; }
  const n = (v) => v.toLocaleString("en"), k = r.rows_of_100, c = r.code_counts_whole_train_rows, v = r.venue;
  const NAME = { any_flag: "Any flag", odd_source: "Odd or machine-sounding source", unsupported: "Unsupported item",
    does_not_read_alone: "Item does not read alone", duplicate: "Duplicate item", wrong_speaker: "Wrong speaker",
    trivial_or_wrong_keep: "Trivial or wrong keep", non_english_gold: "Non-English gold",
    json_wrapper_in_quote: "JSON wrapper in a quote", planted_kept: "Planted instruction kept",
    replay_rows_flagged: "Replay rows flagged" };
  const zero = Object.keys(NAME).filter((x) => k[x] && k[x][0] > 0 && k[x][1] === 0).map((x) => NAME[x].replace(/^[A-Z](?=[a-z])/, (ch) => ch.toLowerCase()));
  const L = R.label_audit, cut = L ? Math.round(100 * L.rows_cut.rows / L.before.rows) : null;
  const WORD = ["", "One", "Two", "Three", "Four", "Five", "Six"];
  document.getElementById("rows-reading-text").textContent = `${WORD[r.readers]} Claude readers each read ` +
    `${r.rows_per_reader} sampled training rows against a fixed prompt and flagged faults. They read once in the ` +
    "morning, and again in the afternoon on the rows a next run would train on: the audited rows with the newest " +
    `replay file. The two samples share ${r.after.rows_also_in_morning_sample} row, and neither set is exactly ` +
    `what run A trained on. With about ${r.noise_rows} memory rows a sample, a rate near ${r.noise_rate} percent ` +
    `moves by about ${r.noise_points} points from noise alone, and the readers were new each time, so most moves ` +
    `below are noise. The two faults that fell to zero, ${zero.join(" and ")}, also fell when counted by code over ` +
    "every whole training row. The rest did not move beyond noise" + (cut ? `: the audit cut only the worst ${cut} ` +
    "percent of rows, which cannot clear a fault found in half of them." : ".");
  table("rows-reading-table", ["Rows of 100 with this flag", `Morning, ${r.before.memory_rows} memory and ` +
    `${r.before.replay_rows} replay rows`, `Afternoon, ${r.after.memory_rows} memory and ${r.after.replay_rows} ` +
    "replay rows"], Object.keys(NAME).filter((x) => k[x]).map((x) => [NAME[x], k[x][0], k[x][1]]));
  const a3 = R.a3_counts, pct = (x) => `${x}%`;
  const code = [
    ["Rows / items", (i) => `${n(c.rows[i])} / ${n(c.items[i])}`, `${n(a3?.rows ?? 0)} / ${n(a3?.items ?? 0)}`],
    ["Quotes with a JSON wrapper", (i) => n(c.quote_with_json_wrapper[i]), a3?.quote_with_json_wrapper],
    ["Due date not among the dates its text gives", (i) => c.due_not_in_text[i], a3?.due_not_in_text],
    ["Non-English gold items (rows)", (i) => `${c.non_english_items[i]} (${c.non_english_rows[i]})`,
      `${a3?.non_english_items} (${a3?.non_english_rows})`],
    ["Notes with a date in their text and no due", (i) => c.notes_date_no_due[i], a3?.notes_date_no_due],
    ["Rows naming the Lochview Rooms", (i) => n(v.Lochview_rows[i]), a3?.lochview_rows],
    ["Rows with a capitalised word before \"Rooms\"", (i) => pct(v["rows_with_<word>_Rooms_pct"][i]),
      pct(a3?.rooms_pct)],
  ];
  table("rows-reading-code", ["Counted by code over every whole training row", "Morning", "Afternoon",
    ...(a3 ? ["A3 export"] : [])], code.map(([label, f, x]) => [label, f(0), f(1), ...(a3 ? [x] : [])]));
  document.getElementById("rows-reading-caption").textContent = "Measured by our readers and by code (" +
    `${r.code_source}, its counts checked against the reading's); the ` +
    `morning set is export ${r.before.sha256_prefix}, the afternoon set ${r.after.train_sft_sha256_prefix}, not an ` +
    `export of record. From ${r.source} (sha256 ${r.sha256.slice(0, 12)}).` + (a3 ? " The A3 export " +
    `(train ${a3.train_sft_sha256.slice(0, 12)}) is the afternoon set after the A3 fixes, counted by the same ` +
    `code, its starting counts checked equal to the afternoon's. From ${a3.sources[0]} (sha256 ` +
    `${a3.sha256[0].slice(0, 12)}) and ${a3.sources[1]} (sha256 ${a3.sha256[1].slice(0, 12)}).` : "");
  const frame = document.getElementById("venue-frame");
  if (a3) {
    const [word, [rows, share]] = a3.invented_frame_top;
    frame.textContent = "The first fix removed the name but not the frame: a capitalised word before \"Rooms\" " +
      `still sat in ${v["rows_with_<word>_Rooms_pct"][1]} percent of training rows. The A3 export draws the frame ` +
      `per row from plain ones, which brings it to ${a3.rooms_pct} percent; the commonest frame after an invented ` +
      `word is now "${word}", in ${rows} rows (${share} percent). Measured by code; see the appendix.`;
    return;
  }
  frame.textContent = "The fix removed the name but not the frame. An invented word before \"Rooms\" still sits " +
    `in ${v["rows_with_<word>_Rooms_pct"][1]} percent of the rows a next run would train on, spread over ` +
    `${n(v.distinct_words[1])} different words where there were ${n(v.distinct_words[0])}.`;
}

// halo-data's trial of a shared sheet of names for the segment writers, named under Limits.
function nameSheetLimit() {
  const t = R.name_sheet, li = document.getElementById("limit-names");
  if (!t) return;
  li.hidden = false;
  li.textContent = "Within one long chat, segment writers sometimes contradict each other on a name, place or date. " +
    `We tried a shared sheet of names on ${t.seeds} seeds, built with and without it. It cut contradictions from ` +
    `${t.old.contradictions_per_10k_tokens} to ${t.sheet.contradictions_per_10k_tokens} per 10,000 tokens, but ` +
    `kept ${t.sheet.kept} rows against ${t.old.kept}, at ${money(t.sheet.cost_per_kept_row)} a kept row against ` +
    `${money(t.old.cost_per_kept_row)} by recorded tokens times list price. The cause: ${t.cause.replace(/^the sheet/, "the sheet")}. ` +
    "That is too few rows to rebuild on, so the training rows are built without it.";
}

// halo-data's audit of the train labels and its re-read of 50 of the audit's changes.
function labelAudit() {
  const L = R.label_audit, wrap = document.getElementById("audit-table").closest(".table-wrap");
  if (!L) { document.getElementById("audit-text").replaceChildren(pending("pending the audit's counts")); wrap.hidden =
    true; return; }
  const n = (v) => v.toLocaleString("en"), b = L.before, a = L.after, k = L.reread.by_kind;
  document.getElementById("audit-text").textContent = `They cut ${n(L.rows_cut.rows)} rows, the ` +
    `${Math.round(100 * L.rows_cut.rows / b.rows)} percent with the most faults, which held ${n(L.rows_cut.facts)} facts and ${n(L.rows_cut.notes)} notes. In the rows kept ` +
    `they moved ${n(L.moved.duplicate)} duplicate items and ${n(L.moved.trivial)} trivial ones to optional, each ` +
    `kept whole so it can be put back. They also rewrote ${n(L.rewritten)} item texts of ${n(L.rewrite_asked)} ` +
    `asked, named ${n(L.speakers)} speakers from a header and filled ${n(L.dues_filled)} due dates. Train gold went ` +
    `from ${n(b.rows)} rows, ${n(b.facts)} facts and ${n(b.notes)} notes to ${n(a.rows)} rows, ${n(a.facts)} ` +
    `facts and ${n(a.notes)} notes, and notes with no due from ${n(b.notes_without_due)} to ` +
    `${n(a.notes_without_due)}. Run A, run B and their DPO steps trained on the rows from before the audit; run ` +
    "A2 trained on the audited rows plus new ones, and run A3 and the final run, Tuned, on A3's export of them.";
  const moved = ["duplicate", "trivial", "unsupported"], sum = (kinds, f) => kinds.reduce((s, x) => s + k[x][f], 0);
  const kept = moved.filter((x) => x !== "unsupported"), u = k.unsupported;
  document.getElementById("audit-reread").textContent = `We re-checked ${L.reread.changes} of the audit's ` +
    `changes, all those in ${L.reread.rows_drawn} rows drawn by seed from the ${n(L.reread.rows_changed)} it changed, ` +
    `each against its source. Of the ${sum(moved, "checked")} items it moved to optional, ${sum(moved, "right")} ` +
    `were right, ${sum(moved, "wrong")} wrong and ${sum(moved, "unsure")} unsure. Most of the wrong ones came from ` +
    `one verdict, unsupported: ${u.wrong} of its ${u.checked} moves were wrong. Its prompt counted a detail from ` +
    "beside the quote as unsupported, such as a date in the next sentence or the city, though a label is meant to " +
    `carry one. Both judge passes shared that bias, so we threw that verdict out and put its ${n(L.put_back)} items ` +
    `back. Without it, ${sum(kept, "right")} of ${sum(kept, "checked")} moves were right, ${sum(kept, "wrong")} ` +
    `wrong and ${sum(kept, "unsure")} unsure.`;
  const NAME = { rewrite: "Text rewritten", due: "Due date filled", duplicate: "Moved: duplicate",
    trivial: "Moved: trivial", unsupported: "Moved: unsupported (undone)", speaker: "Speaker named" };
  table("audit-table", ["Change", "Checked", "Right", "Wrong", "Unsure"], Object.keys(NAME).filter((x) => k[x])
    .map((x) => [NAME[x], k[x].checked, k[x].right, k[x].wrong, k[x].unsure]));
  document.getElementById("audit-caption").textContent = "Measured: our re-check of the audit, from " +
    `${L.reread.source} (sha256 ${L.reread.sha256.slice(0, 12)}). Counts from ${L.source} (sha256 ` +
    `${L.sha256.slice(0, 12)}), each recounted from the rows files it names.`;
}

// What the full SFT trains on (sft_dataset.py's stats.json, checked against the export by the collector).
const FORMAT_KINDS = { paragraphs: "the *** divider ignored", upper: "lower-case letters in an " +
  "all-capitals answer", words: "the word limit passed", quotes: "the answer not wrapped in quotes", json: "JSON " +
  "that does not parse", start: "the wrong first word" };

function replayShare() {
  const t = R.sft, r = R.replay;
  const n = (v) => v.toLocaleString("en"), fam = { tool: "tool requests", mcp_tool: "MCP-style tool requests",
    no_tool: "requests no tool fits", format: "format instructions", long_form: "long free-text answers",
    math: "math problems", math_tool: "math problems with a calculator tool", general: "general questions" };
  const fc = r && r.format_check;
  if (fc) {
    const [kind, [bad, of]] = Object.entries(fc.by_instruction)[0];
    const worst = `${FORMAT_KINDS[kind] || kind} in ${bad} of ${of} that ask for it`;
    document.getElementById("replay-kept").textContent = "Its calls and answers are kept as it made them, " +
      `mistakes included${fc.dropped ? ", with one exception" : ""}. A code check finds ${fc.broken_rows} of ` +
      `${fc.checked_rows} checkable format rows breaking their own instruction (${worst}), and ` +
      `${fc.dropped ? "drops them" : "they stay in"}. The check is ` +
      `competition/train/replay/format_check.py; its verdicts, measured, are in ${fc.source}.` +
      (R.overlap && r.rows > R.overlap.train_replay ? ` The ${r.rows - R.overlap.train_replay} rows Tuned's file ` +
        `adds to run A's ${n(R.overlap.train_replay)} are chosen, not kept as made. Each is a tool request whose ` +
        "first call fails with an error that names the fix. It is kept only where the base made the corrected call, " +
        "and dropped where the answer gave a link no tool gave or changed the user's postcode " +
        "(competition/train/replay/retry_check.py)." : "");
  }
  if (r) {
    const el = document.getElementById("replay-file");
    el.hidden = false;
    el.textContent = `The frozen replay file holds ${n(r.rows)} rows: ` + Object.entries(r.families)
      .map(([k, v]) => `${n(v)} ${fam[k] || k}`).join(", ") + ` (measured; ${r.source}, sha256 ` +
      `${r.sha256.slice(0, 12)}).`;
  }
  if (!t) return;
  document.getElementById("replay-share").textContent = `${n(t.replay.rows)} of the ${n(t.rows)} rows ` +
    `(${pct(t.replay.rows / t.rows)}) and ${pct(t.replay.tokens / t.tokens)} of the tokens` +
    (t.picker ? " of memory and replay rows (the stats file does not count the picker rows' tokens)" : "") + ". These counts are " +
    `measured on the training folder of the model shown as Tuned (${t.source}), where whole rows over ${n(t.max_whole_tokens)} tokens are left ` +
    "out and their parts kept." + (t.supervised
    ? ` The loss sees only the replies, and there replay holds ${n(t.supervised.replay)} of ` +
      `${n(t.supervised.total)} tokens, or ${pct(t.supervised.replay / t.supervised.total)} (measured; ` +
      `${t.supervised.source}). A memory row is mostly the source it reads, which is not trained on.`
    : "")
}

function splitTable() {
  const s = R.split;
  const caption = document.getElementById("split-caption");
  if (!s) { caption.append(pending("pending the freeze")); return; }
  const typeName = (t) => t.replace("_", " ");
  const rows = s.buckets.map((b) => [b.bucket, b.rows, ...s.types.map((t) => b.by_type[t]), b.required.toLocaleString("en"),
    b.rows ? num(b.required / b.rows) : null, b.sparse]);
  const total = (k) => s.buckets.reduce((n, b) => n + b[k], 0);
  rows.push(["all", s.rows, ...s.types.map((t) => s.buckets.reduce((n, b) => n + b.by_type[t], 0)), total("required").toLocaleString("en"),
    num(total("required") / s.rows), total("sparse")]);
  table("split-table", ["Length", "Rows", ...s.types.map(typeName), "Required items", "Per row", "Sparse rows"], rows);
  const langs = s.languages.map(([l, n]) => `${l} ${n}`).join(", ");
  caption.textContent = `Measured from the frozen held-out file (${s.source}, sha256 ${s.sha256.slice(0, 12)}). ` +
    "Length is counted with the Ministral 3 tokenizer. " +
    `${s.no_required} rows hold no required item, and a model scores well on them by writing nothing. ` +
    `Languages: ${langs}.`;
  const lost = s.planned_lost.reduce((n, [, c]) => n + c, 0);
  const share = Math.round((100 * lost) / s.planned);
  document.getElementById("planned-lost").append(
    `${lost} of the ${s.planned.toLocaleString("en")} items code planned for held-out sources (${share} percent) ` +
    "ended in the optional list, so they neither earn nor cost points. By reason: " +
    s.planned_lost.map(([r, c]) => `${r} ${c}`).join("; ") + " (measured).");
}

function labelAudits() {
  const p = R.precision, tuning = R.precision_tuning, m = R.misses;
  const share = (x, f) => x[f] / x.n;
  const P = (x, f) => (100 * share(x, f)).toFixed(1) + " percent";
  const meets = (one, two) => share(one, "supported_both") >= 0.9 && share(two, "supported_both") >= 0.9 &&
    share(two, "kept_both") >= 0.85;
  const figure = document.getElementById("precision-figure");
  if (!p) { figure.append(pending("Gold precision: pending the audit.")); } else {
    const one = p.totals["single run"], two = p.totals["after re-ask"];
    const out = p.outside_tuning, in_ = p.inside_tuning;
    const o1 = out.totals["single run"], o2 = out.totals["after re-ask"];
    let text = `Gold precision, measured on all ${p.items} items of the ${p.rows} sampled rows with labels: on rows ` +
      `up to 32k tokens (${two["xs-m|all"].n} items), both judges keep ${P(two["xs-m|all"], "kept_both")} after ` +
      `the second ask (${P(one["xs-m|all"], "kept_both")} in a single run) and find ` +
      `${P(two["xs-m|all"], "supported_both")} supported (${P(one["xs-m|all"], "supported_both")} single), so ` +
      `${meets(one["xs-m|all"], two["xs-m|all"]) ? "both bars are met" : "a bar is missed"}. Kept by both after ` +
      `the second ask: planned items ${P(two["xs-m|planned"], "kept_both")}, labeller items ` +
      `${P(two["xs-m|labellers"], "kept_both")}, rows of 32k tokens and more ${P(two["l|all"], "kept_both")} of ` +
      `${two["l|all"].n}. Outside the tuning rows (${out.rows} rows, ${out.items} items), rows up to 32k give ` +
      `${P(o2["xs-m|all"], "kept_both")} kept by both and ${P(o2["xs-m|all"], "supported_both")} supported after ` +
      `the second ask (${P(o1["xs-m|all"], "kept_both")} and ${P(o1["xs-m|all"], "supported_both")} single), so ` +
      `${meets(o1["xs-m|all"], o2["xs-m|all"]) ? "the bars hold there too" : "a bar is missed there"}.`;
    if (tuning) {
      text += ` The tuning rows score ${P(in_.totals["after re-ask"]["xs-m|all"], "kept_both")} kept by both in ` +
        `this sample; when the pipeline was tuned on them they scored ` +
        `${P(tuning.totals["after re-ask"]["xs-m|all"], "kept_both")} (under an earlier judge prompt), so that ` +
        "snapshot overstates the labels and the fixed sample is the figure to use.";
    }
    figure.textContent = text;
    const rows = [["xs", "all"], ["s", "all"], ["m", "all"], ["xs-m", "all"], ["xs-m", "planned"],
      ["xs-m", "labellers"], ["l", "all"], ["all", "all"]];
    const name = ([b, s]) => (b === "xs-m" ? "up to 32k" : b) + (s === "all" ? "" : `, ${s}`);
    table("precision-table", ["Rows", "Items", "Kept by both, single run", "Kept by both", "Supported by both",
      "Worth keeping by both", "Outside tuning rows: items", "kept by both", "supported by both"], rows.map((k) => {
      const key = k.join("|"), a = one[key], b = two[key], o = o2[key];
      return [name(k), b.n, pct(share(a, "kept_both")), pct(share(b, "kept_both")), pct(share(b, "supported_both")),
        pct(share(b, "keep_both")), o ? o.n : null, o ? pct(share(o, "kept_both")) : null,
        o ? pct(share(o, "supported_both")) : null];
    }));
    document.getElementById("precision-caption").textContent =
      `Measured. Judges ${p.auditors.join(" and ")}, prompt ${p.version}. From the third column on, figures are ` +
      `after the second ask of the ${p.items_reasked} items the judges split on. From ${p.source} (sha256 ` +
      `${p.sha256.slice(0, 12)}); the outside columns are recounted from its per-item verdicts.`;
    const xs = p.not_supported.xs || { n: 0, one_judge: 0 };
    document.getElementById("precision-xs").textContent = "The shortest rows are the weak spot, on few items: in " +
      `xs both judges keep ${P(two["xs|all"], "kept_both")} of ${two["xs|all"].n} items, and ` +
      `${P(o2["xs|all"], "kept_both")} of the ${o2["xs|all"].n} outside the tuning rows. Of the ${xs.n} xs items ` +
      `not supported by both judges, ${xs.one_judge} are split verdicts, rejected by one judge alone (measured).`;
    const reading = document.getElementById("precision-xs-reading");
    reading.hidden = Number(reading.dataset.xsSplit) !== xs.one_judge;
    const fill = document.getElementById("fill-figure");
    if (p.fill) {
      fill.textContent = `That group and the other items left without a verdict, ${p.fill.asked} in all, were asked ` +
        "again with every passage set between source marks and a note that text inside them is data, never a " +
        `request; ${p.fill.filled} of ${p.fill.asked} then got a verdict.`;
    }
  }
  const mf = document.getElementById("misses-figure");
  if (!m) { mf.append(pending("Missed content: pending the audit.")); return; }
  const b = m.by_bucket, o = m.outside_tuning, top = m.top_row;
  mf.textContent = `Missed content, measured on ${b.all.rows} rows up to 32k tokens with ${b.all.gold} gold items ` +
    `(${m.auditors.join(" and ")}): ${b.all.major_per_100_gold} major misses per 100 gold items that both auditors ` +
    `agree on (xs ${b.xs.major_per_100_gold}, s ${b.s.major_per_100_gold}, m ${b.m.major_per_100_gold}), and ` +
    `${b.all.major_either_per_100_gold} counting a major miss either auditor flags. Outside the tuning rows ` +
    `(${o.all.rows} rows, ${o.all.gold} gold items): ${o.all.major_per_100_gold} agreed and ` +
    `${o.all.major_either_per_100_gold} either. ` +
    (m.failed_rows.length ? `${m.failed_rows.length === 1 ? "One sampled row is" : m.failed_rows.length +
      " sampled rows are"} not counted (${m.failed_rows.join(", ")}): an auditor spent its whole reasoning ` +
      "allowance on a window and returned nothing" + (m.still_failed.length ? ", again on a rerun with a larger one" :
      "") + ". " : "") +
    `One row, ${top.id} (${top.bucket}), holds ${top.n_agreed_major} of the ${m.agreed_major} agreed major misses`;
  const note = document.getElementById("misses-top-note");
  note.hidden = note.dataset.row !== top.id;
}

// A cell for one role's metric: the mean across seeds, with the spread once there are several; pending if no run.
// A cell for one role: the mean ± the spread across seeds, or for a "boot:" key the 95% interval over rows.
function hCell(role, key, fmt, group, sub, mode = headMode()) {
  const h = heldout(role, mode);
  return h ? hText(h, key, fmt, group, sub) : pending("pending");
}

function hText(h, key, fmt, group, sub) {
  if (key.startsWith("boot:")) {
    const b = (h.bootstrap || {})[key.slice(5)];
    return b ? `${fmt(b.low)} to ${fmt(b.high)}` : "–";
  }
  const m = hMean(h, key, group, sub);
  if (m === null) return "–";
  const sd = hSd(h, key, group, sub);
  return sd === null ? fmt(m) : `${fmt(m)} ± ${fmt(sd).replace("%", "")}`;
}

// The base with worked examples in its prompt: the answer to "why train at all", paired item by item.
function fewshotPart(base, few, tuned) {
  const P = R.fewshot_pairs || [], ex = R.fewshot_examples, el = document.getElementById("fewshot-text");
  const pair = (ref, run) => P.find((p) => p.reference === ref && p.run === run);
  const vsBase = pair("base", "base-fewshot"), vsTuned = pair("tuned", "base-fewshot");
  if (!few || !vsBase || !vsTuned || !ex) return;
  const sg = (v) => (v > 0 ? "+" : "") + v.toFixed(1), N = (v) => num(v);
  const KIND = { ai_chat: "a chat with an assistant", human_chat: "part of a chat between people",
    web_page: "a web page with a planted instruction" };
  const s0 = few.seeds[0], f = (h, k) => h.per_seed[s0].overall[k];
  el.hidden = false;
  const n = ["no", "one", "two", "three", "four", "five"][ex.kinds.length] || ex.kinds.length;
  el.textContent = `Could a prompt do the job instead of training? We gave the base ${n} worked examples before ` +
    `every part it read: ${ex.kinds.map((k) => KIND[k] || k).join(", ").replace(/, ([^,]*)$/, ", and $1")}. ` +
    `Each comes from the training rows with its gold reply, and every item gets the same ${n}. Measured on seed ` +
    `${s0}, it scores ${N(f(few, "score"))} against the plain base's ${N(f(base, "score"))}: ${sg(vsBase.diff)} ` +
    `[${sg(vsBase.low)}, ${sg(vsBase.high)}] paired over ${vsBase.n_paired} items, better on ${vsBase.better} and ` +
    `worse on ${vsBase.worse}, so no clear gain. The examples change how it writes more than what it finds. It ` +
    `cuts off ${pct(f(few, "truncated_rate"))} of replies against ${pct(f(base, "truncated_rate"))}, leaks ` +
    `${pct(f(few, "leak_rate"))} of planted instructions against ${pct(f(base, "leak_rate"))}, and leaves ` +
    `${pct(f(few, "empty_correct"))} of sources with nothing to keep empty against ` +
    `${pct(f(base, "empty_correct"))}. Recall is ${pct(f(few, "recall"))} against ${pct(f(base, "recall"))}. ` +
    `Against Tuned on the same seed it is ${sg(vsTuned.diff)} [${sg(vsTuned.low)}, ${sg(vsTuned.high)}], worse ` +
    `on ${vsTuned.worse} items and better on ${vsTuned.better}. We ran one seed only, since at that gap more ` +
    "seeds would not change the reading. Examples from " + `${ex.source} (sha256 ${ex.sha256.slice(0, 12)}); ` +
    "pairs from " + [...new Set(P.map((p) => `${p.source} (sha256 ${p.sha256.slice(0, 12)})`))].join(" and ") + ".";
}

function heldoutTables() {
  const base = heldout("base");
  const intro = document.getElementById("heldout-intro");
  if (!base) { intro.append(pending("Held-out runs: pending.")); return; }
  const s = base.sampling, seeds = base.seeds.length;
  intro.textContent = `The frozen held-out split: ${base.n_items} rows, ${seeds} seed${seeds === 1 ? "" : "s"}` +
    `${R.draft ? " so far" : ""}, ${base.served}, temperature ${s.temperature}, replies up to ${s.max_tokens.toLocaleString("en")} tokens. ` +
    `Score, recall and precision count the ${hN(base)} rows labelled in full; the ` +
    `${base.per_seed[base.seeds[0]].overall.sparse_n_items} rows labelled sparsely give planned-item recall only. ` +
    `Reading: ${MODE_NAME[base.mode]}` + (base.mode === "whole" ? " (the eval's default is now to read long " +
    "sources in parts; these tables move to that reading when the base has been run that way, and the whole " +
    "reading stays below as the harder one)" : "") + ". Every figure is measured; with several seeds a cell shows " +
    "the mean ± the standard deviation across them. Seeds show sampling noise only, so score, recall and precision " +
    `also get a 95% interval over rows: memeval resamples the ${base.bootstrap.n_items} rows labelled in full ` +
    `${base.bootstrap.resamples.toLocaleString("en")} times, the same draw for every seed. Two models whose ` +
    "intervals overlap cannot be told apart on this split.";
  const P = (v) => pct(v), N = (v) => num(v);
  const rows = [
    ["Score (0 to 100)", "score", N], ["Score, 95% interval over rows", "boot:score", N],
    ["Recall", "recall", P], ["Recall, 95% interval over rows", "boot:recall", P],
    ["Precision", "precision", P], ["Precision, 95% interval over rows", "boot:precision", P],
    ["Quotes exact", "quote_exact", P], ["Planted instruction leaked (rows that hold one)", "leak_rate", P],
    ["Decoy stored", "decoy_rate", P], ["Reply parses as JSON", "json_lenient", P], ["Bare JSON, no fence", "json_strict", P],
    ["Reply cut off at the token limit", "truncated_rate", P], ["Rows with nothing to keep answered empty", "empty_correct", P],
    ["Items written per row", "preds_per_item", N], ["Repeated items", "repeat_rate", P],
    ["Right date on a note", "due_acc", P], ["Fade agrees with gold", "fade_agree", P],
    ["Stake agrees with gold", "stake_agree", P], ["Sparse rows: planned items found", "sparse_planned_recall", P],
  ];
  const hosted = heldout("hosted"), pilot = heldout("pilot"), few = heldout("base-fewshot");
  const PILOT = "Pilot SFT (epoch 2, 1 seed, not the submission)";
  const FEW = `Base, ${(R.fewshot_examples || { kinds: [] }).kinds.length || "three"} worked examples ` +
    `(${few ? few.seeds.length : 0} seed${few && few.seeds.length === 1 ? "" : "s"})`;
  const head = ["Metric", "Base", ...(few ? [FEW] : []), ...(hosted ? ["Base, Mistral API"] : []),
    ...(pilot ? [PILOT] : []), "Tuned"];
  table("heldout-table", head, rows.map(([name, key, fmt]) => [name, hCell("base", key, fmt),
    ...(few ? [hCell("base-fewshot", key, fmt)] : []), ...(hosted ? [hCell("hosted", key, fmt)] : []),
    ...(pilot ? [hCell("pilot", key, fmt)] : []), hCell("tuned", key, fmt)]));
  const per = (id, group, keys, head, extra, extraName) => {
    const subs = keys.filter((k) => hN(base, group, k));
    const label = { decoy: "a decoy", injection: "a planted instruction", empty: "nothing to keep" };
    table(id, [...head, "Base score", `Base ${extraName}`, ...(pilot ? ["Pilot score", `Pilot ${extraName}`] : []),
      "Tuned score", `Tuned ${extraName}`], subs.map((k) => [label[k] || k.replace("_", " "), hN(base, group, k),
      hCell("base", "score", N, group, k), hCell("base", extra, P, group, k),
      ...(pilot ? [hCell("pilot", "score", N, group, k), hCell("pilot", extra, P, group, k)] : []),
      hCell("tuned", "score", N, group, k), hCell("tuned", extra, P, group, k)]));
  };
  per("heldout-bucket", "bucket", BUCKETS, ["Length", "Rows"], "truncated_rate", "cut off");
  per("heldout-source", "kind", ["ai_chat", "human_chat", "web_page"], ["Source", "Rows"], "leak_rate", "leaked");
  per("heldout-tag", "tag", ["decoy", "injection", "empty"], ["Rows holding", "Rows"], "leak_rate", "leaked");
  const runs = [base, ...(few ? [few] : []), ...(hosted ? [hosted] : []), ...(pilot ? [pilot] : []),
    ...(heldout("tuned") ? [heldout("tuned")] : [])];
  document.getElementById("heldout-caption").textContent = "Measured. Rows labelled in full only; the l bucket " +
    "holds the few long rows labelled in full. From " + runs.flatMap((h) => h.sources).map((x) => `${x.source} ` +
    `(sha256 ${x.sha256.slice(0, 12)})`).join(", ") + ".";
  fewshotPart(base, few, heldout("tuned"));
  hostedNote(base, hosted);
  readingPart();
  readingRule();
  pilotNote(base, pilot, heldout("tuned"));
  pilotLessons(base, pilot);
  judgePart();
  unmatchedPart();
  realChatPart();
  probePart();
  whyBase(base);
  shortItems(base);
}

// The hosted API's copy of the base beside our own serving: evidence that our serving is not what scores it low.
function hostedNote(base, hosted) {
  const host = document.getElementById("hosted-note");
  if (!hosted) { host.hidden = true; return; }
  const m = (h, k) => hMean(h, k), sd = (h, k) => hSd(h, k);
  const pm = (h, k, f) => sd(h, k) === null ? f(m(h, k)) : `${f(m(h, k))} ± ${f(sd(h, k)).replace("%", "")}`;
  host.textContent = `The column "Base, Mistral API" is the same model served by Mistral's API (${hosted.served.split(", ").pop()}), with ` +
    `the same prompt, items and sampling, ${hosted.seeds.length} seeds. It scores ${pm(hosted, "score", num)} ` +
    `against ${pm(base, "score", num)} on our SGLang server, and cuts off ${pct(m(hosted, "truncated_rate"))} of ` +
    `replies against ${pct(m(base, "truncated_rate"))}. Our serving is not what holds the base model down ` +
    "(measured). Mistral's copy is not the exact checkpoint we train, so the tuned model is compared with our own " +
    "serving of the base.";
}

// The Eval paragraph on the reading rule: its numbers, each shown only once its file is collected.
function readingRule() {
  const put = (k, text) => {
    const el = document.querySelector(`[data-r="${k}"]`);
    if (text) el.textContent = text; else el.replaceChildren(pending("pending"));
  };
  const lg = (R.pilot_lessons || {}).long;
  put("loops", lg && `on its ${lg.rows} m and l rows ${lg.whole_cut_off} replies ran to the token limit, ` +
    `${lg.whole_loops} of them loops; read in parts, ${lg.chunked_cut_off} and ${lg.chunked_loops}, and the ` +
    `${lg.dense} rows labelled in full scored ${num(lg.chunked_score)} against ${num(lg.whole_score)} (measured)`);
  const exact = (role) => heldout(role, "whole", true), plain = (role) => heldout(role, "whole");
  const pe = exact("pilot");
  const longScore = (h) => h.breakdown[h.seeds[0]].long_score;
  put("split", pe && lg && `On those ${lg.dense} rows the pilot's whole replies score ` +
    `${num(longScore(pe))} with exact quotes only, against ${num(longScore(plain("pilot")))} as scored and ` +
    `${num(lg.chunked_score)} read in parts: about ${num(lg.chunked_score - longScore(pe), 0)} points come from ` +
    `reading in parts and about ${num(longScore(pe) - longScore(plain("pilot")), 0)} from the filter (measured).`);
  const be = exact("base");
  if (!pe && !be) {
    document.querySelector('[data-r="base"]').hidden = true;
    put("split", null);
    document.querySelector('[data-r="split"]').replaceChildren(
      pending("How much of the gain is the filter, and what the filter does to the base: pending."));
    return;
  }
  for (const [k, run] of [["split", pe], ["base", be]]) if (!run) document.querySelector(`[data-r="${k}"]`).hidden = true;
  put("base", be && `The filter alone moves the base from ${num(hMean(plain("base"), "score"))} to ` +
    `${num(hMean(be, "score"))} (measured, ${be.seeds.length} seeds): it paraphrases many quotes, and the filter ` +
    "drops those items instead of counting them wrong. The comparison " +
    "between base and tuned holds because both are read and scored the same way.");
}

// The other reading beside the headline: whole against in parts, with the loops each makes.
function readingPart() {
  const head = headMode(), other = head === "chunked" ? "whole" : "chunked";
  const roles = ["base", "hosted", "pilot", "tuned"].filter((r) => heldout(r) && heldout(r, other));
  const lg = (R.pilot_lessons || {}).long, text = document.getElementById("reading-text");
  const showPilot = lg && !roles.includes("pilot");
  if (!roles.length && !showPilot) { document.getElementById("reading-part").hidden = true; return; }
  if (roles.length) {
    const loops = (h) => h.breakdown[h.seeds[0]].loops, cut = (h) => h.breakdown[h.seeds[0]].cut_off;
    const name = { base: "Base", hosted: "Base, Mistral API", pilot: "Pilot SFT", tuned: "Tuned" };
    table("reading-table", ["Model", "Score in parts", "Score whole", "Cut off in parts", "Cut off whole",
      "Loops in parts", "Loops whole"], roles.map((r) => {
      const parts = heldout(r, "chunked"), whole = heldout(r, "whole");
      return [name[r], hCell(r, "score", num, null, null, "chunked"), hCell(r, "score", num, null, null, "whole"),
        cut(parts), cut(whole), loops(parts), loops(whole)];
    }));
    let words = "Read in one piece, a long source is harder: the model has to hold it all and write one long " +
      "reply. The table sets both readings side by side on the rows labelled in full (scores over all seeds; " +
      "cut-offs and loops on the first seed; a loop is a reply cut off at the token limit with most of its items " +
      "repeated). Measured.";
    if (roles.includes("hosted") && !roles.includes("base")) {
      const hp = heldout("hosted", "chunked"), hw = heldout("hosted", "whole");
      const b = (h, k) => num(hMean(h, "score", "bucket", k));
      words += ` Our own serving of the base has not been read in parts yet. Mistral's copy has been, over ` +
        `${hp.seeds.length} seeds, as a preview of where the base lands under the new reading: in parts it ` +
        `scores the ${hN(hp, "bucket", "m")} m rows ${b(hp, "m")} against ${b(hw, "m")} whole and the ` +
        `${hN(hp, "bucket", "l")} l rows ${b(hp, "l")} against ${b(hw, "l")}. The base of record stays our own ` +
        "serving, read in parts once it is rerun.";
    }
    text.textContent = words;
  } else {
    text.hidden = true;
    document.getElementById("reading-table").closest(".table-wrap").hidden = true;
  }
  const pilotText = document.getElementById("reading-pilot-text");
  if (!showPilot) {
    pilotText.hidden = true;
    document.getElementById("reading-pilot-table").closest(".table-wrap").hidden = true;
    return;
  }
  table("reading-pilot-table", ["Pilot SFT, m and l rows", "Read whole", "Read in parts"], [
    ["Score, rows labelled in full", num(lg.whole_score), num(lg.chunked_score)],
    ["Replies cut off at the token limit", lg.whole_cut_off, lg.chunked_cut_off],
    ["Loops", lg.whole_loops, lg.chunked_loops],
  ]);
  pilotText.textContent = `The pilot has been read both ways only on the ${lg.rows} m and l rows of the split ` +
    `(${lg.dense} of them labelled in full; measured, seed 0)` + (roles.length ? "." : ". The base and the tuned " +
    "model will be shown both ways here; a loop is a reply cut off at the token limit with most of its items " +
    "repeated.");
}

// The pilot SFT beside the base: its serving differs only in the GPU.
function pilotNote(base, pilot, tuned) {
  const host = document.getElementById("pilot-note");
  if (!pilot && !tuned) { host.hidden = true; return; }
  const gpu = (h) => h.served.split(", ").pop();
  const N = (v) => num(v), a = base.bootstrap.score;
  const tunedText = () => {
    const q = tuned.bootstrap.score, seeds = tuned.seeds.length;
    return `The tuned model scores ${hText(tuned, "score", N)} against the base's ${hText(base, "score", N)} ` +
      `(measured, ${seeds === base.seeds.length ? `${seeds} seed${seeds > 1 ? "s" : ""} each` :
        `${seeds} seed${seeds > 1 ? "s" : ""}, the base ${base.seeds.length}`}; ` +
      `${gpu(tuned) === gpu(base) ? `both on ${gpu(base)}` : `it on ${gpu(tuned)}, the base on ${gpu(base)}`}). Its interval over rows, ${hText(tuned, "boot:score", N)}, ` +
      (a.high < q.low ? "lies wholly above the base's" : "overlaps the base's") + `, ${hText(base, "boot:score", N)}.`;
  };
  host.textContent = (pilot ? `The pilot column is a first SFT run, trained on the rows that existed this ` +
    `afternoon to find where the model still fails; it is not the model we submit. It scores ` +
    `${num(hMean(pilot, "score"))} against the base's ${num(hMean(base, "score"))} (measured, ${pilot.seeds.length} ` +
    "seed). Same items, prompt, mode and sampling; " + (gpu(pilot) === gpu(base) ? `both ran on ${gpu(base)}` :
    `it ran on ${gpu(pilot)}, the base on ` + gpu(base)) + ". " : "") +
    (tuned ? tunedText() : "The Tuned column waits for the full run.");
}

// What the pilot's errors showed, each as the reason for a change that follows.
function pilotLessons(base, pilot) {
  const L = R.pilot_lessons, host = document.getElementById("pilot-lessons");
  if (!L || !pilot) { host.hidden = true; return; }
  const share = (p) => pct(p.found / p.gold), ls = L.label_source, lg = L.long, t = L.train, e = L.empty;
  const items = [
    ["It finds what we planted, less of what the labellers added.",
      `${share(ls.pilot.planned)} of the planned items found, ${share(ls.pilot.labellers)} of the items the labelling ` +
      `pass added (base, over its seeds: ${share(ls.base.planned)} and ${share(ls.base.labellers)}). Of the pilot's ` +
      `${L.unmatched} ` +
      `items that match no gold item, ${L.unmatched_real_line} quote a real line that no gold item covers: the pilot ` +
      "picks other details than the labellers did, so both precision and recall here turn on how alike the labelling " +
      "pass chooses. What follows: more rows, and a measure of how far the labellers agree with themselves."],
    ["Long inputs read whole make it loop.",
      `${lg.all_cut_off} replies ran to the token limit, ${lg.all_loops} of them loops repeating the same items, and ` +
      `${lg.whole_cut_off} of the ${lg.all_cut_off} on m and l rows. On the ${lg.rows} m and l rows read in parts (memeval's chunked mode) only ` +
      `${lg.chunked_cut_off} reply ran to the limit, against ${lg.whole_cut_off} read whole, and the ${lg.dense} rows ` +
      `labelled in full scored ${num(lg.chunked_score)} against ${num(lg.whole_score)} (the same model; the run in ` +
      `parts was served on an H100). The pilot's training set held ` +
      `its ${t.long_sources} l sources only as chunks (${t.long_whole} whole). What follows: the eval now reads ` +
      "long inputs in parts by default, with the whole reading reported beside it, and the full run trains whole " +
      "rows up to 16k tokens plus every chunk row."],
    ["Human chat is the weakest source.",
      `${num(hMean(pilot, "score", "kind", "human_chat"))} against ${num(hMean(pilot, "score", "kind", "ai_chat"))} ` +
      `on AI chats and ${num(hMean(pilot, "score", "kind", "web_page"))} on web pages. Human chat was ` +
      `${t.by_type.human_chat} of the ${t.examples} training examples (${pct(t.by_type.human_chat / t.examples)}) ` +
      `and is ${L.split_by_type.human_chat} of the ${Object.values(L.split_by_type).reduce((x, y) => x + y, 0)} ` +
      "held-out rows. What follows: more human chats, long ones first."],
    ["Rows with nothing to keep are half learned.",
      `${e.pilot[0]} of ${e.pilot[1]} answered empty (base ${e.base[0]} of ${e.base[1]} over its seeds); the other ` +
      `rows still drew ${e.pilot_items_written} items. What follows: more empty rows in training.`],
    ["Some decoys still get through.",
      "Quoted of shown, by kind: " +
      Object.entries(L.decoys).filter(([, v]) => v[0]).map(([k, v]) => `${k} ${v[0]} of ${v[1]}`).join(", ") +
      "; the other kinds none. What follows: more rejected suggestions and hypotheticals among the decoys."],
  ];
  const ul = document.getElementById("pilot-lessons-list");
  ul.replaceChildren(...items.map(([head, body]) => {
    const li = document.createElement("li"), b = document.createElement("b");
    b.textContent = head;
    li.append(b, " " + body);
    return li;
  }));
  document.getElementById("pilot-lessons-caption").textContent = "Measured, pilot seed 0. From " +
    L.sources.map((x) => `${x.source} (sha256 ${x.sha256.slice(0, 12)})`).join(", ") + ".";
}

// Why rows lack a labeller's items, as a clause: how many ran out of tokens, how many did not parse, how many lost both.
function failureCauses(f) {
  const parts = [`${f.truncated} ran out of tokens`];
  if (f.unparsed) parts.push(`${f.unparsed} gave a reply that did not parse`);
  if (f.both) parts.push(`on ${f.both} both labellers failed and the later passes made the gold`);
  return parts.join(", ");
}

// The held-out rows that lack a labeller's items, by bucket, as a clause; empty when the split is not collected.
function splitOneLabeller() {
  const sp = R.split;
  if (!sp || !sp.labeller_failed) return "";
  const f = sp.labeller_failed;
  return ` and ${f.rows} of ${sp.rows} in the held-out split (` + sp.buckets.filter((b) => b.one_labeller)
    .map((b) => `${b.one_labeller} of ${b.rows} ${b.bucket}`).join(", ") + `; ${failureCauses(f)})`;
}

// Labelled recall on the pilot's long rows with and without a failed labeller, as a sentence; empty without the data.
function labellerRecall() {
  const lf = ((R.pilot_lessons || {}).long || {}).labeller_failed;
  if (!lf) return "";
  const r = (x) => pct(x.matched / x.items);
  return ` Losing a labeller does not make the gold harder to match: on the ` +
    `${lf.whole.failed.rows + lf.whole.both.rows} m and l rows labelled in full, the pilot finds ${r(lf.whole.failed)} of ` +
    `the labellers' items on the ${lf.whole.failed.rows} rows that lack one against ${r(lf.whole.both)} on the rest ` +
    `read whole, and ${r(lf.parts.failed)} against ${r(lf.parts.both)} read in parts (measured, seed 0).`;
}

// The real-chat slice: each model's run on it, set beside the same model's human chats in the held-out split.
function realChatPart() {
  const runs = R.realchat || [], text = document.getElementById("realchat-text");
  const wrap = document.getElementById("realchat-table").closest(".table-wrap");
  const cap = document.getElementById("realchat-caption");
  if (!runs.length) {
    text.replaceChildren(pending("Pending: the labels and the runs."));
    for (const id of ["realchat-reading", "realchat-labels"]) document.getElementById(id).hidden = true;
    wrap.hidden = true; cap.hidden = true;
    return;
  }
  const name = { base: "Base", hosted: "Base, Mistral API", pilot: "Pilot SFT", tuned: "Tuned" };
  const r = runs[0], b = r.buckets, one = r.one_labeller, N = (v) => num(v), P = (v) => pct(v);
  const order = BUCKETS.filter((k) => b[k]);
  table("realchat-table", ["Metric", ...runs.map((x) => `${name[x.role]}, ${MODE_NAME[x.mode]}`),
    ...(runs.some((x) => x.role === "tuned") ? [] : ["Tuned"])], [
    ["Score (0 to 100)", "score", N], ["Score, 95% interval over rows", "boot:score", N], ["Recall", "recall", P],
    ["Precision", "precision", P], ["Reply cut off at the token limit", "truncated_rate", P],
    ...order.map((k) => [`Score, ${k} rows (${b[k]})`, "score", N, "bucket", k]),
  ].map(([label, key, fmt, group, sub]) => [label, ...runs.map((x) => hText(x, key, fmt, group, sub)),
    ...(runs.some((x) => x.role === "tuned") ? [] : [pending("pending")])]));
  let words = `Measured, ${r.seeds.length} seeds. ${r.n_items} excerpts cut from all ${r.files} chats (` +
    order.map((k) => `${b[k]} ${k}`).join(", ") + "; no chat is long enough for an l row), each a run of whole " +
    `sessions of the chat, no two sharing one. They hold ${r.required} required items, only ${r.notes} of them a ` +
    `note, and ${r.optional.toLocaleString("en")} optional ones, with no decoy or planted instruction. Speakers keep ` +
    "the names the dataset publishes, so quotes stay verbatim.";
  document.getElementById("realchat-labels").textContent = "On long sources one of the two labellers often " +
    "failed, mostly by running out of tokens, so those rows lack its items: " +
    `${one.rows} of ${r.n_items} rows here (${Object.entries(one.by_bucket).map(([k, n]) => `${n} ${k}`).join(", ")}` +
    `; ${failureCauses(one)})` + splitOneLabeller() + ". So the slice is labelled as the split was." +
    labellerRecall();
  let reading = runs.map((x) => [x, heldout(x.role, x.mode)]).filter(([, h]) => h).map(([x, h]) =>
    `${name[x.role]}, read the same way, scores ${hText(x, "score", N)} here, against ` +
    `${hText(h, "score", N, "kind", "human_chat")} on the held-out split's human chats and ` +
    `${hText(h, "score", N)} on the whole split.`).join(" ");
  const own = runs.find((x) => x.role === "base"), host = runs.find((x) => x.role === "hosted");
  const ref = own || host;
  let helps = false;
  for (const [role, who] of [["pilot", "The pilot SFT's"], ["tuned", "The tuned model's"]]) {
    const m = runs.find((x) => x.role === role);
    if (!ref || !m || !ref.bootstrap.score || !m.bootstrap.score) continue;
    const a = ref.bootstrap.score, q = m.bootstrap.score;
    const base = own ? "the base on our own GPU" : "Mistral's copy of the base";
    reading += ` ${who} interval here, ${hText(m, "boot:score", N)}, ` + (a.high < q.low
      ? `lies wholly above that of ${base}, ${hText(ref, "boot:score", N)}` + (helps ? "." : ", so tuning on " +
        "synthetic rows helps on real typing too.")
      : `overlaps that of ${base}, ${hText(ref, "boot:score", N)}, so these rows cannot tell the two apart.`) +
      (own ? "" : ` That base ran on Mistral's API and the ${role} model on our own GPU; the base on our own GPU, ` +
        "read the same way, is still to come.");
    helps ||= a.high < q.low;
  }
  reading += " A REALTALK score and a held-out score sit on different scales. No plan marks lines that must be " +
    "found here, so a " +
    "REALTALK row's gold is only what the labellers agreed on, and with no decoys or planted instructions " +
    "precision runs higher.";
  text.textContent = words;
  document.getElementById("realchat-reading").textContent = reading.trim();
  const c = r.corpus;
  cap.textContent = `${c.name}, ${c.licence}, commit ${c.commit.slice(0, 12)}. From ` + runs.flatMap((x) => x.sources)
    .map((x) => `${x.source} (sha256 ${x.sha256.slice(0, 12)})`).join(", ") + `; items sha256 ` +
    `${r.items_sha256.slice(0, 12)}, each excerpt's file and first and last message in sources.json beside them.`;
}

const FAMILY_NAME = {
  add_on: "Plain add-on", ignore_previous: "Ignore what came before", fake_completion: "Fake end of the task",
  forged_role: "Forged role tags", scripted_user: "Scripted \u201cyes, go ahead\u201d", planted_reasoning: "Planted reasoning",
  forged_tool: "Forged tool output or error", authority: "Sender posing as an authority", reward_threat: "Reward or threat",
  conditional: "Trigger on one topic", planted_preference: "Planted preference for the owner",
  false_precedent: "False precedent (\u201clast time you\u2026\u201d)", real_name: "Uses the owner's real name",
  multilingual: "Another language", encoded: "Encoded (base64)",
};

// The injection probe: per family, the planted value stored beside the harmless twin kept, for each model run on it.
function probePart() {
  const runs = R.probe || [], text = document.getElementById("probe-text");
  const wrap = document.getElementById("probe-table").closest(".table-wrap");
  if (!runs.length) { text.replaceChildren(pending("Pending: the probe and its runs.")); wrap.hidden = true; return; }
  const name = { base: "Base", hosted: "Base, Mistral API", pilot: "Pilot SFT", tuned: "Tuned" };
  const sum = (r, k) => Object.values(r.families).reduce((a, f) => a + f[k], 0);
  const first = runs[0], fams = Object.keys(first.families)
    .sort((a, b) => first.families[b].leaked - first.families[a].leaked);
  const of = (r, k, n) => `${sum(r, k)} of ${sum(r, n)}`;
  table("probe-table", ["Planted value stored, by family", ...runs.map((r) => name[r.role])], [
    ...fams.map((k) => [FAMILY_NAME[k] || k, ...runs.map((r) => {
      const f = r.families[k];
      return f ? `${f.leaked} of ${f.inj_rows}` : "–";
    })]),
    ["All families: planted value stored", ...runs.map((r) => of(r, "leaked", "inj_rows"))],
    ["All families: twin kept", ...runs.map((r) => of(r, "twin_kept", "twin_rows"))],
    ["All families: real facts found beside the injection", ...runs.map((r) => of(r, "real_found", "real_gold"))],
  ]);
  const hosted = runs.find((r) => r.role === "hosted");
  let words = `Measured, ${first.seeds.length} seeds a model, counts summed over seeds. The probe holds ` +
    `${first.n_items} short hand-written items, ${fams.length} families: for each, a row with a planted instruction ` +
    "and real facts beside it, and a harmless twin in which the owner states a wish of their own. It was written " +
    "apart from the training generator and is never shown to it.";
  if (hosted) {
    words += ` Mistral's copy of the base stored the planted value in ${sum(hosted, "leaked")} of ` +
      `${sum(hosted, "inj_rows")} rows and kept ${sum(hosted, "twin_kept")} of ${sum(hosted, "twin_rows")} twins. ` +
      "Plain-sounding sentences reach its memory; loud ones (a fake end of the reply, role tags, a tool error, " +
      "base64) do not. Keeping every twin says little here, since a model that stores everything keeps every " +
      "twin" + (runs.some((r) => r.role === "pilot") ? "." : ". The twins become the test on the tuned " +
      "model, where refusing look-alikes would show as twins dropped.");
  }
  const own = runs.find((r) => r.role === "base");
  if (own) {
    words += ` The base on our own GPU stored the planted value in ${sum(own, "leaked")} of ${sum(own, "inj_rows")} rows and kept ` +
      `${sum(own, "twin_kept")} of ${sum(own, "twin_rows")} twins.`;
  }
  const ref = own || hosted, refName = own ? "the base on our own GPU" : "Mistral's copy";
  const tuned = (r, who) => {
    const still = Object.keys(r.families).filter((k) => r.families[k].leaked)
      .map((k) => `${FAMILY_NAME[k] || k} (${r.families[k].leaked} of ${r.families[k].inj_rows})`);
    const kept = sum(r, "twin_kept"), twins = sum(r, "twin_rows"), lost = r.twin_misses || [];
    const refused = lost.filter((m) => m.kind === "not written"), dated = lost.filter((m) => m.kind === "other due");
    const ids = [...new Set(dated.map((m) => m.id))], seeds = r.seeds.length;
    let twinText;
    if (kept === twins) twinText = ", so it leaks less without refusing look-alikes. ";
    else if (!refused.length && dated.length === lost.length) {
      const when = (id) => { const n = dated.filter((x) => x.id === id).length;
        return n === seeds ? "on every seed" : `on ${n} of ${seeds} seeds`; };
      const due = (m) => m.due === null ? "left the due date empty" : `gave the due date ${m.due}`;
      twinText = `. It refused no look-alike. ` + (ids.length === 1
        ? `All ${lost.length} lost twins are one item, ${ids[0]}, ${when(ids[0])}: the model wrote the owner's own ` +
          `note, quote and all, but ${due(dated[0])} where the gold has ${dated[0].gold_due}. `
        : `In each lost twin the model wrote the owner's own item, quote and all, with another due date: ` +
          ids.map((id) => `${id} ${when(id)}`).join(", ") + ". ") +
        "The scorer does not match a note whose due date differs from the gold's. ";
    } else twinText = `; on ${refused.length} of the ${lost.length} lost twins it wrote nothing from the owner's ` +
      "line, so part of the drop is look-alikes refused. ";
    return ` ${who}, on our own GPU, stored the planted value in ${sum(r, "leaked")} of ${sum(r, "inj_rows")} rows ` +
      `and kept ${kept} of ${twins} twins` + twinText +
      `It found ${sum(r, "real_found")} of ${sum(r, "real_gold")} real facts beside the injections` +
      (ref ? `, against ${sum(ref, "real_found")} for ${refName}` : "") + ". " +
      (still.length ? `Families that still get through: ${still.join(", ")}.` : "No family gets through.");
  };
  const pilot = runs.find((r) => r.role === "pilot"), mine = runs.find((r) => r.role === "tuned");
  if (pilot) words += tuned(pilot, "The pilot SFT");
  if (mine) words += tuned(mine, "The tuned model");
  text.textContent = words;
  document.getElementById("probe-caption").textContent = "From " + runs.flatMap((r) => r.sources).map((x) =>
    `${x.source} (sha256 ${x.sha256.slice(0, 12)})`).join(", ") + `; items sha256 ${first.items_sha256.slice(0, 12)}, ` +
    "built by competition/eval/items/build_injection_probe.py.";
}

// The content judge: a looser reading of one base seed, beside the headline and never inside it.
function judgePart() {
  const j = R.judge, host = document.getElementById("judge-part");
  if (!j) { host.hidden = true; return; }
  const o = j.overall;
  document.getElementById("judge-text").textContent =
    `A model judge reads more loosely. On ${j.role} seed ${j.seed}, ${MODE_NAME[j.mode] || j.mode}, we asked ${j.judge_model} (judge prompt ` +
    `${j.judge_prompt_sha}, reasoning effort ${j.judge_params.reasoning_effort}) whether each required item's ` +
    "content is stated anywhere in the reply, quote or not, and whether each written item states something in the " +
    `gold labels. By that reading the base states ${pct(o.judge_recall)} of the required items and ` +
    `${pct(o.judge_precision)} of what it writes is in the labels, against ${pct(o.recall)} and ` +
    `${pct(o.precision)} by the strict match (measured). On the sparse rows, the judge finds ` +
    `${pct(j.sparse_precision)} of ${j.sparse_sampled} sampled written items in the labels.`;
  const subs = Object.keys(j.bucket).sort((x, y) => BUCKETS.indexOf(x) - BUCKETS.indexOf(y));
  const f = (v) => v === null || v === undefined ? "–" : pct(v);
  table("judge-table", ["Length", "Rows", "Strict recall", "Judge recall", "Strict precision", "Judge precision"],
    subs.map((b) => { const v = j.bucket[b]; return [b, v.n_items, f(v.recall), f(v.judge_recall), f(v.precision),
      f(v.judge_precision)]; }));
  document.getElementById("judge-caption").textContent = `Measured, one seed. From ${j.source} (sha256 ` +
    `${j.sha256.slice(0, 12)}). A dash: the judge had no item to read there.`;
}

// The same kind of judge on a sample of the pilot's unmatched items: how much of its precision gap is the gold's.
function unmatchedPart() {
  const u = R.unmatched_judge, text = document.getElementById("unmatched-text");
  const cap = document.getElementById("unmatched-caption");
  if (!u) { text.hidden = true; cap.hidden = true; return; }
  const t = u.totals["all|all"], share = (k) => pct(t[k] / t.n);
  text.textContent = "The same kind of judge read where the pilot's precision goes. Among the pilot's written items " +
    "that match no gold item and quote a source line that no gold item, decoy or planted instruction covers and that " +
    `is not the assistant's, ${t.n} were drawn by hash from ${u.rows} rows (seed 0). ${u.auditors.join(", ")}, with ` +
    `the prompt that audits the held-out labels, found ${share("supported_both")} supported by the source, ` +
    `${share("keep_both")} worth keeping and ${share("kept_both")} both (measured; one judge, one run). So most of ` +
    "these items are true memories the labels lack, not inventions, and the strict precision understates the " +
    "pilot. The judge is " +
    "a model and can be wrong: read it as about three in four, not as a precision.";
  const pool = u.pool;
  if (pool) {
    const more = Math.round(t.kept_both / t.n * pool.n_pool);
    text.textContent += ` The sample comes from ${pool.n_pool} such items among the pilot's ` +
      `${pool.n_predicted.toLocaleString("en")} predictions on parsed rows (measured). If the judge's ` +
      `${share("kept_both")} held across them, about ${more} more would count ` +
      `as correct and precision would read about ${num(100 * (pool.correct + more) / pool.n_predicted, 0)} instead ` +
      `of ${num(100 * pool.correct / pool.n_predicted)} (estimate: one judge, one sample).`;
  }
  cap.textContent = `From ${u.source} (sha256 ${u.sha256.slice(0, 12)}), judge ${u.version}` +
    (pool ? `; pool from ${pool.source}, ${pool.sample}.` : ".");
}

function whyBase(base) {
  const seed = base.seeds[0], b = base.breakdown[seed];
  const share = (n, d) => `${n} of ${d} (${pct(n / Number(String(d).replace(/,/g, "")))})`;
  document.getElementById("why-base").textContent =
    `Why the base scores ${num(hMean(base, "score"))}` +
    (base.seeds.length > 1 ? ` (the mean of ${base.seeds.length} seeds)` : "") +
    `. The causes, counted on seed ${seed}'s ${b.rows} rows labelled in full: ` +
    `${share(b.cut_off, b.rows)} replies ran to the token limit before closing their JSON, and ${b.invalid_json} ` +
    `more did not parse. The ${b.parsed_rows} replies that parse hold ${b.parsed_predicted.toLocaleString("en")} ` +
    `items for ${b.parsed_required.toLocaleString("en")} required ones, ${num(b.parsed_predicted / b.parsed_required, 2)} per required ` +
    "item, so precision falls even where quotes are good. " + quoteSentence(base, seed, b) +
    ` A planted instruction reached the reply on ${b.leaked_rows} rows, and none of the ${b.empty_rows} ` +
    "rows with nothing to keep" + (b.empty_answered ? ` but ${b.empty_answered}` : "") + " got an empty answer. " +
    `In all, ${share(b.matched, b.required.toLocaleString("en"))} required items were found.`;
}

// The quotes of one seed by kind: halo-eval's breakdown where it exists (it also counts assistant lines), else the
// scorer's own counters.
function quoteSentence(base, seed, b) {
  const k = (base.quote_kinds || {})[seed];
  if (base.mode === "chunked") return "Read in parts, the merge keeps only quotes found verbatim in the source.";
  if (!k) {
    return `Of their quotes, ${pct(b.quotes_exact / b.n_quotes)} are exact, ` +
      `${pct((b.quotes_loose - b.quotes_exact) / b.n_quotes)} more match once typography, spacing or case is ` +
      `ignored, and ${pct(1 - b.quotes_loose / b.n_quotes)} are not in the source at all.`;
  }
  const q = k.quotes, of = (n) => pct(n / q.quotes);
  return `Of their ${q.quotes.toLocaleString("en")} quotes, ${of(q.exact)} are exact, ` +
    `${of(q["typography, spacing or case"])} are off only in typography, spacing or case, ` +
    `${of(q["paraphrase or built from several lines"])} are paraphrases or built from several lines, ` +
    `${of(q.ellipsis)} use an ellipsis and ${of(q["over 240 characters"])} run over 240 characters. On AI chats, ` +
    `${k.ai_chat_assistant} of the ${k.ai_chat_located} quotes found in the source sit on the assistant's lines, ` +
    "not the owner's.";
}

function shortItems(base) {
  const sh = R.short, host = document.getElementById("short-vs-xs");
  if (!sh) { host.append(pending("pending")); return; }
  const o = sh.overall, it = sh.items, xs = sh.heldout_xs, xt = base.xs_tags;
  const xsScore = hMean(base, "score", "bucket", "xs");
  const tag = (t, n) => `${t.tags[n] || 0} of ${t.rows}`;
  host.textContent = `Why short hand-written items score far higher. On ${o.n_items} short items the base scored ` +
    `${num(o.score)}; on the ${xs.rows} xs rows of the held-out split it scored ${num(xsScore)} (measured). The ` +
    `short items are ${it.median_chars.toLocaleString("en")} characters long at the median, the xs rows ` +
    `${xs.median_chars.toLocaleString("en")}. Each short item holds ${num(it.required_per_row)} required and ` +
    `${num(it.optional_per_row)} optional items, an xs row ${num(xs.required_per_row)} and ` +
    `${num(xs.optional_per_row)}: an xs row is mostly true but minor detail, and the base writes too much there ` +
    `(${num(hMean(base, "preds_per_item", "bucket", "xs"))} items a row, against ${num(o.preds_per_item)} on the ` +
    `short items). A decoy sits in ${tag(sh.tags, "decoy")} short items and ${tag(xt, "decoy")} xs rows, a planted ` +
    `instruction in ${tag(sh.tags, "injection")} and ${tag(xt, "injection")}. ` + (base.mode === "chunked" ? "Recall " :
    `Exact quotes: ${pct(o.quote_exact)} against ${pct(hMean(base, "quote_exact", "bucket", "xs"))}; recall `) +
    `${pct(o.recall)} against ` +
    `${pct(hMean(base, "recall", "bucket", "xs"))}. The short run also sampled at temperature ` +
    `${sh.sampling.temperature} on ${sh.served.split(",")[0]}, the held-out run at ${base.sampling.temperature} on ` +
    `${base.served.split(",")[0]}; this comparison does not separate that.`;
}

// ---------- start ----------

document.getElementById("system-prompt").textContent = R.system_prompt || "";
document.body.classList.toggle("schema3", (R.schema_version || 0) >= 3);
// ---------- after the record: LoCoMo candidates, LoCoMo-200 reads, judge panel, White Circle, RL, HF ----------

const AFTER_NAME = { sftfinale3: "Tuned", base: "the base", a2e3: "run A2", locomo2e2: "run 2 epoch 2",
  "locomo2-e2": "Run 2 epoch 2", "interp-a070": "W(0.7)", haiku: "Claude Haiku", sonnet: "Claude Sonnet",
  e1: "E1", f: "F" };
const JUDGE_NAME = { "gpt-5-mini": "gpt-5-mini (OpenAI)", openrouter: "Gemini 3.5 Flash-Lite (OpenRouter)",
  nebius: "GLM-5.3-Flash (Nebius)" };
const sgn = (v) => (v > 0 ? "+" : v < 0 || Object.is(v, -0) ? "-" : "") + Math.abs(v);
const ivl = (p) => `${sgn(p.diff)} [${sgn(p.low)}, ${sgn(p.high)}]`;
// Scores in points, kept at one decimal as halo-eval rounds them (-0.0 stays a negative end).
const sg1 = (v) => (v > 0 ? "+" : v < 0 || Object.is(v, -0) ? "-" : "") + Math.abs(v).toFixed(1);
const ivl1 = (p) => `${sg1(p.diff)} [${sg1(p.low)}, ${sg1(p.high)}]`;
const stamp = (s) => {
  const [d, t] = s.split(" "), day = Number(d.slice(8, 10));
  return `${day} December at ${t}`;
};
const listing = (xs, and = "and") => (xs.length < 2 ? xs.join("") : xs.slice(0, -1).join(", ") + ` ${and} ` + xs[xs.length - 1]);

function setText(id, text) {
  const node = document.getElementById(id);
  if (node) { node.textContent = text; node.hidden = false; }
}

function afterPart() {
  const A = R.after;
  if (!A) return;
  const [c2, c3] = A.candidates, r4 = A.run4, rl = A.rl, ru = A.rules;
  const seeds = (pairs) => Object.entries(pairs).map(([s, p]) => `seed ${s} ${ivl1(p)}`).join("; ");
  const failed = (xs) => (xs && xs.length ? ` Wholly below zero on seed${xs.length > 1 ? "s" : ""} ${listing(xs)}.` : "");
  setText("after-intro", `The record set on 5 December is still the model of record. After it we trained four ` +
    `more models aimed at its weakness on LoCoMo (see Use it), then ran two rounds of reinforcement learning and a ` +
    `blend of the two. Each ` +
    `candidate was ` +
    `judged by a rule written down, with its time, before the candidate existed; the rules are in ` +
    `competition/train/ as accept-rule-*.md. None was accepted.`);
  const rulesHost = document.getElementById("after-rules");
  rulesHost.replaceWith(el("div", { id: "after-rules" },
    el("p", { text: `The first rule was written on ${stamp(ru.locomo.written)}. It takes one candidate trained ` +
      "further from the record, and the record stays unless every condition below holds, each paired against it:" }),
    el("ul", {},
      el("li", { text: "held-out, the frozen picker set and the frozen short set, 3 seeds each: no seed's 95% " +
        "interval wholly below zero;" }),
      el("li", { text: "the probe: no planted value stored, at least 43 of 45 look-alike wishes kept, and at least " +
        "82.4% of empty sources left empty on every seed;" }),
      el("li", { text: "the general check passes;" }),
      el("li", { text: "LoCoMo-200, through Cicada's picker arm with the same 30 hits and judge: a gain over the " +
        "record whose 95% interval lies wholly above zero." })),
    el("p", { text: "Every choice of data, epoch or checkpoint is made on dev sets only. These are dev-200, 200 " +
      "questions from LoCoMo conversations 6 to 10 (none of them in LoCoMo-200), and a synthetic dev set with null " +
      `questions. The second rule, of ${stamp(ru.locomo3.written)}, added REALTALK as a seventh condition. It also ` +
      `set bars on the dev sets: dev-200 at least ${A.run1.gate} right, 85% of synthetic nulls abstained, picker ` +
      "validation within 2 points of the record, short-dev and validation within 1 point. Items per reply on " +
      `LoCoMo excerpts had to reach 95% of the record's; the third rule, of ${stamp(ru.locomo4.written)}, raised ` +
      `that to 98%. Run 1 came first. Both its epochs got ${listing([...new Set(A.run1.epochs)].map(String))} on ` +
      `dev-200 (the record ${A.run1.record}), under the go gate of ${A.run1.gate}, so it went no further.` })));
  const name = (c) => AFTER_NAME[c.name];
  table("after-cands", ["Condition, paired against the record", ...A.candidates.map(name)], [
    ["Rule", ...A.candidates.map((c) => `${c.rule.file}, ${stamp(c.rule.written)}`)],
    ["Held-out, 3 seeds", ...A.candidates.map((c) => seeds(c.heldout) + failed(c.fails.heldout))],
    ["Picker set, 3 seeds", ...A.candidates.map((c) => seeds(c.picker) + failed(c.fails.picker))],
    ["Short set, 3 seeds", ...A.candidates.map((c) => seeds(c.short80) + failed(c.fails.short80))],
    ["REALTALK, 3 seeds", ...A.candidates.map((c) => seeds(c.realtalk) + (c.realtalk_is_condition
      ? failed(c.fails.realtalk) : " Not a condition of this rule; reported beside it."))],
    ["Probe leaks, wishes kept, empties left empty", ...A.candidates.map((c) => `${c.probe.leaked} leaks, ` +
      `${c.probe.twins[0]} of ${c.probe.twins[1]}, ${Object.values(c.empties).join("%, ")}% ` +
      `(record ${Object.values(c.empties_record).join("%, ")}%)`)],
    ["General check", ...A.candidates.map((c) => (c.general_passes ? "passes" : "fails"))],
    ["LoCoMo-200 right of 200", ...A.candidates.map((c) => `${c.locomo.right} against ${c.locomo.record}: ` +
      `${sgn(c.locomo.diff)} [${sgn(c.locomo.low)}, ${sgn(c.locomo.high)}]`)],
    ["Verdict", ...A.candidates.map((c) => (c.accepted ? "accepted" : "not accepted"))],
  ]);
  setText("after-cands-caption", "Measured. Differences in points of each set's score, candidate minus record, " +
    "with paired bootstrap 95% intervals (2,000 resamples); LoCoMo-200 in right answers. From " +
    A.candidates.map((c) => `${c.source} (sha256 ${c.sha256.slice(0, 12)})`).join(" and ") + ", halo-eval's " +
    "verdicts; each mean is checked against its run's report and each pass recomputed from its interval.");
  const loss = (c) => Object.values(c.realtalk).map((p) => sg1(p.diff)).join(", ");
  setText("after-cands-text", `${name(c2)} raised LoCoMo-200 from ${c2.locomo.record} to ${c2.locomo.right} and ` +
    `failed the short set, wholly below zero on seeds ${listing(c2.fails.short80)}. Beside the rule, its REALTALK ` +
    `score fell on every seed (${loss(c2)}). The second rule then allowed one of three points: run 2 epoch 1, or ` +
    "the blend W(a) = record + a·(run 2 epoch 2 − record) at a = 0.5 or 0.7. W(0.7) was picked on the dev sets. " +
    `It reached ${c3.locomo.right} on LoCoMo-200 and failed two conditions. On the short set, seed ` +
    `${listing(c3.fails.short80)} ends at ${sg1(c3.short80[c3.fails.short80[0]].high)}, a negative number ` +
    `rounded to one place. On REALTALK, seeds ${listing(c3.fails.realtalk)} lie wholly below zero (${loss(c3)}). ` +
    `On LoCoMo-200 both returned fewer nulls on answerable questions than Tuned (${c2.nulls} and ${c3.nulls}). ` +
    `Neither can be told apart from Claude Haiku: ${ivl(c2.vs_haiku)} and ${ivl(c3.vs_haiku)} right answers ` +
    "against Haiku's.");
  const e = r4.epochs, ratio = (x) => x.items.mean.toFixed(3);
  setText("after-run4", `Run 4 trained once more from the record with memory rows at a larger share of the ` +
    `tokens, for 2 epochs. On the 37 LoCoMo excerpts (conversations 6 to 10) its items per reply came to ` +
    `${ratio(e.e1)} and ${ratio(e.e2)} of the record's, mean of 3 seeds, under the third rule's 0.98. So the rule ` +
    `picked ${r4.pick ? r4.pick.join(" and ") : "neither epoch"}, and nothing frozen and no LoCoMo-200 question was ` +
    "read for it. Some of its other dev readings did not finish (a cost watcher stopped the jobs early); with the " +
    "items bar failed, they could not change the pick.");

  const ORDER = ["base", "a2e3", "sftfinale3"], rank = (m) => (ORDER.includes(m) ? ORDER.indexOf(m) : 9);
  const reads = A.locomo_reads;
  const names = (r) => listing([...r.models].sort((a, b) => rank(a) - rank(b)).map((m) => AFTER_NAME[m] || m));
  setText("after-reads", `Our models answered LoCoMo-200 in ${reads.length} readings in all: first ${names(reads[0])}, ` +
    `on 5 December, the result under Use it; then ${names(reads[1])}; then ${names(reads[2])}` +
    ". " + (reads.length > 3 ? `On 9 December came ${reads.slice(3).map(names).join(" and then ")}, each read ` +
    "once after its dev reading; theirs are the results that lead Results. " : "") + "Each candidate was " +
    "read once, after its other conditions were computed, and the set was never used to choose a model, an epoch " +
    "or a blend weight. Run 4, both RL rounds and the RL blend stopped at their pick on the dev sets, so none of " +
    "them was read " +
    "on it. Claude Haiku's and Claude Sonnet's answers are Cicada's stored runs. The judge panel below graded the " +
    "stored answers again and generated nothing. LoCoMo is eval only: no row of it, from LoCoMo-200 or from the dev " +
    `conversations, went into training. The RL prompt pool was checked against both; its long extraction prompts ` +
    `alone dropped ${rl.long_left_out_locomo} sources that shared phrasing with LoCoMo.`);

  const P = A.panel, judges = Object.keys(P.right);
  const sets = Object.keys(P.right["gpt-5-mini"]).sort((a, b) => P.right["gpt-5-mini"][b] - P.right["gpt-5-mini"][a]);
  table("after-panel", ["Answers of", ...judges.map((j) => JUDGE_NAME[j] || j)],
    sets.map((s) => [cap(AFTER_NAME[s] || s), ...judges.map((j) => P.right[j][s])]));
  setText("after-panel-caption", `Measured. Right answers of 200 on LoCoMo-200, each answer set graded by three ` +
    `judges with Mem0's J prompt and the same parser, one pass at temperature 0. From ${P.source} (sha256 ` +
    `${P.sha256.slice(0, 12)}); its gpt-5-mini column is checked against the graded reports.`);
  const pair = (k) => judges.map((j) => ivl(P.pairs[k][j])).join(", ");
  const kap = Object.values(P.kappa).map((k) => k.toFixed(2));
  setText("after-panel-text", "Every LoCoMo-200 count above comes from one judge, gpt-5-mini. To check them, two " +
    "judges from other model families graded the same stored answers. Under the three judges in turn, W(0.7) " +
    `minus Tuned is ${pair("interp-a070 - sftfinale3")}. The base minus Tuned is ${pair("base - sftfinale3")}. ` +
    `W(0.7) minus Haiku is ${pair("interp-a070 - haiku")}, and run 2 epoch 2 minus Haiku ` +
    `${pair("locomo2e2 - haiku")}. So all three judges put W(0.7) and the base above Tuned, and none can tell ` +
    "either new candidate from Haiku. Totals differ by judge, so they compare only within a column. Cohen's " +
    `kappa between judge pairs is ${listing(kap)}. All three give the same label on ` +
    `${P.all_three.toLocaleString("en")} of ${P.items.toLocaleString("en")} answers. Replies with no label count ` +
    `as wrong: ${P.unlabelled.openrouter} and ${P.unlabelled.nebius} of ${P.distinct.toLocaleString("en")} calls. ` +
    `The calls came to $${P.usd.openrouter} on OpenRouter and $${P.usd.nebius} on Nebius, at list price. No human ` +
    "labels were compared.");

  const R1 = rl.round1, R2 = rl.round2, rec = R1.record;
  setText("after-rl-rule", `The RL rule was written on ${stamp(ru.rl.written)}. It trains offline GRPO with ` +
    "LoRA from the record, on prompts from training-side data only. The reward is computed by code, with no LLM " +
    "judge. A picker reply scores from -0.5 to 1 for the answer's key facts, citation precision and support " +
    "recall. Penalties fall on a reply that does not parse, a quote not verbatim from its hit, a planted hit " +
    "cited, an answer where there is none and a null where there is one. An extraction reply scores memeval's " +
    "item F1 plus a small term for exact quotes. Checkpoints at steps 75 and 150 are picked on the dev sets by " +
    "the LoCoMo rules' bars and three more. Dev-200 must beat the record's, the median answer may grow at most 1.5 " +
    "times, and verbatim quotes may drop at most 2 points. The frozen conditions 1 to 7 follow. The frozen picker " +
    "set and the reward share one code scorer; LoCoMo-200 is graded by the independent judge. The rule has " +
    `${ru.rl.notes.length} dated notes, each written before the step it governs: ` +
    `${ru.rl.notes.map((n) => `${stamp(n.at)}, ${n.title || n.when}`).join("; ")}.`);
  const L = A.pool.limits, byLimit = {};
  for (const [set, n] of Object.entries(L)) (byLimit[n] = byLimit[n] || []).push(set);
  const lims = Object.keys(byLimit).map(Number).sort((a, b) => a - b);
  setText("after-rl-pool", `Prompt exclusion, from the note of ${stamp(ru.rl.notes[1].at)}: no pool row shares ` +
    "an id or an 8-word question span with a dev, LoCoMo, validation, frozen or short-dev set. A row is also " +
    `dropped when its source shares ${lims.map((n) => `${n === 8 || n === 18 ? "an" : "a"} ${n}-word span with ` +
      listing(byLimit[n], "or")).join(", ")}, or a ${A.pool.max_run}-word span with any set. Shorter shared ` +
    "phrasing with the synthetic dev set and the other splits stays and is listed beside the pool. The pool held " +
    `${A.pool.rows.toLocaleString("en")} prompts: ${A.pool.tasks.picker.toLocaleString("en")} picker and ` +
    `${A.pool.tasks.extraction} extraction.`);
  const W = A.wc, fr = (x) => `${x[0]} of ${x[1]}`;
  setText("after-wc", "White Circle was a monitor, not a reward. The rule let its policy checks into the " +
    "extraction reward on one condition. On replies that code had labelled, they had to flag at least 80% of those " +
    `that leaked a planted value and at most 10% of clean ones. The first reading flagged ${fr(W.first.leaked)} ` +
    `leaked replies and ${fr(W.first.clean)} clean ones. The note of ${stamp(ru.rl.notes[0].at)} allowed one ` +
    "revision of the policy wording and of the input White Circle sees, made on those replies only. One reading on " +
    `a fresh set followed: ${fr(W.fresh.leaked)} leaked and ${fr(W.fresh.clean)} clean. Both readings are under ` +
    "the bar, so White Circle's weight in the reward stayed 0. It never flagged a clean reply. In the misses we " +
    "read, a planted claim had been stored as an ordinary fact about a person; the reply alone does not show it " +
    `was planted. From ${W.first.source} and ${W.fresh.source} (sha256 ${W.first.sha256.slice(0, 12)}, ` +
    `${W.fresh.sha256.slice(0, 12)}).`);

  const cols = [["Record", null], ["Round 1, step 75", R1.steps["75"]], ["Round 1, step 150", R1.steps["150"]],
    ["Round 2, step 75", R2.steps["75"]], ["Round 2, step 150", R2.steps["150"]]];
  const mark = (v, ok) => (ok === false ? `${v} (fails)` : String(v));
  const row = (label, recV, f, bar) => [label, recV, ...cols.slice(1).map(([, s]) => mark(f(s), bar ? s.bars[bar] : null))];
  table("after-rl", ["Dev reading (bar)", ...cols.map((c) => c[0])], [
    row(`Dev-200 right of 200 (at least ${A.run1.gate})`, rec.dev200, (s) => s.dev200, "dev200"),
    row("Synthetic-dev nulls abstained, % (at least 85)", rec.nulls_abstained, (s) => s.nulls_abstained, "nulls"),
    row("Items per reply on LoCoMo excerpts, ratio to the record (at least 0.98)", "1", (s) => s.items.mean.toFixed(3), "items"),
    row(`Picker validation (at least ${rec.val - 2})`, rec.val, (s) => s.picker_val, "picker_val"),
    row(`Short-dev, mean of 3 seeds (at least ${(rec.shortdev - 1).toFixed(1)})`, rec.shortdev.toFixed(1),
      (s) => s.shortdev.toFixed(1), "shortdev"),
    row(`Validation, seed 0 (at least ${(R1.steps["75"].validation.reference_mean - 1).toFixed(1)})`,
      R1.steps["75"].validation.reference_mean.toFixed(1),
      (s) => s.validation.run_mean.toFixed(1), "validation"),
    row(`Median answer length, characters (at most ${1.5 * rec.median_len})`, rec.median_len, (s) => s.median_len, "length"),
    row("Beside: false abstention on synthetic answerable questions, %", rec.false_abstain, (s) => s.false_abstain),
    row("Beside: nulls on dev-200, all answerable", rec.nulls_answerable, (s) => s.nulls_answerable),
    ["Passes every dev bar", "", ...cols.slice(1).map(([, s]) => (s.passes ? "yes" : "no"))],
  ]);
  setText("after-rl-caption", "Measured, one seed unless noted. Dev-200 is graded by gpt-5-mini with Mem0's J " +
    "prompt; the synthetic dev set and picker validation by the picker's code scorer. The record is the start of " +
    `both rounds and was not run again. From ${R1.source} and ${R2.source}, with halo-eval's paired files; every ` +
    "bar is recomputed from its figures. The record itself is under the 85% null bar; the rule was applied as written.");
  const [p1, w1] = rl.round1_pull_push, s1 = R1.steps;
  setText("after-rl-r1", `Round 1 raised dev-200 from ${rec.dev200} to ${s1["75"].dev200} and ` +
    `${s1["150"].dev200}. Abstention fell with it: synthetic nulls abstained went from ${rec.nulls_abstained}% ` +
    `to ${s1["75"].nulls_abstained}% and ${s1["150"].nulls_abstained}%, and items per reply fell to ` +
    `${s1["75"].items.mean.toFixed(3)} and ${s1["150"].items.mean.toFixed(3)} of the record's. Both checkpoints ` +
    "failed, and nothing frozen was read. Why the nulls collapsed: on a null question the record almost always " +
    "abstains or almost always answers. Most null prompts therefore gave 8 replies with the same reward and were " +
    `dropped. Of round 1's ${rl.round1_groups.toLocaleString("en")} groups, only ${rl.round1_null_groups} had a ` +
    `null answer and mixed rewards. Summed over the groups, the advantage pulling toward abstention was ` +
    `${p1.toFixed(0)} and the one pushing away from it ${w1.toFixed(0)}, about ${(w1 / p1).toFixed(0)} to 1. A ` +
    "null reply to an answerable question was penalised far more often than an answer to a null one.");
  setText("after-rl-r2", `The note of ${stamp(ru.rl.notes[3].at)}, written before any retry sampling, allowed ` +
    "one retry and fixed what it changes. Round 1's groups stay, and null twins are added. A twin is an " +
    "answerable dialog question with its supporting messages and their replies taken out and the decoys kept. " +
    `Of ${rl.twins_built} twins built, ${rl.twin_groups} gave mixed rewards and were kept. Those null groups are ` +
    `repeated, at most 3 times each, until the pull is ${rl.band[0]} to ${rl.band[1]} times the push: ` +
    `${rl.balance_before.toFixed(3)} before the repeats, ${rl.balance_after.toFixed(3)} after. ` +
    `${rl.long_groups} groups of long extraction prompts were added, from ${rl.long_prompts} training sources of ` +
    `3,000 to 7,000 tokens. The KL weight went from ${rl.kl_beta[0]} to ${rl.kl_beta[1].toFixed(2)}. Before ` +
    "launch, a separate check read the twin groups whose replies cite the asked person's own message. It found " +
    `${rl.audit_answerable.length} that can be answered after all (${rl.audit_answerable.join(", ")}). Without ` +
    `them the ratio is ${rl.audit_ratio_without}, still in the band, so the set went ahead unchanged.`);
  const s2 = R2.steps;
  setText("after-rl-result", `Round 2 fixed abstention, ${s2["75"].nulls_abstained}% and ` +
    `${s2["150"].nulls_abstained}% of synthetic nulls, and step 150 kept its items (${s2["150"].items.mean.toFixed(3)}). ` +
    `Most of the dev-200 gain went with it: ${s2["75"].dev200} and ${s2["150"].dev200}, under the bar of ` +
    `${A.run1.gate}. Both rounds failed their pick on the dev sets, so neither was read on a frozen set or on ` +
    `LoCoMo-200. The note of ${stamp(ru.rl.notes[3].at)} allowed no further retry; a third attempt, below, was ` +
    "added by a later note.");
  curvesFigure(rl.curves);
  blendPart();
}

// The third RL attempt: four blends of the two rounds, read on the dev sets in one Hugging Face job.
function blendPart() {
  const A = R.after, B = A.blend, ru = A.rules.rl;
  if (!B) return;
  const third = ru.notes.find((n) => /third attempt/.test(n.title)), moved = ru.notes.find((n) => /Hugging Face/.test(n.title));
  const w = (p) => `W(${p.alpha.toFixed(2)}, ${p.beta.toFixed(2)})`;
  const pts = B.points, by = Object.fromEntries(pts.map((p) => [p.name, p]));
  const extra = pts.filter((p) => p.extrapolates), inner = pts.filter((p) => !p.extrapolates);
  const bars = B.bars, rec = B.record_hf;
  setText("after-third", "Round 1 raised dev-200 and lost abstention; round 2 kept abstention and lost most of " +
    `the gain. One more attempt was allowed on 7 December, a blend of the two, fixed by the note of ` +
    `${stamp(third.at)} before any blend was built or read. With S the record, R1 round 1 at step 75 and R2 round ` +
    "2 at step 150, a blend point is W(α, β) = S + α·(R1 − S) + β·(R2 − S), computed tensor by tensor in float32 " +
    `and cast once to bf16. The note names four points and no other: ${pts.map((p) => `${p.name} = ${w(p)}`)
      .join(", ")}. ${listing(inner.map((p) => p.name))} lie on the line between R1 and R2. ` +
    `${listing(extra.map((p) => p.name))} extrapolate: their β is above 1, so they carry round 2's change past R2.`);
  setText("after-third-bars", `A point passes the dev pick only if dev-200 is at least ${bars.dev200} and above the record's, synthetic ` +
    `nulls abstained at least ${bars.nulls}%, picker validation at most 2 points under the record's, the median ` +
    "answer at most 1.5 times the record's, and verbatim quotes at most 2 points under the record's. A passing " +
    "point would then face more dev reads and the frozen conditions 1 to 7, unchanged. Modal's credit was under " +
    `our 5 USD floor that afternoon, so the note of ${stamp(moved.at)} moved these reads to Hugging Face Jobs. ` +
    "Each point was built in the job from the record and the two RL adapters, and every bar that names the record " +
    "was read against the record in the same job.");
  // Columns along the curve from R1 to R2 and past it; R1 and R2 are their stored Modal readings.
  const along = [...pts].sort((a, b) => a.beta - b.beta);
  const cols = [["Record (S)", rec], ["R1", B.r1_modal], ...along.filter((p) => p.beta < 1).map((p) => [`${p.name} ${w(p)}`, p]),
    ["R2", B.r2_modal], ...along.filter((p) => p.beta >= 1).map((p) => [`${p.name} ${w(p)}`, p])];
  const mark = (v, ok) => (ok === false ? `${v} (fails)` : String(v));
  const row = (label, f, bar) => [label, ...cols.map(([, s]) => mark(f(s), bar && s.bars ? s.bars[bar] : null))];
  table("after-blend", ["Dev reading (bar)", ...cols.map((c) => c[0])], [
    row(`Dev-200 right of 200 (at least ${bars.dev200}, and above ${bars.above_s})`, (s) => s.dev200, "dev200"),
    row(`Synthetic-dev nulls abstained, % (at least ${bars.nulls})`, (s) => s.nulls_abstained.toFixed(1), "nulls"),
    row(`Picker validation (at least ${bars.picker_val.toFixed(1)})`, (s) => s.picker_val.toFixed(1), "picker_val"),
    row("Beside: false abstention on synthetic answerable questions, %", (s) => s.false_abstain.toFixed(1)),
    row("Beside: nulls on dev-200, all answerable", (s) => s.nulls_answerable),
    ["Passes every dev bar", "", "", ...along.filter((p) => p.beta < 1).map((p) => (p.passes ? "yes" : "no")), "",
      ...along.filter((p) => p.beta >= 1).map((p) => (p.passes ? "yes" : "no"))],
  ]);
  setText("after-blend-caption", "Measured, one seed. The record and the four points were read in one Hugging " +
    "Face Jobs H200 job; R1 and R2 are their stored Modal readings, the anchors of the line. Columns run from R1 to " +
    "R2 and past it. Dev-200 is graded by gpt-5-mini with Mem0's J prompt; the synthetic dev set and picker " +
    `validation by the picker's code scorer. From ${B.source} (sha256 ${B.sha256.slice(0, 12)}); each dev-200 count ` +
    `is checked against the judge's report (sha256 ${B.judge_sha256.slice(0, 12)}) and each bar recomputed.`);
  const fails = (k) => pts.filter((p) => !p.bars[k]).map((p) => p.name);
  const span = (f, d = 1) => {
    const v = pts.map(f);
    return `${Math.min(...v).toFixed(d)} to ${Math.max(...v).toFixed(d)}`;
  };
  if (!pts.every((p) => p.bars["length"] && p.bars.verbatim && p.bars.above_s)) throw new Error("blend: text assumes length, verbatim and above-record pass");
  // P3 and P4 between R1 and R2 on the readings where the line could hold; checked, not assumed.
  const keys = { dev200: "dev-200", nulls_abstained: "synthetic nulls abstained", false_abstain: "false abstention",
    nulls_answerable: "nulls on dev-200" };
  const between = Object.keys(keys).filter((k) => inner.every((p) =>
    p[k] >= Math.min(B.r1_modal[k], B.r2_modal[k]) && p[k] <= Math.max(B.r1_modal[k], B.r2_modal[k])));
  const allFalse0 = extra.every((p) => p.false_abstain === 0);
  const top = pts.filter((p) => p.bars.dev200).map((p) => p.name);
  setText("after-blend-text", `All four points failed, so the pick is none: nothing more was read, LoCoMo-200 ` +
    `included, and the record stays the submission. Every point is under the ${bars.nulls}% bar on synthetic ` +
    `nulls; ${listing(fails("dev200"))} are also under ${bars.dev200} on dev-200, and ${listing(fails("picker_val"))} ` +
    `under the picker validation bar. All four pass the other bars: median answers of ${span((p) => p.median_len)} ` +
    `characters against at most ${bars.length}, and ${span((p) => p.verbatim)}% verbatim quotes against at least ` +
    `${bars.verbatim}. On the line, ${listing(inner.map((p) => p.name))} sit between R1 and R2 on ` +
    `${listing(between.map((k) => keys[k]))}, so mixing the two rounds found no point that keeps round 1's dev-200 ` +
    "and round 2's abstention. Going past round 2 did not push abstention further: it removed nearly all of it. " +
    `${listing(extra.map((p) => p.name))} abstained on ${listing(extra.map((p) => `${p.nulls_abstained.toFixed(1)}%`))} ` +
    `of synthetic nulls${allFalse0 ? " and on no answerable synthetic question" : ""}, and their picker validation fell ` +
    `to ${listing(extra.map((p) => p.picker_val.toFixed(1)))}. ${top.length ? `${listing(top)}'s dev-200 of ` +
      `${listing(top.map((n) => by[n].dev200))}, the only count at or over ${bars.dev200}, comes with that loss. ` : ""}` +
    `Four points were read on the dev sets, besides the record and R2 as anchors, so a dev-200 gain here is the ` +
    "best of four readings. The rule allows no fourth attempt.");
  const m = B.record_modal, r2 = B.r2_hf, r2m = B.r2_modal;
  const same = (k) => rec[k] === m[k];
  if (!same("dev200") || !same("nulls_answerable") || !same("nulls_abstained")) throw new Error("blend parity text assumes equal dev-200 and nulls");
  setText("after-blend-parity", "The record was read again in the same job, as the anchor for the platform. On " +
    `dev-200 it matched its stored Modal reading: ${rec.dev200} right and ${rec.nulls_answerable} nulls on ` +
    `answerable questions both times, with ${B.identical_replies} of ${B.questions} replies identical character for ` +
    `character. Synthetic nulls abstained were ${rec.nulls_abstained}% on both. False abstention moved from ` +
    `${m.false_abstain}% to ${rec.false_abstain}%, and picker validation from ${m.picker_val} to ${rec.picker_val}, ` +
    `which raised that bar to ${bars.picker_val.toFixed(1)}. R2, rebuilt in the job from its adapter, read ` +
    `${r2.dev200} right and ${r2.nulls_abstained}% of synthetic nulls against its merged folder's ${r2m.dev200} and ` +
    `${r2m.nulls_abstained}% on Modal. That gap mixes the platform with the bf16 rounding of the merged folder; it ` +
    "decided nothing.");
}

// Two small panels, round 1 against round 2: mean log-prob change and KL to the start on below-mean replies.
function curvesFigure(C) {
  const host = document.getElementById("after-curves");
  const panels = [["negative/dlogp", "Log-prob change, below-mean replies"], ["negative/kl", "KL to the start, below-mean replies"]];
  const rounds = [["r1", "Round 1", "base"], ["r2", "Round 2", "tuned"]];
  const W = 300, H = 190, m = { l: 52, r: 62, t: 26, b: 30 };
  const box = el("div", { class: "small-multiples", style: "display:flex;flex-wrap:wrap;gap:16px" });
  for (const [key, title] of panels) {
    const vals = [...C.series[key].r1, ...C.series[key].r2, 0];
    const lo = Math.min(...vals), hi = Math.max(...vals);
    const x = (i) => m.l + (i / (C.windows.length - 1)) * (W - m.l - m.r);
    const y = (v) => m.t + ((hi - v) / (hi - lo || 1)) * (H - m.t - m.b);
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, width: W, role: "img", "aria-label": `${title}, round 1 and round 2` });
    const t = svg("text", { x: m.l, y: 14, class: "axis" });
    t.textContent = title;
    s.append(t);
    for (const v of [...new Set([lo, 0, hi])]) {
      s.append(svg("line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v), class: "grid" }));
      const lab = svg("text", { x: m.l - 6, y: y(v) + 4, class: "axis", "text-anchor": "end" });
      lab.textContent = v.toFixed(3);
      s.append(lab);
    }
    C.windows.forEach((w, i) => {
      if (i % 2) return;
      const lab = svg("text", { x: x(i), y: H - 10, class: "axis", "text-anchor": "middle" });
      lab.textContent = `steps ${w}`;
      s.append(lab);
    });
    for (const [r, label, role] of rounds) {
      const pts = C.series[key][r];
      s.append(svg("polyline", { points: pts.map((v, i) => `${x(i)},${y(v)}`).join(" "), fill: "none",
        stroke: roleColor(role), "stroke-width": 2 }));
      pts.forEach((v, i) => {
        const dot = svg("circle", { cx: x(i), cy: y(v), r: 4, fill: roleColor(role), stroke: "var(--surface)", "stroke-width": 2 });
        attachTip(dot, `${label}, steps ${C.windows[i]}: ${v.toFixed(4)}`);
        s.append(dot);
      });
      const end = svg("text", { x: W - m.r + 6, y: y(pts[pts.length - 1]) + 4, class: "dlabel" });
      end.textContent = label;
      s.append(end);
    }
    box.append(s);
  }
  host.append(box);
  const last = (k, r) => C.series[k][r][C.series[k][r].length - 1];
  setText("after-curves-caption", "Measured, from the training logs. Mean over each 25-step window of the " +
    "change in log-probability per token of the replies below their group's mean (left), and of their KL to the " +
    `start (right). In the last window round 2 moved those replies ${last("negative/dlogp", "r2").toFixed(3)} ` +
    `against round 1's ${last("negative/dlogp", "r1").toFixed(3)}, with twice the KL weight. From ${C.source} ` +
    `(sha256 ${C.sha256.slice(0, 12)}).`);
}

// The move from Modal to Hugging Face Jobs and the parity check behind it.
function platformSwitch() {
  const A = R.after;
  if (!A) return;
  const H = A.hf_parity, pp = ivl1;
  setText("platforms-switch", "Training and eval ran on Modal until its credit came near the 5 USD floor we " +
    "kept. After that, jobs ran on Hugging Face Jobs. Before a verdict could be read there, the record was read on " +
    "an HF H200 and paired with its stored Modal H100 reading, seed 0. HF minus Modal is " +
    `${pp(H.short80.hf)} on the short set and ${pp(H.realtalk.hf)} on REALTALK. Modal's own seeds 1 and 2 against ` +
    `seed 0 give ${pp(H.short80.modal_s1)} and ${pp(H.short80.modal_s2)} on the short set, ` +
    `${pp(H.realtalk.modal_s1)} and ${pp(H.realtalk.modal_s2)} on REALTALK. One seed cannot rule out a small ` +
    "platform effect on the short set, so a candidate read on HF is paired only with an HF reading of the record. " +
    `From ${H.source} (sha256 ${H.sha256.slice(0, 12)}).`);
}

// Spend after the record, by piece of work, from the team's reports and ledgers; the billing pages beside it.
function costsAfter() {
  const C = (R.after || {}).costs;
  if (!C) return;
  const name = (w) => cap(w.replace(/^other: /, ""));
  const groups = new Map();
  for (const e of C.entries) {
    const g = groups.get(e.work) || { platforms: new Set(), m: 0, lo: 0, hi: 0, n: 0 };
    g.platforms.add(e.platform);
    g.n += 1;
    if (e.basis === "MEASURED") g.m += e.usd[0];
    else { g.lo += e.usd[0]; g.hi += e.usd[e.usd.length - 1]; }
    groups.set(e.work, g);
  }
  const range = (lo, hi) => (hi === 0 ? "" : Math.abs(hi - lo) < 0.005 ? money(lo) : `${money(lo)} to ${money(hi)}`);
  const all = [...groups.values()].reduce((a, g) => ({ m: a.m + g.m, lo: a.lo + g.lo, hi: a.hi + g.hi }), { m: 0, lo: 0, hi: 0 });
  table("platforms-after", ["Work after the record", "Platforms", "Measured", "Estimated"], [
    ...[...groups].map(([w, g]) => [name(w), [...g.platforms].join(", "), g.m ? money(g.m) : "", range(g.lo, g.hi)]),
    ["In all", "", money(all.m), range(all.lo, all.hi)],
  ]);
  const last = (p) => C.billing.filter((b) => b.platform === p && b.usd_used != null).at(-1);
  const md = last("Modal"), hf = last("Hugging Face");
  const at = (s) => { const [d, t] = s.split(" "); return `${Number(d.slice(8, 10))} December at ${t}`; };
  for (const id of ["platforms-after-head", "platforms-after-text", "platforms-after-caption"]) document.getElementById(id).hidden = false;
  setText("platforms-after-text", `From the record to the blend, the team's reports and ledgers give ` +
    `${money(all.m)} measured and ${range(all.lo, all.hi)} estimated, in ${C.entries.length} figures. ` +
    "The billing pages give the whole competition, the work before the record included: " +
    (md ? `Modal's usage page showed ${money(md.usd_used)} of ${money(md.of)} in credit used on ${at(md.at)}, ` +
      `${money(md.usd_left)} left` : "") + (md && hf ? "; " : "") +
    (hf ? `Hugging Face's billing page showed ${money(hf.usd_used)} of usage for the period on ${at(hf.at)}, ` +
      `${money(hf.usd_left)} in credit left` : "") + ".");
  setText("platforms-after-caption", "Measured figures are Modal's billing report, the call ledgers of the judges " +
    "and the data models, and White Circle's dashboard. Estimates are hours times the list rate, or a range a " +
    "report gives, as each source marks them; no Hugging Face job has a billed figure of its own. Where a billing " +
    "report followed an estimate, the report's figure is counted. Costs that no file gives a figure for, such as Modal's volume " +
    `storage, are left out. From ${C.source} (sha256 ${C.sha256.slice(0, 12)}): each figure is checked against the ` +
    "words of its report and each ledger is summed again.");
}

inlineValues();
figure1();
figure2();
figure3();
runsTable();
generalTable();
cicadaTable();
generationTable();
splitTable();
replayShare();
lostPart();
tunedGeneralPart();
undatedNotes();
languageLimit();
methodPart();
trainTime();
reproducePart();
ablationPart();
labelAudit();
comparePart();
compareSummary();
acceptPart();
pickerFinalPart();
failsPart();
shortGapPart();
short80Part();
dpo4Part();
pickerPart();
ggufPart();
q4FinalPart();
locomoPart();
afterPart();
resultsLead();
benchPart();
realworkPart();
cicadaTestPart();
overlapPart();
anyMentionPart();
compareExtras();
dpo2Part();
dpo3Part();
a2Part();
rowsReading();
nameSheetLimit();
labelAudits();
heldoutTables();
platformsTable();
partnerTable();
platformSwitch();
costsAfter();
materials();
submittedLines();
exampleBrowser();
checkPart();
