import { test } from "node:test";
import assert from "node:assert/strict";
import { agentLabel, nameTakenBy } from "./agentNames.js";

const agents = [
  { id: "a", name: "Front desk", business_name: "Lakeside Dental" },
  { id: "b", name: "front desk ", business_name: "Northgate Physio" },
  { id: "c", name: "Store helper", business_name: "Oak Street Market" },
];

test("a name in use is found whatever its case or spacing", () => {
  assert.equal(nameTakenBy(agents, " STORE HELPER", "new")?.id, "c");
  assert.equal(nameTakenBy(agents, "Something else", "new"), null);
  assert.equal(nameTakenBy(agents, "", "new"), null);
  assert.equal(nameTakenBy(null, "Store helper", "new"), null);
});

test("an agent may keep its own name", () => {
  assert.equal(nameTakenBy(agents, "Store helper", "c"), null);
});

test("only duplicates carry the business name", () => {
  assert.equal(agentLabel(agents[0], agents), "Front desk (Lakeside Dental)");
  assert.equal(agentLabel(agents[2], agents), "Store helper");
});
