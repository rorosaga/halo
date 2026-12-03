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
  table("general-table", ["Check", ...cols, "Tuned"], rows.map((r) => [...r, null]));
  document.getElementById("general-caption").textContent =
    "Measured, 1 seed, served by " + [...new Set(R.general.map((g) => g.report.base_url))].join(", ") +
    ". Knowledge and math sets are prepared and not yet run.";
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

function generationTable() {
  const g = R.generation || { rows: [] };
  if (!g.rows.length) { document.getElementById("generation-caption").append(pending("no ledger yet")); return; }
  table("generation-table", ["Provider", "Model", "Used for", "Calls", "Tokens in", "Tokens out", "Est. cost"],
    g.rows.map((r) => [r.provider, r.model, r.purpose, r.calls, r.prompt_tokens.toLocaleString("en"),
      r.completion_tokens.toLocaleString("en"), money(r.usd)]));
  document.getElementById("generation-caption").textContent =
    "Measured token counts from the generator's ledgers (" + g.sources.join(", ") + "). Cost is estimated: tokens " +
    "times list price, before the 21 percent VAT Nebius adds. This draft covers the pilot builds only.";
}

function platformsTable() {
  const gen = (R.generation || { rows: [] }).rows;
  const by = (p) => gen.filter((r) => r.provider === p);
  const sum = (rows, f) => rows.reduce((a, r) => a + f(r), 0);
  const routerRuns = R.runs.filter((r) => r.meta.served.includes("OpenRouter"));
  const routerGeneral = R.general.filter((g) => String(g.report.base_url).includes("openrouter"));
  const routerUsd = sum(routerRuns, (r) => usd(r) || 0) + sum(by("openrouter"), (r) => r.usd) +
    sum(routerGeneral, (g) => g.report.usage.reported_usd ?? g.report.usage.est_usd ?? 0);
  const nebius = by("nebius");
  table("platforms-table", ["Platform", "What we used it for", "How much"], [
    ["Nebius Token Factory", "Synthetic data: planner, renderer, labeller and verifier models",
      nebius.length ? `${sum(nebius, (r) => r.calls)} calls, ${money(sum(nebius, (r) => r.usd))} (pilot builds)` : null],
    ["OpenRouter", "Hosted baselines for the eval and the general check",
      routerRuns.length ? `${routerRuns.length} eval runs and ${routerGeneral.length} general check, ${money(routerUsd)}` : null],
    ["Modal", "Training and GPU eval", pending("pending the run")],
    ["Hugging Face", "This Space, the model and the dataset", pending("pending upload")],
  ]);
}

function materials() {
  const list = document.getElementById("materials-list");
  const gen = [...new Set((R.generation || { rows: [] }).rows.map((r) => `${r.model} (${r.provider})`))];
  if (gen.length) list.append(el("li", {}, "Data generation models: ", el("code", { text: gen.join(", ") }), "."));
  const hosted = [...new Set(R.runs.map((r) => r.report.model))];
  if (hosted.length) list.append(el("li", {}, "Models scored as baselines: ", el("code", { text: hosted.join(", ") }), "."));
}

// ---------- inline values ----------

function inlineValues() {
  const base = groups().find((g) => g.role === "base");
  const v = {};
  if (base) {
    const short = largest(base.runs, (r) => bucketN(r, "xs"));
    const long = base.runs.filter((r) => bucketN(r, "m") + bucketN(r, "l") > 0);
    if (short && bucketN(short, "xs")) {
      v["base.precision"] = pct(metric(short, "precision"));
      v["base.json_strict"] = pct(metric(short, "json_strict"));
      v["base.score_xs"] = `${num(metric(short, "score", "xs"))} (${bucketN(short, "xs")} items under 4k tokens)`;
      const nf = metric(short, "n_with_forbidden");
      if (nf) {
        v["base.leak_items"] = String(Math.round(metric(short, "leak_rate") * nf));
        v["base.forbidden_items"] = String(Math.round(nf));
      }
    }
    let n = 0, total = 0;
    for (const r of long) for (const b of ["m", "l"]) {
      const k = bucketN(r, b);
      if (k) { n += k; total += k * metric(r, "score", b); }
    }
    if (n) v["base.score_long"] = `${num(total / n)} (${n} items)`;
  }
  document.querySelectorAll("[data-v]").forEach((node) => {
    const val = v[node.dataset.v];
    if (val === undefined || val === null) node.replaceWith(pending());
    else node.textContent = val;
  });
  const tuned = !R.draft;
  document.getElementById("draft-banner").hidden = tuned;
  document.body.classList.toggle("final", tuned);
  const served = [...new Set(R.runs.filter((r) => r.meta.role === "base").map((r) => r.meta.served))];
  document.getElementById("results-note").textContent = tuned
    ? "Base and tuned are served the same way; hover a mark for its run."
    : `No tuned model yet. The base-model runs here were served by ${served.join(", ")}, not by our own serving ` +
      "of the exact checkpoint; the final comparison serves base and tuned on the same GPU with 3 seeds.";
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
  let which = "gold";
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

// ---------- start ----------

document.getElementById("system-prompt").textContent = R.system_prompt || "";
document.body.classList.toggle("schema3", (R.schema_version || 0) >= 3);
inlineValues();
figure1();
figure2();
figure3();
runsTable();
generalTable();
cicadaTable();
generationTable();
splitTable();
labelAudits();
platformsTable();
materials();
exampleBrowser();
