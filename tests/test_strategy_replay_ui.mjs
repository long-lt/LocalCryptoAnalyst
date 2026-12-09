import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

function createDomShim() {
  const byId = new Map();

  class FakeClassList {
    constructor(node) {
      this.node = node;
    }
    _tokens() {
      return String(this.node.className || "").split(/\s+/).filter(Boolean);
    }
    add(...names) {
      const set = new Set(this._tokens());
      for (const n of names) if (n) set.add(n);
      this.node.className = [...set].join(" ");
    }
    remove(...names) {
      const drop = new Set(names);
      this.node.className = this._tokens().filter((t) => !drop.has(t)).join(" ");
    }
    toggle(name, force) {
      const has = this.contains(name);
      const next = force === undefined ? !has : Boolean(force);
      if (next) this.add(name);
      else this.remove(name);
      return next;
    }
    contains(name) {
      return this._tokens().includes(name);
    }
  }

  class FakeNode {
    constructor(tagName) {
      this.tagName = String(tagName || "div").toUpperCase();
      this.children = [];
      this.attributes = new Map();
      this.dataset = {};
      this.style = {};
      this.listeners = new Map();
      this._id = "";
      this._text = "";
      this.className = "";
      this.classList = new FakeClassList(this);
      this.hidden = false;
      this.disabled = false;
      this.value = "";
      this.type = "";
      this.title = "";
      this.href = "";
      this.scope = "";
      this.colSpan = 1;
      this.clientWidth = 640;
      this.clientHeight = 235;
      this.width = 0;
      this.height = 0;
    }
    set id(val) {
      if (this._id) byId.delete(this._id);
      this._id = String(val || "");
      if (this._id) byId.set(this._id, this);
    }
    get id() {
      return this._id;
    }
    set textContent(val) {
      this._text = val == null ? "" : String(val);
      this.children = [];
    }
    get textContent() {
      if (this.children.length) {
        return this._text + this.children.map((c) => c.textContent).join("");
      }
      return this._text;
    }
    setAttribute(name, value) {
      this.attributes.set(String(name), String(value));
      if (name === "id") this.id = value;
    }
    getAttribute(name) {
      return this.attributes.get(String(name)) ?? null;
    }
    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(fn);
    }
    dispatch(type, event = {}) {
      for (const fn of this.listeners.get(type) || []) {
        fn({target: this, currentTarget: this, preventDefault() {}, ...event});
      }
    }
    append(...nodes) {
      for (const n of nodes) {
        if (n == null) continue;
        if (typeof n === "string" || typeof n === "number") {
          const txt = new FakeNode("#text");
          txt._text = String(n);
          this.children.push(txt);
        } else {
          this.children.push(n);
        }
      }
    }
    replaceChildren(...nodes) {
      this.children = [];
      this._text = "";
      this.append(...nodes);
    }
    prepend(...nodes) {
      const converted = [];
      for (const n of nodes) {
        if (n == null) continue;
        if (typeof n === "string") {
          const txt = new FakeNode("#text");
          txt._text = n;
          converted.push(txt);
        } else {
          converted.push(n);
        }
      }
      this.children = [...converted, ...this.children];
    }
    querySelectorAll(selector) {
      const out = [];
      const match = (node) => {
        if (selector.startsWith(".")) return node.classList.contains(selector.slice(1));
        return node.tagName.toLowerCase() === selector.toLowerCase();
      };
      const walk = (node) => {
        for (const c of node.children) {
          if (match(c)) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    }
    querySelector(selector) {
      return this.querySelectorAll(selector)[0] || null;
    }
    createTHead() {
      const thead = new FakeNode("thead");
      thead.insertRow = () => {
        const tr = new FakeNode("tr");
        thead.append(tr);
        return tr;
      };
      this.append(thead);
      return thead;
    }
    createTBody() {
      const tbody = new FakeNode("tbody");
      tbody.insertRow = () => {
        const tr = new FakeNode("tr");
        tr.insertCell = () => {
          const td = new FakeNode("td");
          tr.append(td);
          return td;
        };
        tbody.append(tr);
        return tr;
      };
      this.append(tbody);
      return tbody;
    }
    getContext() {
      return {
        scale() {},
        beginPath() {},
        moveTo() {},
        lineTo() {},
        closePath() {},
        stroke() {},
        fill() {},
        arc() {},
        fillText() {},
        measureText: (s) => ({width: String(s).length * 6}),
        save() {},
        restore() {},
        setLineDash() {},
      };
    }
    getBoundingClientRect() {
      return {left: 0, top: 0, width: 640, height: 235};
    }
  }

  const document = {
    documentElement: new FakeNode("html"),
    hidden: false,
    visibilityState: "visible",
    createElement: (tag) => new FakeNode(tag),
    getElementById: (id) => byId.get(id) || null,
    querySelectorAll: () => [],
  };

  return {document, FakeNode};
}

function loadReplayHelpers() {
  const {document, FakeNode} = createDomShim();
  const rootCtx = {
    document,
    window: {},
    location: {hash: "#backtest"},
    devicePixelRatio: 1,
    ResizeObserver: class {
      observe() {}
      disconnect() {}
    },
    getComputedStyle: () => ({getPropertyValue: () => ""}),
    Node: FakeNode,
    Intl,
    Map,
    Set,
    Date,
    Number,
    String,
    Array,
    Object,
    Math,
    JSON,
    URLSearchParams,
    encodeURIComponent,
    console,
  };
  rootCtx.window = rootCtx;
  vm.createContext(rootCtx);
  vm.runInContext(fs.readFileSync("lca/web/core.js", "utf8"), rootCtx, {filename: "core.js"});
  vm.runInContext(fs.readFileSync("lca/web/market.js", "utf8"), rootCtx, {filename: "market.js"});
  vm.runInContext(fs.readFileSync("lca/web/analysis.js", "utf8"), rootCtx, {filename: "analysis.js"});
  return rootCtx;
}

function makeSampleResult() {
  return {
    id: "bt-101",
    symbol: "BTCUSDT",
    venue: "Binance USDⓈ-M Futures",
    method: "strategy-replay-2.0.0",
    split_at: 1762000000000,
    config: {
      symbol: "BTCUSDT",
      interval: "4h",
      start: "2026-10-01T00:00:00Z",
      end: "2026-11-15T00:00:00Z",
      initial_equity: 1000,
      risk_fraction: 0.01,
      fee_bps: 4,
      slippage_bps: 2,
      min_rr: 1.5,
      strict_mode: true,
      enable_tp1_be: true,
      max_hold_hours: 12,
      funding: true,
    },
    assumptions: [
      "Pure Deterministic Bot Rules",
      "Zero look-ahead",
      "70/30 chronological split",
    ],
    in_sample: {
      trades: [
        {
          entry_at: 1760000000000,
          exit_at: 1760014400000,
          side: "LONG",
          trigger_kind: "pullback",
          regime: "TRENDING_UP",
          entry: 62000,
          exit: 63200,
          r: 1.8,
          net: 18.0,
          reason: "take_profit",
        },
      ],
      equity_curve: [
        {at: 1760000000000, equity: 1000},
        {at: 1760014400000, equity: 1018},
      ],
      metrics: {
        total_return: 0.018,
        max_drawdown: 0.005,
        count: 1,
        win_rate: 1.0,
        profit_factor: null,
        sharpe: 1.9,
        average_r: 1.8,
        fees: 1.2,
        funding: -0.1,
        exit_reasons: {take_profit: 1},
        by_regime: {TRENDING_UP: {count: 1, win_rate: 1.0, expectancy_r: 1.8, net: 18.0}},
        by_trigger_kind: {pullback: {count: 1, win_rate: 1.0, expectancy_r: 1.8, net: 18.0}},
        sides: {LONG: {count: 1, net: 18.0}, SHORT: {count: 0, net: 0}},
      },
    },
    out_of_sample: {
      trades: [
        {
          entry_at: 1762100000000,
          exit_at: 1762110000000,
          side: "SHORT",
          trigger_kind: "retest",
          regime: "TRENDING_DOWN",
          entry: 64000,
          exit: 64600,
          r: -1.0,
          net: -10.0,
          reason: "stop_loss",
        },
        {
          entry_at: 1762200000000,
          exit_at: 1762220000000,
          side: "LONG",
          trigger_kind: "breakout",
          regime: "TRENDING_UP",
          entry: 65000,
          exit: 66950,
          r: 2.5,
          net: 24.75,
          reason: "take_profit",
        },
      ],
      equity_curve: [
        {at: 1762000000000, equity: 1000},
        {at: 1762110000000, equity: 990},
        {at: 1762220000000, equity: 1014.75},
      ],
      metrics: {
        total_return: 0.01475,
        max_drawdown: 0.01,
        count: 2,
        win_rate: 0.5,
        profit_factor: 2.475,
        sharpe: 1.42,
        average_r: 0.75,
        fees: 2.4,
        funding: 0.35,
        exit_reasons: {take_profit: 1, stop_loss: 1},
        by_regime: {
          TRENDING_UP: {count: 1, win_rate: 1.0, expectancy_r: 2.5, net: 24.75},
          TRENDING_DOWN: {count: 1, win_rate: 0.0, expectancy_r: -1.0, net: -10.0},
        },
        by_trigger_kind: {
          breakout: {count: 1, win_rate: 1.0, expectancy_r: 2.5, net: 24.75},
          retest: {count: 1, win_rate: 0.0, expectancy_r: -1.0, net: -10.0},
        },
        sides: {LONG: {count: 1, net: 24.75}, SHORT: {count: 1, net: -10.0}},
      },
    },
    robustness: {
      double_friction: {
        total_return: 0.0085,
        max_drawdown: 0.014,
        count: 2,
        average_r: 0.42,
      },
    },
  };
}

test("HTML preserves required hooks, 13 form fields, defaults and no hardcoded method version", () => {
  const html = fs.readFileSync("lca/web/index.html", "utf8");
  for (const id of [
    "backtest",
    "backtest-form",
    "backtest-status",
    "backtest-out",
    "backtest-form-error",
    "replay-advanced",
    "replay-method-chip",
    "history-kind",
    "history-out",
    "compare",
    "compare-actions",
  ]) {
    assert.match(html, new RegExp(`id="${id}"`), `Missing id #${id}`);
  }
  const formSection = html.slice(html.indexOf('id="backtest"'), html.indexOf('id="history"'));
  for (const field of [
    "symbol",
    "interval",
    "start",
    "end",
    "initial_equity",
    "risk_fraction",
    "fee_bps",
    "slippage_bps",
    "min_rr",
    "max_hold_hours",
    "strict_mode",
    "enable_tp1_be",
    "funding",
  ]) {
    assert.match(formSection, new RegExp(`name="${field}"`), `Missing field ${field}`);
  }
  assert.match(formSection, /href="#backtest-history"/);
  assert.doesNotMatch(formSection, /strategy-replay-2\.0\.0/);
  assert.match(formSection, /id="replay-method-chip"[^>]*hidden><\/span>/);
});

test("Replay JS additions do not introduce innerHTML", () => {
  const appJs = fs.readFileSync("lca/web/app.js", "utf8");
  assert.doesNotMatch(appJs, /\.innerHTML\s*=/);
  const analysisJs = fs.readFileSync("lca/web/analysis.js", "utf8");
  const startIdx = analysisJs.indexOf("const REPLAY_EXIT_REASON_LABELS");
  const endIdx = analysisJs.indexOf("function stripFallbackPrefix");
  assert.ok(startIdx > 0 && endIdx > startIdx, "Replay section markers must exist");
  const replaySection = analysisJs.slice(startIdx, endIdx);
  assert.doesNotMatch(replaySection, /\.innerHTML\s*=/);
  assert.doesNotMatch(replaySection, /insertAdjacentHTML/);
});

test("backtestResult renders OOS first, separate curves, 2x stress verdict, diagnostics and newest-first journal", () => {
  const ctx = loadReplayHelpers();
  const root = ctx.document.createElement("div");
  root.replaceChildren(...ctx.backtestResult(makeSampleResult(), {source: "run", savedAt: 1762221000000}));

  const cards = root.children;
  assert.ok(cards.length >= 8);
  assert.ok(cards[1].classList.contains("replay-oos-card"), "OOS must be first primary result card");
  assert.ok(cards[2].classList.contains("replay-is-card"), "IS comparison follows OOS");
  assert.ok(cards[3].classList.contains("replay-robust-card"), "2x friction robustness follows");
  assert.ok(cards[4].classList.contains("replay-curves-grid"), "Paired equity curves section");

  const text = root.textContent;
  assert.match(text, /KẾT QUẢ NGOÀI MẪU · 30% CUỐI CHUỖI/);
  assert.match(text, /Vẫn dương sau stress test/);
  assert.match(text, /In-Sample · 70%/);
  assert.match(text, /Out-of-Sample · 30%/);
  assert.match(text, /strategy-replay-2\.0\.0/);

  // Paired equity curves: 2 separate canvases
  const canvases = cards[4].querySelectorAll("canvas");
  assert.equal(canvases.length, 2);

  // Trade journal sorted newest-first (65000 LONG entry before 64000 SHORT entry)
  const journalCard = cards[6];
  const tbody = journalCard.querySelector("tbody");
  assert.equal(tbody.children.length, 2);
  assert.match(tbody.children[0].textContent, /65\.000/);
  assert.match(tbody.children[1].textContent, /64\.000/);
});

test("backtestResult handles zero trades and null metrics without fabricating 0 or Infinity", () => {
  const ctx = loadReplayHelpers();
  const empty = makeSampleResult();
  empty.out_of_sample = {
    trades: [],
    equity_curve: [{at: 1762000000000, equity: 1000}],
    metrics: {
      total_return: 0,
      max_drawdown: 0,
      count: 0,
      win_rate: null,
      profit_factor: null,
      sharpe: null,
      average_r: null,
      fees: 0,
      funding: 0,
      exit_reasons: {},
      by_regime: {},
      by_trigger_kind: {},
      sides: {LONG: {count: 0, net: 0}, SHORT: {count: 0, net: 0}},
    },
  };
  empty.robustness = {
    double_friction: {
      total_return: 0,
      max_drawdown: 0,
      count: 0,
      average_r: null,
    },
  };

  const root = ctx.document.createElement("div");
  root.replaceChildren(...ctx.backtestResult(empty));
  const oosText = root.children[1].textContent;
  assert.match(oosText, /Không có lệnh trong giai đoạn này/);
  assert.doesNotMatch(oosText, /Infinity/);
  assert.match(root.children[3].textContent, /Chưa đủ dữ liệu/);
});

test("backtestResult handles negative 2x stress, malformed optional fields, history reopen and XSS payloads", () => {
  const ctx = loadReplayHelpers();
  const malformed = {
    symbol: '<img src=x onerror=alert(1)>',
    method: "strategy-replay-2.0.0",
    split_at: 1762000000000,
    config: {symbol: "ETHUSDT", interval: "1h", initial_equity: 500},
    assumptions: ['<script>alert(1)</script>'],
    in_sample: {trades: null, equity_curve: [], metrics: {count: 0}},
    out_of_sample: {
      trades: [{entry: 2000, side: "SHORT", net: -5}],
      equity_curve: [{at: 1, equity: 500}, {at: 2, equity: 495}],
      metrics: {total_return: -0.01, max_drawdown: 0.01, count: 1},
    },
    robustness: {
      double_friction: {total_return: -0.025, max_drawdown: 0.025, count: 1, average_r: -1.1},
    },
  };

  const root = ctx.document.createElement("div");
  root.replaceChildren(...ctx.backtestResult(malformed, {source: "history", savedAt: 1762225000000}));
  assert.match(root.children[0].textContent, /Bản ghi lịch sử/);
  assert.doesNotMatch(root.children[0].textContent, /Live/i);
  assert.match(root.children[3].textContent, /Âm sau stress test/);
  assert.equal(root.querySelectorAll("img").length, 0);
  assert.equal(root.querySelectorAll("script").length, 0);
});
