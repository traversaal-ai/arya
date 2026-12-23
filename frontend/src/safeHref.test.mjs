import { test } from "node:test";
import assert from "node:assert/strict";
import { safeLink } from "./safeHref.js";

test("web, mail and in-app links pass", () => {
  assert.equal(safeLink("https://example.com/a?b=1"), "https://example.com/a?b=1");
  assert.equal(safeLink("mailto:help@example.com"), "mailto:help@example.com");
  assert.equal(safeLink("#/docs/connectors"), "#/docs/connectors");
});

test("anything that could run code or leads nowhere is refused", () => {
  for (const bad of [
    "javascript:alert(1)", " JavaScript:alert(1)", "java\nscript:alert(1)",
    "data:text/html,<script>1</script>", "vbscript:x", "file:///etc/passwd",
    "#costs", "//evil.example", "docs/x.md", "", null, undefined, 5,
  ]) {
    assert.equal(safeLink(bad), null, String(bad));
  }
});
