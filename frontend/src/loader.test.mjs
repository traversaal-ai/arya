// The loader runs on other people's websites, so its rules are checked here
// against the real file, run on a small stand-in for the browser's DOM:
// npm test (node --test src/loader.test.mjs)
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("./loader/index.js", import.meta.url), "utf8");
const ENGINE = "https://arya.example.com";

class El {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.style = {};
    this.attrs = {};
    this.handlers = {};
    const names = new Set();
    this.classList = {
      add: (c) => names.add(c),
      remove: (c) => names.delete(c),
      contains: (c) => names.has(c),
      toggle: (c, on) => (on ? names.add(c) : names.delete(c)),
    };
    if (tag === "iframe") {
      this.sent = [];
      this.contentWindow = {
        postMessage: (data, origin) => this.sent.push({ data, origin }),
      };
    }
  }
  set className(v) { v.split(/\s+/).forEach((c) => c && this.classList.add(c)); }
  setAttribute(k, v) { this.attrs[k] = v; }
  getAttribute(k) { return this.attrs[k] ?? null; }
  appendChild(c) { this.children.push(c); return c; }
  attachShadow() { return (this.shadow = new El("shadow")); }
  addEventListener(type, fn) { this.handlers[type] = fn; }
  focus() { focused = this; }
}
let focused = null;

function page(attrs = { "data-arya-agent-key": "pk_test" }) {
  const script = new El("script");
  script.src = `${ENGINE}/arya-widget.js`;
  Object.assign(script.attrs, attrs);
  const body = new El("body");
  const heard = [];
  const listeners = [];
  const window = {
    addEventListener: (type, fn) => type === "message" && listeners.push(fn),
  };
  const sandbox = {
    window,
    URL,
    URLSearchParams,
    encodeURIComponent,
    requestAnimationFrame: (fn) => fn(),
    CustomEvent: class { constructor(type, o) { this.type = type; this.detail = o.detail; } },
    document: {
      currentScript: script,
      querySelector: () => script,
      createElement: (t) => new El(t),
      body,
      // The page sees the shadow host while focus is on anything inside it.
      get activeElement() {
        const host = body.children[0];
        const inside = [p.button, p.iframe].includes(focused);
        return focused && inside ? host : focused;
      },
      dispatchEvent: (e) => heard.push(e),
    },
  };
  vm.createContext(sandbox);
  const run = () => vm.runInContext(SOURCE, sandbox);
  run();
  const wrap = body.children[0]?.shadow.children[1];
  const [panel, button] = wrap?.children ?? [];
  const p = {
    window, body, heard, run, wrap, panel, button,
    get iframe() { return panel.children[0]; },
    click: () => { focused = button; button.handlers.click(); },
    key: (k) => body.children[0].handlers.keydown({ key: k }),
    get focused() { return focused; },
    // A message as the browser would deliver it from the widget's iframe.
    say: (type, payload, over = {}) =>
      listeners.forEach((fn) =>
        fn({
          origin: ENGINE,
          source: p.iframe?.contentWindow,
          data: { source: "arya-widget", v: 1, type, payload },
          ...over,
        })
      ),
    mode: () =>
      panel.classList.contains("open") ? "open"
      : panel.classList.contains("mini") ? "mini" : "closed",
  };
  return p;
}

test("without a key the page is left alone", () => {
  const p = page({});
  assert.equal(p.body.children.length, 0);
  assert.equal(p.window.__aryaWidget, undefined);
});

test("a second copy of the script adds nothing", () => {
  const p = page();
  p.run();
  assert.equal(p.body.children.length, 1);
});

test("the app loads on the first click only, from the script's own address", () => {
  const p = page();
  assert.equal(p.iframe, undefined);
  p.click();
  assert.equal(p.iframe.src, `${ENGINE}/embed/pk_test`);
  assert.equal(p.mode(), "open");
  p.click();
  p.click();
  assert.equal(p.panel.children.length, 1);
});

test("messages from another site or another frame are ignored", () => {
  const p = page();
  p.click();
  p.say("widget:close", {}, { origin: "https://evil.example" });
  p.say("widget:close", {}, { source: {} });
  p.say("widget:close", {}, { data: { source: "other", v: 1, type: "widget:close" } });
  assert.equal(p.mode(), "open");
  assert.equal(p.heard.length, 0);
});

test("during a call the launcher minimizes; after any ending it closes", () => {
  for (const reason of ["user_ended", "agent_ended", "connection_lost"]) {
    const p = page();
    p.click();
    p.say("widget:conversationStarted", { sessionId: "s1" });
    p.click();
    assert.equal(p.mode(), "mini");
    p.say("widget:restore");
    p.say("widget:conversationEnded", { sessionId: "s1", reason });
    p.click();
    assert.equal(p.mode(), "closed");
    const ended = p.heard.find((e) => e.type === "arya:conversationEnded");
    assert.equal(ended.detail.reason, reason);
  }
});

test("closing tells the app, which ends a live call", () => {
  const p = page();
  p.click();
  p.say("widget:conversationStarted", { sessionId: "s1" });
  p.window.__aryaWidget.close();
  const last = p.iframe.sent.at(-1);
  assert.equal(last.origin, ENGINE);
  assert.equal(last.data.type, "host:view");
  assert.equal(last.data.payload.mode, "closed");
});

test("on a phone the launcher gives way once the app has its own close button", () => {
  const rule = SOURCE.match(/@media \(max-width: 640px\)[\s\S]*?\n    \}\n/)[0];
  assert.match(rule, /\.wrap\.open\.ready \.launcher \{ display: none; \}/);
  const p = page();
  p.click();
  assert.equal(p.wrap.classList.contains("open"), true);
  assert.equal(p.wrap.classList.contains("ready"), false);
  p.say("widget:ready", {});
  assert.equal(p.wrap.classList.contains("ready"), true);
  p.say("widget:close");
  assert.equal(p.wrap.classList.contains("open"), false);
});

test("the keyboard goes into the panel once it has loaded, and back out", () => {
  const p = page();
  p.click();
  assert.equal(p.focused, p.button); // nothing to land on yet
  p.say("widget:ready", {});
  assert.equal(p.focused, p.iframe);
  assert.equal(p.iframe.sent.at(-1).data.payload.mode, "open");
  p.say("widget:close");
  assert.equal(p.focused, p.button);
  p.click();
  assert.equal(p.focused, p.iframe);
});

test("a visitor who moved on keeps their place in the page", () => {
  const p = page();
  p.click();
  const field = new El("input");
  field.focus();
  p.say("widget:ready", {});
  assert.equal(p.focused, field);
  p.say("widget:close");
  assert.equal(p.focused, field);
});

test("Escape closes the panel, never a live call", () => {
  const p = page();
  p.click();
  p.say("widget:conversationStarted", { sessionId: "s1" });
  p.key("Escape");
  assert.equal(p.mode(), "open");
  p.say("widget:conversationEnded", { sessionId: "s1", reason: "user_ended" });
  p.key("Escape");
  assert.equal(p.mode(), "closed");
});

test("a passing error keeps the widget; a dead key removes it once closed", () => {
  const p = page();
  p.click();
  p.say("widget:error", { code: "network", fatal: false });
  p.say("widget:close");
  assert.notEqual(p.wrap.style.display, "none");
  p.click();
  p.say("widget:error", { code: "agent_gone", fatal: true });
  assert.equal(p.mode(), "open"); // the visitor can still read why
  p.say("widget:close");
  assert.equal(p.wrap.style.display, "none");
});
