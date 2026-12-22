// Prompt variables, mirrored from backend/src/config.py (render_vars).
// Templates and generated prompts carry {agent_name} / {business_name}
// instead of a literal identity; the worker fills them on every call, and
// the UI uses this to show what will actually be spoken. Targeted
// replacement on purpose: other braces in a prompt pass through untouched,
// and an unset value leaves its token visible rather than a hole.
export const PROMPT_VARS = ["agent_name", "business_name"];

const LEGACY = { agent_name: "<Agent Name>", business_name: "<Business Name>" };

export function promptVars(cfg) {
  return {
    agent_name: (cfg?.name || "").trim(),
    business_name: (cfg?.business?.business_name || "").trim(),
  };
}

export function renderVars(text, cfg) {
  if (!text) return text || "";
  let out = text;
  for (const [key, value] of Object.entries(promptVars(cfg))) {
    if (!value) continue;
    out = out.split("{" + key + "}").join(value).split(LEGACY[key]).join(value);
  }
  return out;
}

/* The First message field shows the greeting as callers will hear it, and
   stores the variables underneath, so a later rename still follows through.
   `fillVars` is what the field displays; an empty name shows as a bracketed
   stand-in. `unfillVars` turns the edited text back into the stored form. */
const STAND_IN = { agent_name: "[agent name]", business_name: "[business name]" };
const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

export function fillVars(text, cfg) {
  let out = renderVars(text, cfg);
  for (const key of PROMPT_VARS) {
    out = out.split("{" + key + "}").join(STAND_IN[key]).split(LEGACY[key]).join(STAND_IN[key]);
  }
  return out;
}

export function unfillVars(text, cfg) {
  if (!text) return text || "";
  const vars = promptVars(cfg);
  const pairs = [];
  for (const key of PROMPT_VARS) {
    pairs.push([STAND_IN[key], key]);
    // One letter is a name still being typed, and would match every "a".
    if (vars[key].length > 1) pairs.push([vars[key], key]);
  }
  // Longest first, in one pass: "Oak Agent" must win over "Oak", and a value
  // already turned into a variable must not be looked at twice.
  pairs.sort((a, b) => b[0].length - a[0].length);
  const names = new Map(pairs.map(([value, key]) => [value, key]).reverse());
  const re = new RegExp(
    `(?<![\\p{L}\\p{N}])(?:${pairs.map(([v]) => escapeRe(v)).join("|")})(?![\\p{L}\\p{N}])`,
    "gu"
  );
  return text.replace(re, (hit) => `{${names.get(hit)}}`);
}
