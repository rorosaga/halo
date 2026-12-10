// The verifier of competition/checkable_memory.py (recover, reason, verify), ported line for line so the page and
// the helper give the same verdict on the same input. A quote counts only when it is an exact substring of the
// source: no whitespace or case normalisation, as in the helper. looselyFound is the eval's diagnostic
// (memeval/match.py located_loosely), shown beside a quote that fails, never counted as found.
// Runs in the browser (window.HaloVerify) and in node (module.exports), with no network call.
// Known difference: Python's json reads NaN and Infinity, JSON.parse does not.
(function (root) {
  "use strict";

  const KINDS = ["fact", "preference", "decision", "plan", "event"];
  const FADES = ["evergreen", "durable", "active", "volatile"];
  const STAKES = ["high", "normal"];
  const MAX_QUOTE = 240;
  const THINK = /<think>[\s\S]*?(?:<\/think>|$)/g;
  // Python's str.isspace() set, which str.strip() and str.split() use.
  const SPACE = new Set(
    "\t\n\u000b\f\r\u001c\u001d\u001e\u001f \u0085          " +
      "       　",
  );

  // What Python's repr escapes: str.isprintable() is false for these categories.
  const UNPRINTABLE = /^[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}\p{Zs}]$/u;
  const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
  const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  const pyLen = (s) => Array.from(s).length;
  const pyStrip = (s) => {
    const cs = Array.from(s);
    let a = 0;
    let b = cs.length;
    while (a < b && SPACE.has(cs[a])) a++;
    while (b > a && SPACE.has(cs[b - 1])) b--;
    return cs.slice(a, b).join("");
  };
  const pySplit = (s) => {
    const out = [];
    let word = "";
    for (const c of s) {
      if (SPACE.has(c)) {
        if (word) out.push(word);
        word = "";
      } else word += c;
    }
    if (word) out.push(word);
    return out;
  };
  const pyFalsy = (v) =>
    v === null || v === undefined || v === false || v === 0 || v === "" ||
    (Array.isArray(v) && v.length === 0) || (isObject(v) && Object.keys(v).length === 0);

  // repr() of the JSON values a reply can hold, for the reason strings.
  function pyRepr(v) {
    if (v === null || v === undefined) return "None";
    if (v === true) return "True";
    if (v === false) return "False";
    if (typeof v === "number") return String(v);
    if (typeof v === "string") {
      const q = v.includes("'") && !v.includes('"') ? '"' : "'";
      let out = "";
      for (const c of v) {
        const n = c.codePointAt(0);
        if (c === "\\") out += "\\\\";
        else if (c === q) out += "\\" + q;
        else if (c === "\n") out += "\\n";
        else if (c === "\r") out += "\\r";
        else if (c === "\t") out += "\\t";
        else if (c !== " " && UNPRINTABLE.test(c)) {
          const hex = n.toString(16);
          out += n < 0x100 ? "\\x" + hex.padStart(2, "0") : n < 0x10000 ? "\\u" + hex.padStart(4, "0") : "\\U" + hex.padStart(8, "0");
        } else out += c;
      }
      return q + out + q;
    }
    if (Array.isArray(v)) return "[" + v.map(pyRepr).join(", ") + "]";
    return "{" + Object.entries(v).map(([k, x]) => pyRepr(k) + ": " + pyRepr(x)).join(", ") + "}";
  }
  const tupleRepr = (xs) => "(" + xs.map(pyRepr).join(", ") + ")";

  // The end of the JSON value that starts with "{" at i (strings respected), or -1 when it never closes.
  function objectEnd(text, i) {
    let depth = 0;
    let inString = false;
    for (let j = i; j < text.length; j++) {
      const c = text[j];
      if (inString) {
        if (c === "\\") j++;
        else if (c === '"') inString = false;
      } else if (c === '"') inString = true;
      else if (c === "{" || c === "[") depth++;
      else if (c === "}" || c === "]") {
        depth--;
        if (depth === 0) return j + 1;
      }
    }
    return -1;
  }

  // The reply's JSON object: the whole reply, else the last top-level object holding one of `keys`, found in code
  // fences or prose, outside any <think> block (the eval's lenient reading).
  function recover(raw, keys = ["facts", "notes"]) {
    if (!raw) return null;
    const holds = (o) => isObject(o) && keys.some((k) => has(o, k));
    try {
      const obj = JSON.parse(raw);
      if (holds(obj)) return obj;
    } catch (e) {
      // not one JSON value: search inside it
    }
    const text = raw.replace(THINK, "");
    let found = null;
    let i = 0;
    while ((i = text.indexOf("{", i)) !== -1) {
      const end = objectEnd(text, i);
      let obj;
      try {
        if (end === -1) throw new Error("open");
        obj = JSON.parse(text.slice(i, end));
      } catch (e) {
        i += 1;
        continue;
      }
      if (holds(obj)) found = obj;
      i = end;
    }
    return found;
  }

  // Python's date.fromisoformat plus the YYYY-MM-DD shape.
  function isDate(value) {
    if (typeof value !== "string" || !/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(value)) return false;
    const [y, m, d] = value.split("-").map(Number);
    const day = new Date(0);
    day.setUTCFullYear(y, m - 1, d);
    return y >= 1 && day.getUTCFullYear() === y && day.getUTCMonth() === m - 1 && day.getUTCDate() === d;
  }

  // Why an item cannot be stored, or null when it can.
  function reason(section, item, source) {
    if (!isObject(item)) return "not an object";
    const quote = item.quote;
    const text = item.text;
    if (typeof text !== "string" || !pyStrip(text)) return "no text";
    if (typeof quote !== "string" || !pyStrip(quote)) return "no quote";
    if (pyLen(quote) > MAX_QUOTE) return `quote of ${pyLen(quote)} characters, over ${MAX_QUOTE}`;
    if (!source.includes(quote)) return "quote not in the source";
    if (section === "facts") {
      if (typeof item.speaker !== "string") return "no speaker";
      if (!KINDS.includes(item.kind)) return `kind ${pyRepr(item.kind)} is not one of ${tupleRepr(KINDS)}`;
      if (has(item, "fade") && !FADES.includes(item.fade)) {
        return `fade ${pyRepr(item.fade)} is not one of ${tupleRepr(FADES)}`;
      }
    } else {
      if (!has(item, "due")) return "no due (give null when undated)";
      if (item.due !== null && !isDate(item.due)) return `due ${pyRepr(item.due)} is not YYYY-MM-DD or null`;
      if (has(item, "stake") && !STAKES.includes(item.stake)) {
        return `stake ${pyRepr(item.stake)} is not one of ${tupleRepr(STAKES)}`;
      }
    }
    return null;
  }

  // {kept, dropped} for a reply (its text, or the parsed object) against the whole source. Offsets count
  // characters (code points), as Python's do.
  function verify(reply, source) {
    const memory = typeof reply === "string" ? recover(reply) : reply;
    if (!isObject(memory)) {
      return { kept: [], dropped: [{ item: null, reason: "no JSON object with facts or notes" }] };
    }
    const kept = [];
    const dropped = [];
    for (const [section, entry] of entries(memory)) {
      const why = reason(section, entry, source);
      if (why) dropped.push({ item: entry, section, reason: why });
      else {
        const start = pyLen(source.slice(0, source.indexOf(entry.quote)));
        kept.push({ ...entry, item: section.slice(0, -1), start, end: start + pyLen(entry.quote) });
      }
    }
    return { kept, dropped };
  }

  // [section, entry] pairs in the order verify reads them: facts, then notes; a lone object counts as a list of one.
  function entries(memory) {
    const out = [];
    for (const section of ["facts", "notes"]) {
      const value = has(memory, section) ? memory[section] : undefined;
      const list = pyFalsy(value) ? [] : value;
      for (const entry of Array.isArray(list) ? list : [list]) out.push([section, entry]);
    }
    return out;
  }

  // Diagnostic only: the quote is found after whitespace collapsing and case folding.
  function looselyFound(haystack, needle) {
    // upper then lower: close to Python's casefold (ß, ﬁ and final sigma fold alike); the eval uses casefold.
    const squash = (s) => pySplit(s).join(" ").toUpperCase().toLowerCase();
    return Boolean(pyStrip(needle)) && squash(haystack).includes(squash(needle));
  }

  const api = { KINDS, FADES, STAKES, MAX_QUOTE, recover, reason, verify, entries, looselyFound, pyRepr };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.HaloVerify = api;
})(typeof window !== "undefined" ? window : this);
