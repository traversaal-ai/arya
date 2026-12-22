import { test } from "node:test";
import assert from "node:assert/strict";
import { fillVars, unfillVars } from "./promptVars.js";

const cfg = { name: "Oak Agent", business: { business_name: "Oak" } };
const stored = "Thank you for calling {business_name}, this is {agent_name}.";
const shown = "Thank you for calling Oak, this is Oak Agent.";

test("the field shows the names and stores the variables", () => {
  assert.equal(fillVars(stored, cfg), shown);
  assert.equal(unfillVars(shown, cfg), stored);
});

test("an empty name shows a stand-in and survives the round trip", () => {
  const blank = { name: "", business: {} };
  assert.equal(fillVars(stored, blank), "Thank you for calling [business name], this is [agent name].");
  assert.equal(unfillVars(fillVars(stored, blank), blank), stored);
});

test("a rename follows through after an edit", () => {
  const edited = unfillVars(shown + " How can I help?", cfg);
  assert.equal(
    fillVars(edited, { name: "Elm Agent", business: { business_name: "Elm" } }),
    "Thank you for calling Elm, this is Elm Agent. How can I help?"
  );
});

test("part of a longer word is left alone, and so are odd characters", () => {
  assert.equal(unfillVars("Oakland is near", cfg), "Oakland is near");
  const odd = { name: "Bob (AI)", business: { business_name: "A+B Co." } };
  assert.equal(unfillVars("Bob (AI) at A+B Co. here", odd), "{agent_name} at {business_name} here");
  assert.equal(unfillVars("A cat", { name: "A", business: {} }), "A cat");
});
