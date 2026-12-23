import { test } from "node:test";
import assert from "node:assert/strict";
import { fmtDays } from "./fmtDays.js";

const NOW = new Date("2026-12-23T12:00:00");
const days = (a, b, locale = "en-GB") => fmtDays(a, b, NOW, locale);

test("a range reads as days, not as computer dates", () => {
  assert.equal(days("2026-12-16", "2026-12-22"), "16 to 22 Dec");
  assert.equal(days("2026-12-16", "2026-12-22", "en-US"), "Dec 16 to 22");
  assert.equal(days("2026-11-28", "2026-12-04"), "28 Nov to 4 Dec");
  assert.equal(days("2026-12-22", "2026-12-22"), "22 Dec");
  assert.match(days("2025-12-28", "2026-01-03"), /2025 to .*2026/);
});
