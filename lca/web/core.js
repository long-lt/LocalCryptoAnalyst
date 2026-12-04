// Shared formatters, application state, DOM helpers and API client.
"use strict";

const $ = (id) => document.getElementById(id);
const fmt = new Intl.NumberFormat("vi-VN", {maximumSignificantDigits: 6});
const fixedFmtCache = new Map();
const fixedFmt = (digits) => {
  if (!fixedFmtCache.has(digits)) {
    fixedFmtCache.set(digits, new Intl.NumberFormat("vi-VN", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    }));
  }
  return fixedFmtCache.get(digits);
};
const time = (value) => value == null ? "—" : new Date(value).toLocaleString("vi-VN");
const shortTime = (value) => {
  if (value == null) return "—";
  const d = new Date(value);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const mo = String(d.getMonth() + 1).padStart(2, "0");
  return `${hh}:${mm} ${dd}/${mo}`;
};
const num = (value) => value == null || Number.isNaN(Number(value)) ? "—" : fmt.format(Number(value));
const dec = (value, digits = 2) => value == null || Number.isNaN(Number(value)) ? "—" : fixedFmt(digits).format(Number(value));
const priceDigits = (value) => {
  const a = Math.abs(Number(value));
  return a >= 100 ? 2 : a >= 1 ? 4 : 6;
};
const price = (value) => {
  if (value == null || Number.isNaN(Number(value))) return "—";
  const v = Number(value);
  return fixedFmt(priceDigits(v)).format(v);
};
const pct = (value, digits = 2) => value == null || Number.isNaN(Number(value)) ? "—" : dec(Number(value) * 100, digits) + "%";
const signedCls = (value, eps = 0.0001) => {
  const v = Number(value);
  if (!Number.isFinite(v) || Math.abs(v) < eps) return "";
  return v > 0 ? "positive" : "negative";
};
const signedDec = (value, digits = 2, suffix = "", eps = 0.0001) => {
  if (value == null || Number.isNaN(Number(value))) return "—";
  const v = Number(value);
  const clean = Math.abs(v) < eps ? 0 : v;
  const prefix = clean > 0 ? "+" : "";
  return prefix + dec(clean, digits) + suffix;
};

let snapshot;
let timeframe = "15m";
let appWatchlist = ["BTCUSDT", "ETHUSDT", "BNBUSDT"];
let historyPage = 0;
let comparison = [];
let marketRequest = 0;
let marketLoading = false;
let lastAutoRefresh = 0;
let liveTimer = null;
let liveRequest = false;
let liveQuotes = new Map();
let backtestObservers = [];
let logTimer = null;
let logLimit = 50;
let traderTimer = null;
let traderInitialLoaded = false;

/* Chart interactive state */
let chartHoverIndex = -1;
let chartMeta = null;

/* Active background jobs tracking */
const activeJobWatchers = new Map();

function syncWatchlistSelectors(list) {
  if (!Array.isArray(list) || !list.length) return;
  appWatchlist = list;
  for (const id of ["market-symbol", "method-symbol"]) {
    const sel = $(id);
    if (!sel) continue;
    const prev = sel.value;
    const next = list.map((s) => {
      const opt = document.createElement("option");
      opt.value = s;
      opt.textContent = s;
      return opt;
    });
    sel.replaceChildren(...next);
    sel.value = list.includes(prev) ? prev : list[0];
  }
  const datalist = $("analysis-symbol-list");
  if (datalist) {
    datalist.replaceChildren(...list.map((s) => {
      const opt = document.createElement("option");
      opt.value = s;
      return opt;
    }));
  }
}

function clearBacktestObservers() {
  for (const observer of backtestObservers) observer.disconnect();
  backtestObservers = [];
}

function el(tag, text, cls) {
  const result = document.createElement(tag);
  if (text != null) result.textContent = text;
  if (cls) result.className = cls;
  return result;
}

function button(label, handler, cls = "secondary") {
  const result = el("button", label, cls);
  result.type = "button";
  result.addEventListener("click", handler);
  return result;
}

function skeletonBlock(lines = 3) {
  const wrap = el("div", null, "skeleton-stack");
  const widths = ["w-40", "w-85", "w-65"];
  for (let i = 0; i < lines; i++) {
    wrap.append(el("div", null, `skeleton-line ${widths[i % widths.length]}`));
  }
  return wrap;
}

function themeTokens() {
  const cs = getComputedStyle(document.documentElement);
  const read = (name, fallback) => cs.getPropertyValue(name).trim() || fallback;
  return {
    line: read("--line", "#242830"),
    lineStrong: read("--line-strong", "#343a46"),
    muted: read("--muted", "#9aa2b1"),
    text: read("--text", "#f1f3f6"),
    accent: read("--accent", "#e5be73"),
    green: read("--green", "#4ec898"),
    red: read("--red", "#ec7a84"),
    blue: read("--blue", "#8cbef7"),
    surface: read("--surface", "#111316"),
  };
}

async function api(path, method = "GET", data) {
  const response = await fetch("/api/" + path, {
    method,
    ...(data !== undefined ? {
      headers: {"Content-Type": "application/json"},
      body: data instanceof Blob ? data : JSON.stringify(data),
    } : {}),
  });
  if (response.status === 204) return null;
  const raw = await response.text();
  let body = null;
  if (raw) {
    try {
      body = JSON.parse(raw);
    } catch {
      body = null;
    }
  }
  if (!response.ok) {
    const detail = body && Array.isArray(body.detail)
      ? body.detail.map((issue) => [issue.loc?.at(-1), issue.msg].filter(Boolean).join(" · ")).join(" / ")
      : body?.detail;
    throw new Error(detail || `Máy chủ gặp lỗi (HTTP ${response.status}). Vui lòng thử lại.`);
  }
  if (raw.trim() && body === null) {
    throw new Error("Phản hồi máy chủ không đúng định dạng JSON.");
  }
  return body;
}

function status(id, message, error = false, retryFn = null) {
  const target = $(id);
  if (!target) return;
  target.replaceChildren();
  target.classList.toggle("error", error);
  if (!message) return;
  target.append(el("span", message));
  if (error && typeof retryFn === "function") {
    target.append(button("Thử lại", retryFn, "secondary status-retry"));
  }
}

function task(formId, statusId, pending, action) {
  const form = $(formId);
  if (!form) return;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = form.querySelector("button:not([type]), button[type=submit]");
    submit.disabled = true;
    status(statusId, pending);
    try {
      status(statusId, await action(form) || "Đã cập nhật.");
    } catch (error) {
      status(statusId, error.message, true);
    } finally {
      submit.disabled = false;
    }
  });
}

function table(columns, rows, emptyText = "Chưa có kết quả.") {
  const root = el("div", null, "table-scroll");
  const grid = el("table");
  const header = grid.createTHead().insertRow();
  const colDefs = columns.map((col) => typeof col === "string" ? {label: col, cls: ""} : col);
  for (const col of colDefs) {
    const th = el("th", col.label, col.cls || "");
    th.scope = "col";
    header.append(th);
  }
  const body = grid.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    row.forEach((value, idx) => {
      const cls = colDefs[idx]?.cls || "";
      const cell = tr.insertCell();
      if (cls) cell.className = cls;
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "—";
    });
  }
  if (!rows.length) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = colDefs.length;
    cell.textContent = emptyText;
    cell.style.color = "var(--muted)";
  }
  root.append(grid);
  return root;
}

function definitions(entries, cls = "") {
  const list = el("dl", null, cls);
  for (const [label, value] of entries) {
    const dd = el("dd");
    if (value instanceof Node) dd.append(value);
    else dd.textContent = value ?? "—";
    list.append(el("dt", label), dd);
  }
  return list;
}

function detail(label, payload) {
  const item = el("details");
  item.append(el("summary", label), el("pre", typeof payload === "string" ? payload : JSON.stringify(payload, null, 2)));
  return item;
}

function card(title, ...content) {
  const result = el("article");
  result.append(el("h2", title), ...content);
  return result;
}

const trendLabels = {
  BULLISH: "Tăng", BEARISH: "Giảm", MIXED: "Đan xen",
  UPTREND: "Xu hướng tăng", DOWNTREND: "Xu hướng giảm", RANGE: "Đi ngang",
};
const trend = (value) => trendLabels[value] || value;
const trendCls = (value) => value === "BULLISH" || value === "UPTREND" ? "positive"
  : value === "BEARISH" || value === "DOWNTREND" ? "negative" : "";
const dirBadgeCls = (dir) => dir === "LONG" ? "done" : dir === "SHORT" ? "error" : "blocked";
const notification = (value) => ({
  sent: "Đã gửi qua Telegram.", failed: "Gửi Telegram thất bại.",
  disabled: "Telegram chưa được cấu hình.", filtered: "Không gửi vì đang lọc NO TRADE.",
}[value] || "");
