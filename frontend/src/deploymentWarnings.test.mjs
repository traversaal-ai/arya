import { test } from "node:test";
import assert from "node:assert/strict";
import { endingSoon, noWebsites } from "./deploymentWarnings.js";

test("one warning names every agent it is about", () => {
  assert.deepEqual(
    endingSoon(
      [{ agent_name: "Sara", warnings: ["ends"] }, { agent_name: "Old engine" }],
      [{ name: "Draft", warnings: ["ends", "other"] }],
    ),
    [
      { text: "ends", agents: ["Sara", "Draft (not published)"] },
      { text: "other", agents: ["Draft (not published)"] },
    ],
  );
  assert.deepEqual(endingSoon([], []), []);
});

test("only a live public agent without websites is flagged", () => {
  const live = { status: "active", public_base_is_local: false, allowed_origins: [] };
  assert.equal(noWebsites(live), true);
  assert.equal(noWebsites({ ...live, status: "paused" }), false);
  assert.equal(noWebsites({ ...live, public_base_is_local: true }), false);
  assert.equal(noWebsites({ ...live, allowed_origins: ["https://a.co"] }), false);
});
