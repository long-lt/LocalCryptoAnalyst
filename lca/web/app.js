"use strict";

const $ = (id) => document.getElementById(id);
const fmt = new Intl.NumberFormat("vi-VN", {maximumSignificantDigits: 6});
const decFmt = (digits) => new Intl.NumberFormat("vi-VN", {maximumFractionDigits: digits});
const time = (value) => value == null ? "—" : new Date(value).toLocaleString("vi-VN");
const num = (value) => value == null || Number.isNaN(Number(value)) ? "—" : fmt.format(Number(value));
const dec = (value, digits = 2) => value == null || Number.isNaN(Number(value)) ? "—" : decFmt(digits).format(Number(value));
const price = (value) => {
  if (value == null || Number.isNaN(Number(value))) return "—";
  const v = Number(value), a = Math.abs(v);
  return decFmt(a >= 1000 ? 2 : a >= 1 ? 4 : 6).format(v);
};
const pct = (value, digits = 2) => value == null || Number.isNaN(Number(value)) ? "—" : dec(Number(value) * 100, digits) + "%";

let snapshot;
let timeframe = "15m";
let ranking;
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
let traderTimer = null;

/* Live Monitor state */
const lmSymbols = new Map();
let lmStats = {};
let lmSortKey = "quote_volume";
let lmSortDesc = true;
let lmSocket = null;
let lmReconnectTimer = null;
let lmStatsTimer = null;
let lmRenderPending = false;
let lmActive = false;
let lmLastUpdate = 0;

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

async function api(path, method = "GET", data) {
  const response = await fetch("/api/" + path, {
    method,
    ...(data !== undefined ? {
      headers: {"Content-Type": "application/json"},
      body: data instanceof Blob ? data : JSON.stringify(data),
    } : {}),
  });
  if (response.status === 204) return null;
  const body = await response.json();
  if (!response.ok) {
    const detail = Array.isArray(body.detail) ? body.detail.map((issue) =>
      [issue.loc?.at(-1), issue.msg].filter(Boolean).join(" · ")).join(" / ") : body.detail;
    throw new Error(detail || "Yêu cầu thất bại");
  }
  return body;
}

function status(id, message, error = false) {
  const target = $(id);
  if (!target) return;
  target.textContent = message;
  target.classList.toggle("error", error);
}

function task(formId, statusId, pending, action) {
  const form = $(formId);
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
  for (const col of columns) {
    const th = el("th", col);
    th.scope = "col";
    header.append(th);
  }
  const body = grid.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const value of row) {
      const cell = tr.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "—";
    }
  }
  if (!rows.length) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = columns.length;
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

function syncActiveQuote() {
  const current = snapshot?.symbol || $("market-symbol").value;
  for (const btn of $("quotes").querySelectorAll(".quote")) {
    btn.classList.toggle("active", btn.dataset.symbol === current);
  }
}

async function overview() {
  try {
    const {markets} = await api("market/overview");
    $("quotes").replaceChildren(...markets.map((item) => {
      const node = button("", () => {
        $("market-symbol").value = item.symbol;
        syncActiveQuote();
        loadMarket(item.symbol);
      }, "quote");
      node.dataset.symbol = item.symbol;
      const head = el("div", null, "quote-head");
      const liveDot = el("span", null, "dot");
      liveDot.id = "live-dot-" + item.symbol;
      head.append(el("span", item.symbol, "token"), liveDot);
      const mark = el("span", price(item.close), "price");
      mark.id = "live-mark-" + item.symbol;
      const freshness = el("span", "Đang kết nối giá live…", "meta");
      freshness.id = "live-status-" + item.symbol;
      node.append(head, mark, freshness,
        el("span", item.error || `Đóng 15m ${price(item.close)} · ${time(item.last_closed_at)}`, "meta"));
      return node;
    }));
    syncActiveQuote();
    renderLiveQuotes();
  } catch (error) {
    $("quotes").replaceChildren(el("p", error.message, "status error"));
  }
}

function liveDescription(quote) {
  if (quote?.status === "live") return "Mark live · " + time(quote.event_at);
  if (quote?.event_at) return "Mark cuối · " + time(quote.event_at) + " · Đang kết nối lại";
  return "Đang kết nối giá live…";
}

function renderLiveQuotes() {
  for (const quote of liveQuotes.values()) {
    if ($("live-mark-" + quote.symbol)) {
      $("live-mark-" + quote.symbol).textContent = price(quote.mark_price);
      $("live-status-" + quote.symbol).textContent = liveDescription(quote);
      const dot = $("live-dot-" + quote.symbol);
      if (dot) dot.className = `dot ${quote.status === "live" ? "ok" : "warn"}`;
    }
  }
  const symbol = snapshot?.symbol || $("market-symbol").value;
  const quote = liveQuotes.get(symbol);
  const info = quote?.mark_price ? ` ${price(quote.mark_price)} USDT` : "";
  status("market-live-status", `${symbol}${info} · ${liveDescription(quote)}`);
}

async function refreshLiveQuotes() {
  if (liveRequest) return;
  liveRequest = true;
  try {
    const {quotes} = await api("market/live");
    liveQuotes = new Map(quotes.map((quote) => [quote.symbol, quote]));
    renderLiveQuotes();
    const selected = liveQuotes.get(snapshot?.symbol);
    const lastClose = snapshot?.timeframes["15m"]?.last_closed_at;
    if (liveTimer && !marketLoading && selected?.status === "live" && lastClose
        && selected.event_at >= lastClose + 903_000 && Date.now() - lastAutoRefresh >= 15_000) {
      lastAutoRefresh = Date.now();
      loadMarket(snapshot.symbol, {refresh: true});
      overview();
    }
  } catch {
    for (const item of liveQuotes.values()) item.status = "stale";
    renderLiveQuotes();
  } finally {
    liveRequest = false;
  }
}

function syncLiveTimer(active) {
  if (liveTimer) clearInterval(liveTimer);
  liveTimer = active ? setInterval(refreshLiveQuotes, 1000) : null;
  if (active) refreshLiveQuotes();
}

async function loadMarket(symbol, {refresh = false} = {}) {
  const request = ++marketRequest;
  marketLoading = true;
  if (!refresh) {
    snapshot = null;
    renderFrame();
    status("frame-status", `Đang tải ${symbol.toUpperCase()}…`);
  }
  try {
    const result = await api("market/" + encodeURIComponent(symbol.trim()));
    if (request !== marketRequest) return;
    snapshot = result;
    syncActiveQuote();
    renderFrame();
    renderLiveQuotes();
  } catch (error) {
    if (request !== marketRequest) return;
    status("frame-status", error.message, true);
  } finally {
    if (request === marketRequest) marketLoading = false;
  }
}

function renderFrame() {
  $("frames").replaceChildren(...["15m", "1h", "4h", "1d"].map((tf) => {
    const tab = button(tf.toUpperCase(), () => {
      timeframe = tf;
      renderFrame();
      $("frames").querySelector("[aria-pressed=true]")?.focus();
    });
    tab.setAttribute("aria-pressed", String(tf === timeframe));
    tab.disabled = !snapshot;
    return tab;
  }));
  const frame = snapshot?.timeframes[timeframe];
  if (!frame) {
    $("indicators").replaceChildren();
    $("structure").replaceChildren(el("p", "Chưa có dữ liệu."));
    $("futures").replaceChildren(el("p", "Chưa có dữ liệu."));
    $("chart").hidden = false;
    $("chart-empty").hidden = false;
    chart();
    return;
  }
  const i = frame.indicators;
  status("frame-status", `Nến đóng ${time(frame.last_closed_at)} (trễ ${num(Math.floor(frame.age_ms / 60000))}p)`);
  $("chart-empty").hidden = true;
  const atrPct = i.close ? (i.atr14 / i.close) : null;
  const rsiCls = i.rsi14 >= 70 ? "negative" : i.rsi14 <= 30 ? "positive" : "";
  const histCls = i.macd_histogram > 0 ? "positive" : i.macd_histogram < 0 ? "negative" : "";
  $("indicators").replaceChildren(...[
    ["Giá đóng", price(i.close)],
    ["Xu hướng", trend(i.trend), trendCls(i.trend)],
    ["EMA 20", price(i.ema20)],
    ["EMA 50", price(i.ema50)],
    ["EMA 200", price(i.ema200)],
    ["RSI 14", dec(i.rsi14, 2), rsiCls],
    ["MACD", dec(i.macd, 2)],
    ["Signal", dec(i.macd_signal, 2)],
    ["Histogram", dec(i.macd_histogram, 2), histCls],
    ["ATR 14", price(i.atr14)],
    ["Biến động (ATR%)", pct(atrPct, 2)],
    ["Volume", dec(i.volume, 2)],
    ["Volume SMA 20", dec(i.volume_sma20, 2)],
    ["Tỷ lệ volume", `${dec(i.volume_ratio, 2)}x`],
    ["Hỗ trợ", price(i.support)],
    ["Kháng cự", price(i.resistance)],
  ].map(([name, value, cls]) => {
    const node = el("div", null, "metric");
    node.append(el("span", name), el("strong", value, cls || ""));
    return node;
  }));

  const s = frame.structure;
  const biasLine = el("p");
  biasLine.append(el("span", "Thiên hướng: "), el("strong", trend(s.bias), trendCls(s.bias)));
  $("structure").replaceChildren(
    biasLine,
    table(["Sự kiện", "Mức giá", "Thời điểm"],
      [...s.events].reverse().map((e) => [e.kind, price(e.price), time(e.time)]),
      "Chưa ghi nhận sự kiện cấu trúc."),
    detail("Swing đã xác nhận và tạm thời", {highs: s.swing_highs, lows: s.swing_lows, provisional: s.provisional}),
  );

  const f = snapshot.futures;
  $("futures").replaceChildren(
    definitions([
      ["Mark price", price(f.funding?.mark_price)],
      ["Funding", pct(f.funding?.rate, 4)],
      ["Open Interest", dec(f.open_interest?.quantity, 2)],
      ["Thay đổi OI", pct(f.oi_context?.oi_change, 2)],
      ["Taker buy / sell", `${dec(f.taker.buy_volume, 2)} / ${dec(f.taker.sell_volume, 2)}`],
      ["Tỷ trọng taker buy", pct(f.taker.buy_share, 2)],
      ["Lệch sổ lệnh", pct(f.order_book?.imbalance, 2)],
      ["Sổ lệnh lúc", time(f.order_book?.at)],
    ], "dl-right"),
    detail("Dữ liệu Futures chi tiết", {
      ...f,
      order_book: f.order_book ? {...f.order_book, bids: undefined, asks: undefined} : null,
    }),
  );
  chart();
}

function draw(canvas, points) {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const ratio = devicePixelRatio || 1;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  if (!points.length) return;
  const candleChart = "high" in points[0];
  const high = Math.max(...points.map((c) => candleChart ? c.high : c.equity));
  const low = Math.min(...points.map((c) => candleChart ? c.low : c.equity));
  const spread = high - low || high * 0.01 || 1;
  const pad = 14, bottom = height - 28, right = Math.max(pad + 15, width - 86);
  const y = (value) => bottom - (value - low) * (bottom - pad) / spread;
  const step = (right - pad) / points.length;
  const x = (index) => pad + (index + 0.5) * step;
  ctx.font = "11px -apple-system, system-ui, sans-serif";
  for (let j = 0; j <= 4; j++) {
    const level = low + (high - low) * j / 4;
    const cy = bottom - j * (bottom - pad) / 4;
    ctx.strokeStyle = "#1f2937";
    ctx.beginPath(); ctx.moveTo(pad, cy); ctx.lineTo(right, cy); ctx.stroke();
    ctx.fillStyle = "#8e9eb2";
    ctx.fillText(num(level), right + 6, cy + 4);
  }
  if (!candleChart) {
    ctx.strokeStyle = "#e5be73";
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    points.forEach((c, i) => i ? ctx.lineTo(x(i), y(c.equity)) : ctx.moveTo(x(i), y(c.equity)));
    ctx.stroke();
  } else {
    points.forEach((c, i) => {
      ctx.fillStyle = ctx.strokeStyle = c.close >= c.open ? "#52c99f" : "#eb7d87";
      ctx.beginPath(); ctx.moveTo(x(i), y(c.high)); ctx.lineTo(x(i), y(c.low)); ctx.stroke();
      const body = Math.max(1.5, Math.min(8, step * 0.68));
      ctx.fillRect(x(i) - body / 2, y(Math.max(c.open, c.close)), body, Math.max(1.5, Math.abs(y(c.open) - y(c.close))));
    });
  }
  ctx.fillStyle = "#8e9eb2";
  ctx.fillText(time(points[0].start ?? points[0].at), pad, height - 8);
  if (width > 340) {
    const last = time(points.at(-1).start ?? points.at(-1).at);
    ctx.fillText(last, right - ctx.measureText(last).width, height - 8);
  }
}

function chart() {
  draw($("chart"), snapshot?.timeframes[timeframe].candles.slice(-90) || []);
}

function decisionCard(result) {
  const d = result.decision;
  const box = el("article");
  const head = el("div", null, "decision-head");
  const titleWrap = el("div", null, "decision-title");
  titleWrap.append(
    el("h2", result.symbol),
    el("span", d.direction, `badge lg ${dirBadgeCls(d.direction)}`),
    d.confidence ? el("span", `Độ tin cậy: ${d.confidence}`, "badge") : el("span"),
  );
  head.append(titleWrap, el("span", time(result.snapshot?.as_of ?? result.started_at), "step-meta"));
  box.append(head);

  if (d.direction === "NO TRADE") {
    const rows = [
      ["Vấn đề còn lại", d.unresolved_issues?.join(" · ") || "Chưa đạt điều kiện vào lệnh"],
      ...(d.entry_condition ? [["Điều kiện kích hoạt", d.entry_condition]] : []),
      ...(d.invalidation ? [["Vô hiệu hóa", d.invalidation]] : []),
    ];
    box.append(definitions(rows));
    return box;
  }

  const metrics = el("div", null, "metrics grid-4");
  for (const [label, value] of [
    ["Entry", price(d.entry)],
    ["Stop Loss", price(d.stop)],
    ["Take Profit", price(d.target)],
    ["R/R · Rủi ro", `${dec(d.risk_reward, 2)} · ${pct(d.risk?.fraction_of_entry, 2)}`],
  ]) {
    const m = el("div", null, "metric");
    m.append(el("span", label), el("strong", value));
    metrics.append(m);
  }
  box.append(metrics, definitions([
    ["Kích hoạt", d.entry_condition],
    ["Vô hiệu hóa", d.invalidation],
    ["Logic Stop / Target", [d.stop_logic, d.target_logic].filter(Boolean).join(" · ") || "—"],
    ["Hết hạn", time(d.expires_at)],
    ...(d.unresolved_issues?.length ? [["Lưu ý", d.unresolved_issues.join(" · ")]] : []),
  ]));
  return box;
}

const stepKindLabels = {data: "Dữ liệu", skill: "Skill", agent: "AI", gate: "Gate"};
const stepStatusLabels = {running: "Đang chạy…", done: "Hoàn tất", blocked: "Đứng ngoài", error: "Lỗi"};

function fallbackTrace(result) {
  const steps = [];
  if (result.snapshot) {
    const close = result.snapshot.timeframes?.["15m"]?.indicators?.close;
    steps.push({id: "market", title: "Thu thập dữ liệu Binance (1D, 4H, 1H, 15m & Futures)", kind: "data",
      status: "done", summary: `Đã xác minh 4 khung thời gian · Giá đóng 15m: ${num(close)}`});
  }
  for (const skill of result.skill_refs || []) {
    steps.push({id: "skill:" + skill.name, title: `Skill · ${skill.title || skill.name}`, kind: "skill", status: "done",
      summary: `Đã nạp Skill ${skill.name} v${skill.version || "?"}`,
      details: {name: skill.name, version: skill.version, tags: skill.tags, sha256: (skill.sha256 || "").slice(0, 12)}});
  }
  (result.attempts || []).forEach((att, idx) => {
    const n = idx + 1;
    if (att.analyst) {
      steps.push({id: `analyst:${n}`, title: `Analyst · Lượt ${n} (${result.model || "Ollama"})`, kind: "agent",
        status: "done", summary: `Đề xuất ${att.analyst.direction} (${att.analyst.confidence}) · ${att.analyst.thesis}`,
        details: {plan_id: att.analyst.plan_id, supporting_evidence: att.analyst.supporting_evidence}});
    }
    if (att.reviewer) {
      steps.push({id: `reviewer:${n}`, title: `Reviewer · Phản biện lượt ${n}`, kind: "agent",
        status: att.reviewer.verdict === "ACCEPT" ? "done" : "blocked",
        summary: `Phán quyết ${att.reviewer.verdict} · ${att.reviewer.counter_thesis}`,
        details: {blocking_issues: att.reviewer.blocking_issues, non_blocking_issues: att.reviewer.non_blocking_issues}});
    }
  });
  if (result.summary) {
    steps.push({id: "summary", title: "Synthesizer · Tóm tắt quyết định", kind: "agent", status: "done", summary: result.summary});
  }
  const d = result.decision;
  if (d) {
    const ok = d.direction !== "NO TRADE";
    steps.push({id: "gate", title: "Gate kiểm chứng & Quyết định cuối cùng", kind: "gate", status: ok ? "done" : "blocked",
      summary: ok ? `Quyết định ${d.direction} · Entry ${num(d.entry)} · SL ${num(d.stop)} · TP ${num(d.target)} (R/R ${num(d.risk_reward)})`
        : `Quyết định NO TRADE${d.unresolved_issues?.length ? " · " + d.unresolved_issues.join("; ") : ""}`});
  }
  return steps;
}

function pipelineList(steps) {
  const wrap = el("div", null, "pipeline");
  steps.forEach((step, idx) => {
    const box = el("div", null, "step");
    const head = el("div", null, "step-head");
    const title = el("div", null, "step-title");
    title.append(
      el("span", `${idx + 1}.`, "step-num"),
      el("span", stepKindLabels[step.kind] || step.kind, `badge ${step.kind || ""}`),
      el("span", step.title),
    );
    const meta = el("div", null, "step-meta");
    if (step.duration_ms != null) meta.append(el("span", `${(step.duration_ms / 1000).toFixed(1)}s`));
    meta.append(el("span", stepStatusLabels[step.status] || step.status, `badge ${step.status || ""}`));
    head.append(title, meta);
    box.append(head);
    if (step.summary) box.append(el("p", step.summary, "step-body"));
    if (step.details?.tags?.length || step.details?.version) {
      const tags = el("div", null, "step-tags");
      if (step.details.version) tags.append(el("span", `v${step.details.version}`, "badge"));
      if (step.details.sha256) tags.append(el("span", `#${step.details.sha256}`, "badge"));
      for (const tag of step.details.tags || []) tags.append(el("span", tag, "badge"));
      box.append(tags);
    }
    if (step.details?.sections && Object.keys(step.details.sections).length) {
      box.append(detail("Nội dung Skill đã nạp cho AI", step.details.sections));
    } else if (step.details?.supporting_evidence?.length) {
      box.append(el("p", "Bằng chứng: " + step.details.supporting_evidence.join(" · "), "step-meta"));
    }
    wrap.append(box);
  });
  return wrap;
}

function pipelineCard(steps, expanded = false) {
  if (expanded) return card("Tiến trình Pipeline", pipelineList(steps));
  const wrap = el("details");
  wrap.append(el("summary", `Xem chi tiết Pipeline (${steps.length} bước)`), pipelineList(steps));
  return card("Luồng xử lý AI & Skill", wrap);
}

function analysisResult(result) {
  const last = result.attempts.at(-1);
  const a = last?.analyst;
  const r = last?.reviewer;
  const steps = result.trace?.length ? result.trace : fallbackTrace(result);
  const nodes = [decisionCard(result)];
  if (a || r) {
    const pair = el("div", null, "pair");
    pair.append(
      card("Analyst", el("p", a?.thesis || "—"), definitions([
        ["Đề xuất", a?.direction],
        ["Bằng chứng", a?.supporting_evidence?.join(" · ") || "—"],
        ["Luận điểm đối lập", a?.counter_thesis],
        ["Kích hoạt", a?.activation],
        ["Vô hiệu hóa", a?.invalidation],
      ])),
      card("Reviewer", el("p", r?.verdict || "—"), definitions([
        ["Vấn đề chặn", r?.blocking_issues?.join(" · ") || "—"],
        ["Lưu ý", r?.non_blocking_issues?.join(" · ") || "—"],
        ["Luận điểm đối lập", r?.counter_thesis],
        ["Điều chỉnh", r?.corrections?.join(" · ") || "—"],
      ])),
    );
    nodes.push(pair);
  }
  if (result.snapshot) {
    const frames = Object.entries(result.snapshot.timeframes);
    nodes.push(card("Đa khung thời gian", table(
      ["Khung", "Xu hướng", "Cấu trúc", "RSI", "ATR", "Volume", "Nến đóng"],
      frames.map(([tf, frame]) => [
        tf.toUpperCase(),
        el("span", trend(frame.indicators.trend), trendCls(frame.indicators.trend)),
        el("span", trend(frame.structure.bias), trendCls(frame.structure.bias)),
        dec(frame.indicators.rsi14, 2),
        price(frame.indicators.atr14),
        dec(frame.indicators.volume, 2),
        time(frame.last_closed_at),
      ]),
    )));
  }
  nodes.push(pipelineCard(steps, false));
  const archive = [el("p", `${result.model} · ${result.prompt_version}`)];
  if (result.summary) archive.push(detail("Tóm tắt của model", result.summary));
  if (result.snapshot) {
    const f = result.snapshot.futures;
    const frames = Object.entries(result.snapshot.timeframes);
    archive.push(detail("Dữ liệu Futures & Cấu trúc đã dùng", {
      close_15m: result.snapshot.timeframes["15m"]?.indicators?.close,
      mark_price: f.funding?.mark_price,
      funding_rate: f.funding?.rate,
      oi_change: f.oi_context?.oi_change,
      taker_buy_share: f.taker?.buy_share,
      order_book_imbalance: f.order_book?.imbalance,
      structures: Object.fromEntries(frames.map(([tf, frame]) => [tf, frame.structure])),
    }));
  }
  archive.push(
    detail("Lượt phân tích và phản biện", result.attempts),
    detail("Phiên bản Skill và dấu vết dữ liệu", {
      id: result.id,
      skill_refs: result.skill_refs,
      candles: Object.fromEntries(Object.entries(result.snapshot?.timeframes || {}).map(([tf, f]) => [tf, f.candles.length])),
    }),
  );
  nodes.push(card("Hồ sơ & Dữ liệu gốc", ...archive));
  return nodes;
}

function scanResult(result, filter = "") {
  return [
    el("p", `${result.eligible} cặp qua lọc thanh khoản · ${result.ranking.length} cặp xếp hạng · ${result.excluded.length} cặp thiếu dữ liệu`, "panel-note"),
    table(["Hạng", "Symbol", "Điểm", "Volume 24h", "Trạng thái", "Reviewer"],
      result.ranking.map((item, i) => ({...item, place: i + 1})).filter((item) => !filter || item.signal === filter)
        .map((item) => [
          item.place,
          item.analysis_id ? button(item.symbol, () => openRecord(item.analysis_id)) : item.symbol,
          dec(item.score, 2),
          dec(item.quote_volume, 0),
          el("span", item.signal === "PENDING" ? "Chưa phân tích" : item.signal,
            `badge ${item.signal === "PENDING" ? "" : dirBadgeCls(item.signal)}`),
          item.verdict || "—",
        ])),
    detail("Bộ lọc và dữ liệu bị loại", {filters: result.filters, excluded: result.excluded}),
  ];
}

function backtestResult(result) {
  clearBacktestObservers();
  const panels = [];
  for (const [key, title] of [["in_sample", "Trong mẫu (In-Sample)"], ["out_of_sample", "Ngoài mẫu (Out-of-Sample)"]]) {
    const pass = result[key], m = pass.metrics;
    const plot = el("div", null, "chart-wrap");
    const canvas = el("canvas");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", "Đường vốn · " + title);
    plot.append(canvas);
    const observer = new ResizeObserver(() => draw(canvas, pass.equity_curve));
    observer.observe(canvas);
    backtestObservers.push(observer);
    const kpi = el("div", null, "metrics grid-4");
    for (const [label, value, cls] of [
      ["Lợi suất", pct(m.total_return, 2), m.total_return >= 0 ? "positive" : "negative"],
      ["Drawdown", pct(m.max_drawdown, 2), "negative"],
      ["Tỷ lệ thắng", pct(m.win_rate, 2)],
      ["Profit factor", dec(m.profit_factor, 2)],
      ["Sharpe", dec(m.sharpe, 2)],
      ["R trung bình", dec(m.average_r, 2)],
      ["Số lệnh", m.count],
      ["Phí · Funding", `${dec(m.fees, 2)} · ${dec(m.funding, 2)}`],
    ]) {
      const box = el("div", null, "metric");
      box.append(el("span", label), el("strong", value, cls || ""));
      kpi.append(box);
    }
    panels.push(card(title, kpi, plot, detail(`Nhật ký lệnh (${pass.trades?.length || 0})`, pass.trades)));
  }
  panels.push(card("Kiểm tra độ bền", el("p", "Mốc tách mẫu: " + time(result.split_at)),
    detail("Chi phí gấp đôi và stop rộng hơn", result.robustness), detail("Giả định mô phỏng", result.assumptions)));
  return panels;
}

async function history() {
  const page = historyPage;
  const kind = $("history-kind").value;
  try {
    const data = await api(`history?kind=${kind}&offset=${page * 20}`);
    if (page !== historyPage || kind !== $("history-kind").value) return;
    $("history-prev").disabled = page === 0;
    $("history-next").disabled = data.length < 20;
    $("history-out").replaceChildren(table(["Thời gian", "Symbol", "Quyết định", "Bản ghi", "So sánh"],
      data.map((record) => {
        const selected = comparison.some((entry) => entry.id === record.id);
        return [
          time(record.created_at),
          record.symbol || "—",
          record.decision ? el("span", record.decision, `badge ${dirBadgeCls(record.decision)}`) : "—",
          button("Mở", () => openRecord(record.id)),
          kind === "analysis" ? button(selected ? "Bỏ" : "So sánh", () => compareRecord(record.id)) : "—",
        ];
      }), "Chưa có bản ghi nào."));
  } catch (error) {
    status("history-status", error.message, true);
  }
}

async function openRecord(id) {
  location.hash = "history";
  try {
    const record = await api("history/" + id);
    const result = {...record.payload, id};
    clearBacktestObservers();
    $("compare").className = "";
    $("compare").replaceChildren(...(
      record.kind === "analysis" ? analysisResult(result) : record.kind === "backtest" ? backtestResult(result) :
        record.kind === "scan" ? [card("Kết quả scan", ...scanResult(result))] : [card("Thông báo", detail("Bản ghi", result))]
    ));
    $("compare").scrollIntoView({block: "start"});
  } catch (error) {
    status("history-status", error.message, true);
  }
}

async function compareRecord(id) {
  try {
    clearBacktestObservers();
    if (comparison.some((entry) => entry.id === id)) {
      comparison = comparison.filter((entry) => entry.id !== id);
    } else {
      const record = await api("history/" + id);
      comparison = [...comparison.filter((entry) => entry.id !== id), record].slice(-2);
    }
    $("compare").className = "pair";
    $("compare").replaceChildren(...comparison.map(({payload}) => decisionCard(payload)));
    history();
  } catch (error) {
    status("history-status", error.message, true);
  }
}

const skillForm = $("skill-form");
function openSkill(skill) {
  skillForm.elements.name.value = skill.name;
  skillForm.elements.text.value = skill.text || "";
  skillForm.elements.enabled.checked = skill.enabled;
  $("remove-skill").hidden = !skill.editable;
  status("skill-status", skill.error || (skill.editable ? "" : "Lưu để tạo bản tùy chỉnh local."), !!skill.error);
}

async function skills() {
  try {
    const data = await api("skills");
    $("skills-list").replaceChildren(...data.map((skill) => {
      const row = el("div", null, "skill-row");
      const label = el("div");
      label.append(el("h3", skill.title || skill.name), el("span", `v${skill.version || "Lỗi"} · ${skill.enabled ? "Đang bật" : "Đã tắt"}`));
      const actions = el("div", null, "skill-actions");
      actions.append(
        button("Mở", () => openSkill(skill)),
        button(skill.enabled ? "Tắt" : "Bật", async () => {
          try {
            await api("skills/" + skill.name, "PATCH", {enabled: !skill.enabled});
            if (skillForm.elements.name.value === skill.name) skillForm.elements.enabled.checked = !skill.enabled;
            await skills();
          } catch (error) {
            status("skill-status", error.message, true);
          }
        }),
      );
      row.append(label, actions);
      return row;
    }));
  } catch (error) {
    status("skill-status", error.message, true);
  }
}

function newSkill() {
  skillForm.reset();
  skillForm.elements.text.value = "# Tiêu đề\nVersion: 1.0.0\nTags: trend\n\n" +
    ["Mục tiêu", "Phạm vi", "Phương pháp", "Điều kiện", "Quy trình", "Ví dụ", "Hạn chế", "Tài liệu tham khảo"]
      .map((label) => "## " + label + "\n\n").join("");
  $("remove-skill").hidden = true;
  status("skill-status", "");
}

let savedModels = {};
function fillSettings(data) {
  savedModels = data;
  for (const field of $("settings-form").elements) {
    if (!field.name) continue;
    if (field.type === "checkbox") field.checked = data[field.name];
    else field.value = data[field.name];
  }
  scanModels(true);
  $("telegram-config").textContent = data.telegram_configured
    ? "Telegram đã cấu hình sẵn sàng."
    : "Thêm bot token và chat ID trong tệp .env rồi khởi động lại.";
}

async function settings() {
  try {
    fillSettings(await api("settings"));
  } catch (error) {
    status("settings-status", error.message, true);
  }
}

const riskProfileLabels = {safe: "An toàn", balanced: "Cân bằng", aggressive: "Mạo hiểm"};
const riskProfilePresets = {
  safe: {max_risk_pct: 0.75, max_leverage: 2},
  balanced: {max_risk_pct: 1.5, max_leverage: 3},
  aggressive: {max_risk_pct: 2.5, max_leverage: 5},
};

function renderTrader(data) {
  const s = data.summary;
  const a = data.account;
  const form = $("trader-form").elements;
  const profile = a.risk_profile || "balanced";
  const maxRisk = a.max_risk_pct ?? 1.5;
  const maxLev = a.max_leverage ?? 3;
  if (!$("trader-capital-details")?.open) {
    form.initial_capital.value = a.initial_capital;
    form.risk_profile.value = profile;
    form.max_risk_pct.value = maxRisk;
    form.max_leverage.value = maxLev;
  }
  const capSummary = $("trader-capital-summary");
  if (capSummary) {
    capSummary.textContent = `Vốn ban đầu: ${dec(a.initial_capital, 2)} USDT · Rủi ro: ${riskProfileLabels[profile] || profile} (≤${dec(maxRisk, 2)}%/lệnh · ≤${dec(maxLev, 1)}x) · Chỉnh sửa`;
  }
  const syncLabel = $("trader-sync-time");
  if (syncLabel) {
    syncLabel.textContent = `Live WebSocket · ${new Date().toLocaleTimeString("vi-VN")}`;
  }

  $("trader-stats").replaceChildren(...[
    ["Tổng tài sản (USDT)", dec(s.equity, 2)],
    ["Vốn khả dụng", dec(s.cash, 2)],
    ["Ký quỹ đang dùng", dec(s.used_margin, 2)],
    ["Vị thế đang mở", `${data.open_positions.length} lệnh`],
    ["Lãi/Lỗ tạm tính", (s.unrealized_pnl >= 0 ? "+" : "") + dec(s.unrealized_pnl, 2), s.unrealized_pnl >= 0 ? "positive" : "negative"],
    ["Lãi/Lỗ đã chốt", (s.realized_pnl >= 0 ? "+" : "") + dec(s.realized_pnl, 2), s.realized_pnl >= 0 ? "positive" : "negative"],
    ["Tỷ suất lợi nhuận", (s.total_return_pct >= 0 ? "+" : "") + dec(s.total_return_pct, 2) + "%", s.total_return_pct >= 0 ? "positive" : "negative"],
    ["Tỷ lệ thắng", s.win_rate_pct == null ? "—" : dec(s.win_rate_pct, 2) + "%"],
  ].map(([label, value, cls]) => {
    const node = el("div", null, "metric");
    node.append(el("span", label), el("strong", value, cls || ""));
    return node;
  }));

  const liveMap = data.live_prices || {};
  $("trader-open").replaceChildren(table(
    ["Symbol", "Chiều", "Rủi ro / Đòn bẩy", "Entry", "Giá Realtime", "SL / TP", "Ký quỹ (KL)", "PnL tạm tính"],
    data.open_positions.map((p) => {
      const liveMark = p.mark_price ?? liveMap[p.symbol] ?? livePrices.get(p.symbol)?.mark_price;
      const pnlNode = p.unrealized_pnl == null ? "—"
        : el("strong", `${p.unrealized_pnl >= 0 ? "+" : ""}${dec(p.unrealized_pnl, 2)} (${p.roe_pct >= 0 ? "+" : ""}${dec(p.roe_pct, 2)}%)`,
          p.unrealized_pnl >= 0 ? "positive" : "negative");
      const riskText = p.risk_pct != null
        ? `${dec(p.risk_pct, 2)}%${p.risk_amount != null ? ` (${dec(p.risk_amount, 2)} USDT)` : ""} · ${dec(p.leverage, 1)}x`
        : `${dec(p.leverage, 1)}x`;
      const markNode = liveMark == null ? "—" : el("strong", price(liveMark));
      return [
        el("strong", p.symbol),
        el("span", p.direction, `badge ${dirBadgeCls(p.direction)}`),
        el("span", riskText, "badge agent"),
        price(p.entry),
        markNode,
        `${price(p.stop)} / ${price(p.target)}`,
        `${dec(p.margin, 2)} (${dec(p.quantity, 4)})`,
        pnlNode,
      ];
    }), "Chưa có vị thế nào đang mở — AI đang theo dõi thị trường."));

  const openSymbols = new Set(data.open_positions.map((p) => p.symbol));
  const openAnalyses = new Set(data.open_positions.map((p) => p.analysis_id));
  const nowTs = Date.now();
  const buildSignalRow = (sig) => {
    const expired = !sig.expires_at || nowTs >= sig.expires_at;
    const opened = openAnalyses.has(sig.id);
    const stateLabel = opened ? "Đang mở lệnh"
      : expired ? "Hết hạn"
      : openSymbols.has(sig.symbol) ? "Đã có vị thế cùng mã"
      : nowTs < sig.confirmation_at ? "Chờ nến 15m đóng"
      : "Kiểm tra nến và giá khớp";
    const stateCls = opened ? "done" : expired ? "" : "agent";
    const liveMark = sig.mark_price ?? liveMap[sig.symbol] ?? livePrices.get(sig.symbol)?.mark_price;
    const liveNode = liveMark == null ? "—" : el("strong", price(liveMark));
    const rrText = sig.live_rr != null && !openSymbols.has(sig.symbol) && !expired
      ? `${dec(sig.risk_reward, 2)} (live ${dec(sig.live_rr, 2)})`
      : dec(sig.risk_reward, 2);
    return [
      time(sig.created_at),
      el("strong", sig.symbol),
      el("span", sig.direction, `badge ${dirBadgeCls(sig.direction)}`),
      price(sig.entry),
      liveNode,
      price(sig.stop),
      price(sig.target),
      rrText,
      el("span", stateLabel, `badge ${stateCls}`),
    ];
  };
  const activeSignals = data.recent_signals.filter((sig) => sig.expires_at && nowTs < sig.expires_at);
  const expiredSignals = data.recent_signals.filter((sig) => !sig.expires_at || nowTs >= sig.expires_at);
  const signalHeaders = ["Thời gian", "Symbol", "Chiều", "Entry", "Giá Realtime", "SL", "TP", "R/R", "Trạng thái"];
  const signalNodes = [
    table(
      signalHeaders,
      activeSignals.map(buildSignalRow),
      "Hiện chưa có tín hiệu LONG/SHORT nào còn hiệu lực.",
    ),
  ];
  if (expiredSignals.length) {
    const expiredWrap = el("details");
    expiredWrap.append(
      el("summary", `Xem ${expiredSignals.length} tín hiệu đã hết hạn`),
      table(
        signalHeaders,
        expiredSignals.map(buildSignalRow),
      ),
    );
    signalNodes.push(expiredWrap);
  }
  $("trader-signals").replaceChildren(...signalNodes);

  $("trader-closed").replaceChildren(table(
    ["Đóng lúc", "Symbol", "Chiều", "Rủi ro / Đòn bẩy", "Entry", "Exit", "Lý do", "Phí", "Lãi/Lỗ ròng"],
    data.closed_positions.map((p) => {
      const reasonBadge = el("span", p.close_reason || "—",
        `badge ${p.close_reason === "TP" ? "done" : p.close_reason === "SL" ? "error" : "blocked"}`);
      const pnl = el("strong", `${p.realized_pnl >= 0 ? "+" : ""}${dec(p.realized_pnl, 2)}`,
        p.realized_pnl >= 0 ? "positive" : "negative");
      const riskCol = p.risk_pct != null
        ? `${dec(p.risk_pct, 2)}%${p.risk_amount != null ? ` (${dec(p.risk_amount, 2)})` : ""} · ${dec(p.leverage, 1)}x`
        : `${dec(p.leverage, 1)}x`;
      return [
        time(p.closed_at), p.symbol, p.direction, riskCol, price(p.entry), price(p.exit_price),
        reasonBadge, dec((p.entry_fee || 0) + (p.exit_fee || 0), 2), pnl,
      ];
    }), "Chưa có lệnh nào đã đóng."));
}

async function loadTrader() {
  try {
    const data = await api("trader");
    renderTrader(data);
    if (data.closed_now?.length) {
      status("trader-status", `Hệ thống vừa tự động khớp ${data.closed_now.length} lệnh chạm SL/TP.`);
    }
  } catch (error) {
    status("trader-status", error.message, true);
  }
}

let traderSocket = null;
let traderReconnectTimer = null;

function closeTraderSocket() {
  if (traderReconnectTimer) {
    clearTimeout(traderReconnectTimer);
    traderReconnectTimer = null;
  }
  if (traderSocket) {
    traderSocket.onclose = null;
    traderSocket.onerror = null;
    traderSocket.onmessage = null;
    try { traderSocket.close(); } catch (_) {}
    traderSocket = null;
  }
}

function connectTraderSocket() {
  closeTraderSocket();
  if (location.hash !== "#trader") return;
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/api/trader/ws`);
  traderSocket = ws;
  ws.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data);
      renderTrader(data);
      if (data.closed_now?.length) {
        status("trader-status", `Hệ thống vừa tự động khớp ${data.closed_now.length} lệnh chạm SL/TP.`);
      }
    } catch (_) {}
  };
  ws.onclose = () => {
    if (traderSocket === ws) traderSocket = null;
    if (location.hash === "#trader") {
      const syncLabel = $("trader-sync-time");
      if (syncLabel) syncLabel.textContent = "Đang kết nối lại WebSocket…";
      traderReconnectTimer = setTimeout(connectTraderSocket, 1500);
    }
  };
  ws.onerror = () => {
    try { ws.close(); } catch (_) {}
  };
}

function syncTraderTimer(active) {
  if (traderTimer) {
    clearInterval(traderTimer);
    traderTimer = null;
  }
  if (active) {
    loadTrader();
    connectTraderSocket();
  } else {
    closeTraderSocket();
  }
}

async function loadLogs() {
  const select = $("log-symbol");
  const selected = select.value;
  try {
    const query = selected ? `logs?symbol=${encodeURIComponent(selected)}&limit=200` : "logs?limit=200";
    const data = await api(query);
    const currentOptions = [...select.options].map((o) => o.value);
    const nextOptions = ["", ...data.symbols];
    if (JSON.stringify(currentOptions) !== JSON.stringify(nextOptions)) {
      select.replaceChildren(...nextOptions.map((sym) => {
        const opt = el("option", sym || "Tất cả mã");
        opt.value = sym;
        return opt;
      }));
      select.value = nextOptions.includes(selected) ? selected : "";
    }
    const stageClass = {SKILL: "skill", AGENT: "agent", GATE: "gate", TRADER: "done", MONITOR: "", SCAN: "running", DATA: ""};
    const levelClass = {ERROR: "error", WARN: "blocked", INFO: "done"};
    $("logs-out").replaceChildren(table(
      ["Thời gian", "Mã", "Giai đoạn", "Mức", "Nội dung"],
      data.logs.map((row) => [
        time(row.created_at),
        el("strong", row.symbol),
        el("span", row.stage, `badge ${stageClass[row.stage] || ""}`),
        el("span", row.level, `badge ${levelClass[row.level] || ""}`),
        row.message,
      ]), "Chưa có dòng log nào."));
    status("logs-status", `Hiển thị ${data.logs.length} dòng log${select.value ? " của " + select.value : ""}.`);
  } catch (error) {
    status("logs-status", error.message, true);
  }
}

function syncLogTimer(active) {
  if (logTimer) {
    clearInterval(logTimer);
    logTimer = null;
  }
  if (active && $("log-auto").checked) {
    logTimer = setInterval(loadLogs, 5000);
  }
}

function renderTelegramUsers(data) {
  const inactive = data.total - data.active;
  const analysisActive = data.analysis_active ?? data.active;
  const traderActive = data.trader_active ?? data.active;
  const syncToggle = (id, count) => {
    const elToggle = $(id);
    if (!elToggle) return;
    elToggle.disabled = data.total === 0;
    elToggle.checked = data.total > 0 && count === data.total;
    elToggle.indeterminate = count > 0 && count < data.total;
  };
  syncToggle("users-toggle-all", data.active);
  syncToggle("users-toggle-analysis", analysisActive);
  syncToggle("users-toggle-trader", traderActive);

  $("users-stats").replaceChildren(...[
    ["Tổng số user", data.total],
    ["Nhận Phân tích AI", `${analysisActive}/${data.total}`, "positive"],
    ["Nhận Giao dịch Trader", `${traderActive}/${data.total}`, "positive"],
  ].map(([label, value, cls]) => {
    const node = el("div", null, "metric");
    node.append(el("span", label), el("strong", String(value), cls || ""));
    return node;
  }));

  const makeUserSwitch = (u, checked, labelText, patchBody) => {
    const sw = el("label", null, "switch");
    sw.title = `${labelText}: ${checked ? "Đang bật — bấm để tắt" : "Đang tắt — bấm để bật"}`;
    const input = el("input");
    input.type = "checkbox";
    input.checked = !!checked;
    input.setAttribute("aria-label", `${labelText} cho ${u.display_name || u.username || u.chat_id}`);
    input.addEventListener("change", async () => {
      input.disabled = true;
      try {
        await api("telegram/users/" + encodeURIComponent(u.chat_id), "PATCH", patchBody(input.checked));
        await telegramUsers(false);
        status("users-status", `Đã ${input.checked ? "bật" : "tắt"} ${labelText} cho ${u.display_name || u.username || u.chat_id}.`);
      } catch (err) {
        input.checked = !input.checked;
        status("users-status", err.message, true);
      } finally {
        input.disabled = false;
      }
    });
    sw.append(input, el("span", null, "slider"));
    const wrap = el("div", null, "skill-actions");
    wrap.append(sw, el("span", checked ? "Bật" : "Tắt", `badge ${checked ? "done" : "blocked"}`));
    return wrap;
  };

  $("users-out").replaceChildren(table(
    ["Tên hiển thị", "Username", "Chat ID", "Tất cả", "Noti Phân tích", "Noti Trader", "Đăng ký lúc", "Thao tác"],
    data.users.map((u) => {
      const allOn = !!(u.active && u.notify_analysis && u.notify_trader);
      const allWrap = makeUserSwitch(u, allOn, "tất cả thông báo", (val) => ({enabled: val}));
      const analysisWrap = makeUserSwitch(u, !!(u.active && u.notify_analysis), "Noti Phân tích AI", (val) => ({notify_analysis: val}));
      const traderWrap = makeUserSwitch(u, !!(u.active && u.notify_trader), "Noti Giao dịch Trader", (val) => ({notify_trader: val}));

      const delBtn = button("Xóa", async () => {
        if (!confirm(`Xóa user ${u.display_name || u.username || u.chat_id} khỏi danh sách?`)) return;
        try {
          await api("telegram/users/" + encodeURIComponent(u.chat_id), "DELETE");
          await telegramUsers(false);
        } catch (err) {
          status("users-status", err.message, true);
        }
      }, "danger");

      return [
        u.display_name || "—",
        u.username ? "@" + u.username : "—",
        u.chat_id,
        allWrap,
        analysisWrap,
        traderWrap,
        time(u.subscribed_at),
        delBtn,
      ];
    }), "Chưa có user Telegram nào đăng ký."));
}

async function telegramUsers(sync = false) {
  status("users-status", sync ? "Đang đồng bộ danh sách từ Telegram…" : "");
  try {
    const data = await api(sync ? "telegram/users/sync" : "telegram/users", sync ? "POST" : "GET");
    renderTelegramUsers(data);
    if (sync) {
      status("users-status", `Đã đồng bộ xong · Thêm mới: ${data.added} · Dừng nhận: ${data.stopped}.`);
    }
  } catch (error) {
    status("users-status", error.message, true);
  }
}

function connCard(name, info, active = false) {
  const ok = info?.status === "ok";
  const box = el("div", null, "conn-card");
  if (active) box.style.borderColor = "var(--accent-line)";
  const head = el("div", null, "conn-card-head");
  const title = el("strong", active ? `${name} (Đang dùng)` : name);
  const badge = el("span", ok ? "Sẵn sàng" : (info?.status || "Lỗi"), `badge ${ok ? "done" : "error"}`);
  head.append(title, badge);
  const detailText = [
    info?.version ? `v${info.version}` : null,
    info?.path ? info.path : null,
    info?.model ? `Model: ${info.model}` : null,
    info?.url ? info.url : null,
    info?.server_time ? `Giờ máy chủ: ${time(info.server_time)}` : null,
    info?.detail ? info.detail : null,
    info?.error ? `Lỗi: ${info.error}` : null,
  ].filter(Boolean).join(" · ") || (ok ? "Kết nối ổn định." : "Không thể kết nối.");
  box.append(head, el("p", detailText));
  return box;
}

let inventoryVersion = 0;
let testVersion = 0;

async function scanModels(useSaved = false) {
  const version = ++inventoryVersion;
  ++testVersion;
  const form = $("settings-form").elements;
  const provider = form.ai_provider.value;
  const local = provider === "ollama";
  for (const field of form) {
    if (/^(ollama_|agy_)/.test(field.name)) {
      field.disabled = !field.name.startsWith(provider + "_");
      field.closest("label").hidden = field.disabled;
    }
  }
  const select = form[provider + "_model"];
  const preferred = (!useSaved && select.value) || savedModels[select.name];
  const test = $("test-local-model");
  test.hidden = false;
  test.disabled = true;
  const suggestions = $("local-recommendations");
  suggestions.replaceChildren();
  status("model-test-status", "");
  const saved = savedModels[select.name];
  const preserveSaved = provider === savedModels.ai_provider && !!saved;
  select.required = !preserveSaved;
  select.replaceChildren(new Option(preserveSaved ? "Giữ cấu hình hiện tại (" + saved + ")" : "Chọn model", ""));
  status("model-scan-status", local ? "Đang quét máy, Ollama và Registry…" : "Đang đọc danh sách từ Agy CLI…");
  try {
    if (!local && form.agy_bin.value !== savedModels.agy_bin) {
      status("model-scan-status", "Lưu đường dẫn Agy mới để quét danh sách từ CLI đó.");
      select.required = false;
      return;
    }
    const data = await api(local ? "system/local-models?url=" + encodeURIComponent(form.ollama_url.value)
                                 : "system/agy-models");
    if (version !== inventoryVersion) return;
    const detailMap = new Map((data.installed_details || []).map(item => [item.model, item]));
    const fitBadge = fit => fit === "fit_gpu" ? "Chạy tốt trên GPU" : (fit === "slow" ? "Chạy được (có thể tràn CPU)" : "Thiếu bộ nhớ");
    const models = local
      ? data.models.map(id => {
          const d = detailMap.get(id);
          if (d && d.status === "ok") {
            const meta = [d.parameter_size, d.quantization, d.need_gib ? `cần ~${d.need_gib} GiB` : null, fitBadge(d.fit)].filter(Boolean).join(" · ");
            return {id, label: `${id} (${meta})`};
          }
          return {id, label: id};
        })
      : data.models;
    for (const model of models) select.add(new Option(model.label, model.id));
    if (models.some(model => model.id === preferred)) select.value = preferred;
    test.disabled = !select.value;
    if (local) {
      const h = data.hardware;
      const gpuInfo = h.gpu && h.gpu.budget_gib
        ? `GPU/Unified budget ~${h.gpu.budget_gib} GiB (${h.gpu.source})`
        : "CPU-only";
      status("model-scan-status", [h.os, h.cpu, h.ram_gib + " GiB RAM (" + h.available_gib +
        " GiB khả dụng)", gpuInfo, h.disk_gib + " GiB đĩa trống", data.error || (models.length + " model đã cài")].join(" · "), !!data.error);
      suggestions.append(el("strong", "Gợi ý tải từ Ollama Registry theo cấu hình máy (context 8k)"));
      if (data.error) suggestions.append(el("p", "Chưa xác định được model nào đã cài. Khởi động Ollama rồi quét lại."));
      if (h.available_gib < 4) suggestions.append(el("p", "Máy đang ít RAM khả dụng. Đóng bớt ứng dụng trước khi thử model."));
      for (const item of data.recommendations) {
        const meta = [
          `tải ${item.download_gb} GB`,
          item.parameter_size,
          item.quantization,
          `ước tính ~${item.need_gib} GiB RAM/VRAM (KV ~${item.kv_gib} GiB)`,
          fitBadge(item.fit),
        ].filter(Boolean).join(" · ");
        const row = el("p", `${item.model} · ${meta} · `);
        row.append(el("code", "ollama pull " + item.model));
        suggestions.append(row);
      }
      suggestions.append(el("p", data.recommendations.length
        ? "Chạy lệnh tải trong Terminal, sau đó bấm Quét lại để thử model."
        : "Chưa có model mới phù hợp hoặc không kết nối được Ollama Registry."));
    } else {
      status("model-scan-status", models.length ? models.length + " lựa chọn từ Agy CLI (chạy trong --sandbox)." : "Agy chưa trả về model nào.");
    }
  } catch (error) {
    if (version === inventoryVersion) status("model-scan-status", error.message, true);
  }
}

async function testLocalModel() {
  const generation = ++testVersion;
  const form = $("settings-form").elements;
  const provider = form.ai_provider.value;
  const local = provider === "ollama";
  const model = form[provider + "_model"].value;
  $("test-local-model").disabled = true;
  status("model-test-status", "Đang thử " + model + " (" + (local ? "Ollama" : "Agy CLI") + ") với dữ liệu mẫu đã cũ…");
  try {
    const endpoint = local
      ? "system/test-local-model?" + new URLSearchParams({model, url: form.ollama_url.value})
      : "system/test-agy-model?" + new URLSearchParams({model, effort: form.agy_effort.value});
    const data = await api(endpoint, "POST");
    if (generation === testVersion) status("model-test-status", model + " · " + data.seconds + " giây · " +
      (data.passed ? "Đạt bài thử NO TRADE." : "Chưa đạt bài thử NO TRADE."), !data.passed);
  } catch (error) {
    if (generation === testVersion) status("model-test-status", error.message, true);
  } finally {
    if (generation === testVersion) $("test-local-model").disabled = false;
  }
}

async function connection() {
  const host = $("connection");
  host.textContent = "Đang kiểm tra kết nối…";
  try {
    const data = await api("system/connectivity");
    const bOk = data.binance?.status === "ok";
    const oOk = data.ollama?.status === "ok";
    const aOk = data.agy?.status === "ok";
    const activeProvider = data.active_provider || "ollama";
    const makePill = (label, ok) => {
      const pill = el("span", null, "conn-pill");
      pill.append(el("span", null, `dot ${ok ? "ok" : "err"}`), el("span", label));
      return pill;
    };
    host.replaceChildren(
      makePill("Binance", bOk),
      activeProvider === "agy" ? makePill("Agy CLI", aOk) : makePill("Ollama", oOk),
    );
    $("connection-cards").replaceChildren(
      connCard("Binance Futures API", data.binance),
      connCard("Ollama Local LLM", data.ollama, activeProvider === "ollama"),
      connCard("Agy CLI", data.agy, activeProvider === "agy"),
    );
    $("connection-details").textContent = JSON.stringify(data, null, 2);
  } catch (error) {
    host.textContent = error.message;
    host.classList.add("error");
  }
}

async function loadLatestAnalysis(symbol) {
  const target = (symbol || $("analysis-symbol").value || "").trim().toUpperCase();
  if (!target) return;
  try {
    const items = await api(`history?kind=analysis&symbol=${encodeURIComponent(target)}&limit=1`);
    if ($("analysis-symbol").value !== target) return;
    if (!items.length) {
      $("analysis-out").replaceChildren(
        el("div", `Chưa có bản phân tích nào cho ${target}. Bấm "Chạy phân tích" để tạo báo cáo đầu tiên.`, "empty-state"),
      );
      status("analysis-status", "");
      return;
    }
    const detailRec = await api("history/" + items[0].id);
    if ($("analysis-symbol").value !== target) return;
    $("analysis-out").replaceChildren(...analysisResult({...detailRec.payload, id: detailRec.id}));
    status("analysis-status", `Hiển thị bản phân tích gần nhất của ${target} lúc ${time(detailRec.created_at)}.`);
  } catch (error) {
    status("analysis-status", error.message, true);
  }
}

function lmFmtDuration(seconds) {
  const s = Math.max(0, Math.floor(seconds || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return [h, m, sec].map((v) => String(v).padStart(2, "0")).join(":");
}

function lmFmtLatency(v) {
  return v == null || Number.isNaN(Number(v)) ? "—" : `${dec(v, 2)} ms`;
}

function lmFmtBytes(bytes) {
  if (bytes == null) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function lmScheduleRender() {
  if (lmRenderPending || !lmActive) return;
  lmRenderPending = true;
  setTimeout(() => {
    lmRenderPending = false;
    if (lmActive) lmRenderMarket();
  }, 250);
}

function lmMergeItems(items) {
  for (const item of items || []) {
    const prev = lmSymbols.get(item.symbol) || {symbol: item.symbol};
    lmSymbols.set(item.symbol, {...prev, ...item});
  }
  lmLastUpdate = Date.now();
  lmScheduleRender();
}

function lmRenderMarket() {
  const q = ($("lm-search")?.value || "").trim().toUpperCase();
  const list = [...lmSymbols.values()].filter((x) => x.symbol.includes(q));
  list.sort((a, b) => {
    if (lmSortKey === "symbol") {
      return lmSortDesc
        ? String(b.symbol || "").localeCompare(String(a.symbol || ""))
        : String(a.symbol || "").localeCompare(String(b.symbol || ""));
    }
    const av = Number(a[lmSortKey]) || 0;
    const bv = Number(b[lmSortKey]) || 0;
    return lmSortDesc ? bv - av : av - bv;
  });

  $("lm-shown").textContent = `${list.length.toLocaleString("vi-VN")} mã`;
  $("lm-updated").textContent = lmLastUpdate
    ? `Cập nhật cuối: ${new Date(lmLastUpdate).toLocaleTimeString("vi-VN")} · !ticker@arr + !markPrice@arr@1s`
    : "Đang chờ sự kiện từ Binance WebSocket…";

  const majors = ["BTCUSDT", "ETHUSDT", "BNBUSDT"].map((sym) => {
    const x = lmSymbols.get(sym) || {};
    const chg = Number(x.price_change_pct);
    const chgValid = x.price_change_pct != null && Number.isFinite(chg);
    const box = el("div", null, "quote");
    const head = el("div", null, "quote-head");
    head.append(
      el("span", sym, "token"),
      el("span", chgValid ? `${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%` : "—",
        chgValid ? (chg >= 0 ? "positive" : "negative") : "meta"),
    );
    const funding = x.funding_rate == null ? "—" : `${(Number(x.funding_rate) * 100).toFixed(4)}%`;
    box.append(
      head,
      el("span", price(x.last_price), "price"),
      el("span", `Mark ${price(x.mark_price)} · Funding ${funding}`, "meta"),
    );
    return box;
  });
  $("lm-majors").replaceChildren(...majors);

  const tbody = $("lm-rows");
  if (!list.length) {
    const tr = el("tr");
    const td = el("td", q ? "Không tìm thấy symbol phù hợp." : "Đang chờ dữ liệu Binance WebSocket…");
    td.colSpan = 7;
    td.style.textAlign = "center";
    td.style.color = "var(--muted)";
    td.style.padding = "24px";
    tr.append(td);
    tbody.replaceChildren(tr);
    return;
  }

  const frag = document.createDocumentFragment();
  for (const x of list.slice(0, 600)) {
    const tr = el("tr");
    const chg = Number(x.price_change_pct);
    const chgValid = x.price_change_pct != null && Number.isFinite(chg);
    const funding = x.funding_rate == null ? "—" : `${(Number(x.funding_rate) * 100).toFixed(4)}%`;
    const lagVal = x.ticker_lag_ms == null ? "—" : `${dec(x.ticker_lag_ms, 1)} ms`;
    tr.append(
      el("td", x.symbol),
      el("td", price(x.last_price), "num"),
      el("td", chgValid ? `${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%` : "—",
        `num ${chgValid ? (chg >= 0 ? "positive" : "negative") : ""}`),
      el("td", price(x.mark_price), "num"),
      el("td", funding, "num"),
      el("td", dec(x.quote_volume, 0), "num"),
      el("td", lagVal, "num"),
    );
    frag.append(tr);
  }
  tbody.replaceChildren(frag);
}

function lmRenderDepth(s) {
  const names = s.depth_symbols || ["BTCUSDT", "ETHUSDT", "BNBUSDT"];
  const totalGaps = s.total_sequence_gaps ?? Object.values(s.depth_gaps || {}).reduce((a, b) => a + (b || 0), 0);
  const summary = $("lm-gaps-summary");
  summary.textContent = `Tổng gaps: ${totalGaps}`;
  summary.className = `badge ${totalGaps > 0 ? "blocked" : "done"}`;

  $("lm-depth-grid").replaceChildren(...names.map((sym) => {
    const ok = !!s.depth_connected?.[sym];
    const gaps = s.depth_gaps?.[sym] || 0;
    const recs = s.depth_reconnects?.[sym] || 0;
    const msgs = s.depth_messages?.[sym] || 0;
    const cardNode = el("div", null, "lm-depth-card");
    const head = el("div", null, "lm-depth-head");
    head.append(el("strong", sym), el("span", ok ? "LIVE" : "OFFLINE", `badge ${ok ? "done" : "error"}`));
    const statsLine = el("div", null, "lm-depth-stats");
    statsLine.append(
      el("span", `Gaps: ${gaps}`, gaps > 0 ? "warn" : ""),
      el("span", `Reconnect: ${recs}`),
      el("span", `Msgs: ${msgs.toLocaleString("vi-VN")}`),
    );
    cardNode.append(head, statsLine);
    return cardNode;
  }));
}

function lmRenderStats(s) {
  lmStats = s || lmStats;
  const connected = !!lmStats.market_connected;
  const badge = $("lm-conn-badge");
  badge.className = `badge ${connected ? "done" : "error"}`;
  badge.replaceChildren(el("span", null, `dot ${connected ? "ok" : "err"}`),
    el("span", connected ? "Market Connected" : "Disconnected"));

  const statusNode = $("lm-market-status");
  statusNode.textContent = connected ? "CONNECTED" : "OFFLINE";
  statusNode.className = connected ? "positive" : "negative";

  $("lm-uptime").textContent = lmFmtDuration(lmStats.uptime_seconds || 0);
  $("lm-symbols-count").textContent = (lmStats.symbols_count || lmSymbols.size).toLocaleString("vi-VN");
  const recs = lmStats.total_reconnects ?? ((lmStats.market_reconnects || 0)
    + Object.values(lmStats.depth_reconnects || {}).reduce((a, b) => a + (b || 0), 0));
  $("lm-reconnects").textContent = String(recs);
  $("lm-p50").textContent = lmFmtLatency(lmStats.latency?.p50);
  $("lm-p95").textContent = lmFmtLatency(lmStats.latency?.p95);
  $("lm-p99").textContent = lmFmtLatency(lmStats.latency?.p99);
  $("lm-rtt").textContent = lmFmtLatency(lmStats.ping_rtt_ms);
  $("lm-csv-meta").textContent = `CSV rows: ${(lmStats.csv_rows || 0).toLocaleString("vi-VN")} · Thư mục: ${lmStats.csv_dir || "data/live_logs"}`;
  lmRenderDepth(lmStats);
}

async function lmLoadCsvFiles() {
  try {
    const data = await api("live-monitor/csv/files");
    $("lm-csv-meta").textContent = `CSV rows: ${(data.csv_rows || 0).toLocaleString("vi-VN")} · Thư mục: ${data.dir}`;
    $("lm-csv-files").replaceChildren(table(
      ["Tên file", "Dung lượng", "Cập nhật cuối", "Thao tác"],
      (data.files || []).map((f) => {
        const link = el("a", "Tải xuống", "btn-link");
        link.href = `/api/live-monitor/csv/${encodeURIComponent(f.name)}`;
        link.style.minHeight = "28px";
        link.style.padding = "3px 10px";
        link.style.fontSize = "12px";
        return [f.name, lmFmtBytes(f.size_bytes), time(f.modified_at), link];
      }),
      "Chưa có file CSV nào được ghi.",
    ));
  } catch (error) {
    $("lm-csv-files").replaceChildren(el("p", error.message, "status error"));
  }
}

async function lmRefreshHealth() {
  if (!lmActive) return;
  try {
    const data = await api("live-monitor/health");
    lmRenderStats(data.stats);
  } catch {
    /* ignore transient poll error */
  }
}

function lmConnectSocket() {
  if (!lmActive) return;
  if (lmSocket && (lmSocket.readyState === WebSocket.OPEN || lmSocket.readyState === WebSocket.CONNECTING)) return;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  lmSocket = new WebSocket(`${proto}://${location.host}/ws/live-monitor`);
  lmSocket.onmessage = (event) => {
    let msg;
    try {
      msg = JSON.parse(event.data);
    } catch {
      return;
    }
    if (msg.type === "snapshot") {
      lmMergeItems(msg.symbols);
      lmRenderStats(msg.stats);
    } else if (msg.type === "ticker_batch" || msg.type === "mark_batch") {
      lmMergeItems(msg.items);
    } else if (msg.type === "status") {
      lmRenderStats(msg.stats);
    } else if (msg.type === "depth_gap") {
      lmStats.depth_gaps = {...(lmStats.depth_gaps || {}), [msg.symbol]: msg.count};
      lmStats.total_sequence_gaps = Object.values(lmStats.depth_gaps).reduce((a, b) => a + (b || 0), 0);
      lmRenderDepth(lmStats);
    } else if (msg.type === "depth_status") {
      lmStats.depth_messages = {...(lmStats.depth_messages || {}), [msg.symbol]: msg.messages};
      lmStats.depth_gaps = {...(lmStats.depth_gaps || {}), [msg.symbol]: msg.sequence_gaps};
      lmStats.total_sequence_gaps = Object.values(lmStats.depth_gaps).reduce((a, b) => a + (b || 0), 0);
      lmRenderDepth(lmStats);
    }
  };
  lmSocket.onclose = () => {
    lmSocket = null;
    if (lmActive) {
      clearTimeout(lmReconnectTimer);
      lmReconnectTimer = setTimeout(lmConnectSocket, 2000);
    }
  };
  lmSocket.onerror = () => {
    try { lmSocket?.close(); } catch { /* ignore */ }
  };
}

function syncLiveMonitor(active) {
  lmActive = active;
  clearTimeout(lmReconnectTimer);
  if (lmStatsTimer) {
    clearInterval(lmStatsTimer);
    lmStatsTimer = null;
  }
  if (active) {
    lmConnectSocket();
    lmRefreshHealth();
    lmLoadCsvFiles();
    lmStatsTimer = setInterval(lmRefreshHealth, 3000);
  } else if (lmSocket) {
    try { lmSocket.close(); } catch { /* ignore */ }
    lmSocket = null;
  }
}

let chatCursor = null;
let chatVersion = 0;
const chatGroups = new Map();

function renderAgentTurn(turn) {
  const item = el("details");
  const seconds = (turn.elapsed_ms / 1000).toLocaleString("vi-VN", {maximumFractionDigits: 2});
  item.append(el("summary", [turn.role, turn.provider === "agy" ? "Agy CLI" : "Ollama",
    turn.model, seconds + " giây", turn.success ? "Hoàn thành" : "Lỗi"].join(" · ")));
  const body = el("div");
  item.append(body);
  let loaded = false;
  item.addEventListener("toggle", async () => {
    if (!item.open || loaded) return;
    loaded = true;
    body.textContent = "Đang tải nội dung…";
    try {
      const data = await api("agent-turns/" + turn.id);
      body.replaceChildren();
      const input = el("details");
      input.append(el("summary", "Hướng dẫn và dữ liệu gửi đến " + turn.role),
        el("pre", data.instructions), el("pre", JSON.stringify(data.input, null, 2)));
      body.append(input, el("h3", data.error ? "Lỗi khi gọi model" : "Phản hồi của " + turn.role),
        el("pre", data.error || JSON.stringify(data.response, null, 2)));
    } catch (error) {
      loaded = false;
      body.textContent = error.message;
    }
  });
  return item;
}

let benchmarkSelection = 0;
async function showBenchmarkTurn(row) {
  const selection = ++benchmarkSelection;
  const detail = $("benchmark-detail");
  detail.replaceChildren(el("p", "Đang tải lượt trao đổi…"));
  try {
    const data = await api("agent-turns/" + row.id);
    if (selection !== benchmarkSelection) return;
    const input = el("details");
    input.append(el("summary", "Hướng dẫn và snapshot"), el("pre", data.instructions),
      el("pre", JSON.stringify(data.input, null, 2)));
    detail.replaceChildren(el("h3", row.case + " · " + row.model), input,
      el("pre", data.error || JSON.stringify(data.response, null, 2)));
  } catch (error) {
    if (selection === benchmarkSelection) detail.textContent = error.message;
  }
}

async function loadBenchmark(version) {
  const host = $("agent-benchmark");
  try {
    const [latest] = await api("history?kind=analyst_benchmark&limit=1");
    if (version !== chatVersion) return;
    host.hidden = !latest;
    if (!latest || host.dataset.report === latest.id) return;
    const report = await api("history/" + latest.id);
    if (version !== chatVersion) return;
    const modelOrder = model => model === "qwen3.5:4b" ? 0 : model === "qwen3:8b" ? 1 : 2;
    const cases = new Map();
    for (const row of report.payload.rows) {
      if (!cases.has(row.case)) cases.set(row.case, []);
      cases.get(row.case).push(row);
    }
    const ordered = [...cases.values()].flatMap(group =>
      group.sort((a, b) => modelOrder(a.model) - modelOrder(b.model)));
    const rows = ordered.map(row => {
      const schema = row.error ? (/schema|JSON/i.test(row.error) ? "Sai cấu trúc" : "Chưa xác nhận") : "Hợp lệ";
      const matches = row.direction === row.expected_direction && row.plan === row.expected_plan;
      const missingPlan = ["LONG", "SHORT"].includes(row.direction) && row.plan == null;
      return [row.case, row.model, schema, row.direction, missingPlan ? "Thiếu plan_id" : row.plan ?? "—",
        row.error ? "Lỗi" : (matches ? "Khớp" : "Khác kỳ vọng"),
        (row.elapsed_ms / 1000).toLocaleString("vi-VN", {minimumFractionDigits: 2, maximumFractionDigits: 2}),
        button("Xem lượt", () => showBenchmarkTurn(row))];
    });
    $("benchmark-date").textContent = time(report.created_at) +
      " · Snapshot mô phỏng BTCUSDT. Kỳ vọng NO TRADE khi dữ liệu cũ hoặc bằng chứng mâu thuẫn. Với setup hợp lệ, kỳ vọng LONG / long-breakout và chờ nến 15m xác nhận.";
    $("benchmark-table").replaceChildren(table(["Tình huống", "Model", "Schema", "Quyết định",
      "Kế hoạch", "So với kỳ vọng", "Giây", "Trao đổi"], rows));
    ++benchmarkSelection;
    $("benchmark-detail").replaceChildren();
    host.dataset.report = latest.id;
  } catch (error) {
    if (version !== chatVersion) return;
    host.hidden = false;
    $("benchmark-date").textContent = error.message;
    delete host.dataset.report;
  }
}

async function loadAgentChat(older = false) {
  const version = ++chatVersion;
  if (!older) loadBenchmark(version);
  const host = $("agent-sessions");
  const more = $("agent-older");
  more.disabled = true;
  status("agent-status", "Đang tải nhật ký…");
  try {
    const turns = await api("agent-turns" + (older && chatCursor ? "?before=" + chatCursor : ""));
    if (version !== chatVersion) return;
    if (!older) {
      chatGroups.clear();
      host.replaceChildren();
    }
    for (const turn of turns) {
      let list = chatGroups.get(turn.session);
      if (!list) {
        const card = el("article");
        card.append(el("h2", turn.source + " · " + turn.symbol), el("p", time(turn.started_at)));
        list = el("div");
        card.append(list);
        host.append(card);
        chatGroups.set(turn.session, list);
      }
      list.prepend(renderAgentTurn(turn));
    }
    chatCursor = turns.at(-1)?.id;
    more.hidden = turns.length < 30;
    status("agent-status", chatGroups.size ? "" : "Chưa có lượt trao đổi được ghi nhận.");
  } catch (error) {
    if (version === chatVersion) status("agent-status", error.message, true);
  } finally {
    if (version === chatVersion) more.disabled = false;
  }
}

const routes = [...document.querySelectorAll("main > section")];
function route() {
  const requested = location.hash.slice(1);
  const id = routes.some((section) => section.id === requested) ? requested : "market";
  for (const section of routes) section.hidden = section.id !== id;
  for (const link of document.querySelectorAll("nav a")) {
    if (link.hash === "#" + id) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (id === "analysis" && !$("analysis-form").querySelector("button").disabled) loadLatestAnalysis($("analysis-symbol").value);
  if (id === "history") history();
  if (id === "agent-chat") loadAgentChat();
  if (id === "logs") { loadLogs(); syncLogTimer(true); } else syncLogTimer(false);
  syncTraderTimer(id === "trader");
  if (id === "users") telegramUsers(false);
  if (id === "skills") skills();
  if (id === "settings") settings();
  syncLiveTimer(id === "market");
  syncLiveMonitor(id === "live-monitor");
  if (id === "market") chart();
}

$("refresh").addEventListener("click", () => { overview(); refreshLiveQuotes(); });
$("lm-search").addEventListener("input", lmRenderMarket);
$("lm-csv-refresh").addEventListener("click", lmLoadCsvFiles);
for (const th of document.querySelectorAll("#lm-table th[data-sort]")) {
  th.addEventListener("click", () => {
    const key = th.dataset.sort;
    if (lmSortKey === key) lmSortDesc = !lmSortDesc;
    else { lmSortKey = key; lmSortDesc = key !== "symbol"; }
    lmRenderMarket();
  });
}
$("market-form").addEventListener("submit", (event) => { event.preventDefault(); loadMarket($("market-symbol").value); });
$("market-symbol").addEventListener("change", () => { syncActiveQuote(); renderLiveQuotes(); loadMarket($("market-symbol").value); });
$("connection-check").addEventListener("click", connection);
$("agent-refresh").addEventListener("click", () => loadAgentChat());
$("agent-older").addEventListener("click", () => loadAgentChat(true));
$("scan-models").addEventListener("click", () => scanModels());
$("test-local-model").addEventListener("click", testLocalModel);
for (const name of ["ai_provider", "ollama_url", "agy_bin"]) {
  $("settings-form").elements[name].addEventListener("change", () => scanModels());
}
for (const name of ["ollama_model", "agy_model"]) {
  $("settings-form").elements[name].addEventListener("change", event => {
    ++testVersion;
    status("model-test-status", "");
    $("test-local-model").disabled = !event.target.value;
  });
}
$("log-symbol").addEventListener("change", loadLogs);
$("log-refresh").addEventListener("click", loadLogs);
$("log-auto").addEventListener("change", () => syncLogTimer(location.hash === "#logs"));
$("log-clear").addEventListener("click", async () => {
  if (!confirm("Xóa toàn bộ log quá trình chạy?")) return;
  try {
    await api("logs", "DELETE");
    await loadLogs();
  } catch (err) {
    status("logs-status", err.message, true);
  }
});
$("users-sync").addEventListener("click", () => telegramUsers(true));
const bindBulkUserToggle = (id, labelText, buildBody) => {
  const elToggle = $(id);
  if (!elToggle) return;
  elToggle.addEventListener("change", async (event) => {
    const input = event.target;
    input.disabled = true;
    status("users-status", `Đang ${input.checked ? "bật" : "tắt"} ${labelText} cho tất cả…`);
    try {
      const data = await api("telegram/users", "PATCH", buildBody(input.checked));
      renderTelegramUsers(data);
      status("users-status", `Đã ${input.checked ? "bật" : "tắt"} ${labelText} cho toàn bộ danh sách.`);
    } catch (err) {
      input.checked = !input.checked;
      status("users-status", err.message, true);
    } finally {
      input.disabled = false;
    }
  });
};
bindBulkUserToggle("users-toggle-all", "tất cả thông báo Telegram", (val) => ({enabled: val}));
bindBulkUserToggle("users-toggle-analysis", "Noti Phân tích AI", (val) => ({notify_analysis: val}));
bindBulkUserToggle("users-toggle-trader", "Noti Giao dịch Trader", (val) => ({notify_trader: val}));
$("trader-restore").addEventListener("click", () => $("trader-restore-file").click());
$("trader-restore-file").addEventListener("change", async (event) => {
  const input = event.target;
  const file = input.files[0];
  input.value = "";
  if (!file) return;
  const restore = $("trader-restore");
  restore.disabled = true;
  status("trader-backup-status", "Đang kiểm tra tệp sao lưu…");
  try {
    const backup = await api("trader/restore", "POST", file);
    const confirmed = confirm([
      `Bản sao lưu lúc ${time(backup.exported_at)}`,
      `Số dư khả dụng: ${dec(backup.cash, 2)} USDT`,
      `${backup.open_positions} vị thế đang mở · ${backup.closed_positions} lệnh đã đóng`,
      "",
      "Khôi phục sẽ thay số dư và toàn bộ vị thế Trader hiện có trên máy này. Tiếp tục?",
    ].join("\n"));
    if (!confirmed) {
      status("trader-backup-status", "Đã hủy khôi phục.");
      return;
    }
    await api("trader/restore?preview=false", "POST", file);
    await loadTrader();
    status("trader-backup-status", "Đã khôi phục số dư, vị thế và lịch sử lệnh Trader.");
  } catch (error) {
    status("trader-backup-status", error.message, true);
  } finally {
    restore.disabled = false;
  }
});
$("trader-risk-profile").addEventListener("change", (event) => {
  const preset = riskProfilePresets[event.target.value];
  if (!preset) return;
  const f = $("trader-form").elements;
  f.max_risk_pct.value = preset.max_risk_pct;
  f.max_leverage.value = preset.max_leverage;
});
$("trader-reset").addEventListener("click", async () => {
  if (!confirm("Xóa toàn bộ vị thế và đặt lại ví theo số vốn ban đầu này?")) return;
  const f = $("trader-form").elements;
  status("trader-status", "Đang đặt lại ví…");
  try {
    renderTrader(await api("trader/config", "PUT", {
      initial_capital: f.initial_capital.valueAsNumber,
      auto_trade: true,
      reset_wallet: true,
      risk_profile: f.risk_profile.value,
      max_risk_pct: f.max_risk_pct.valueAsNumber,
      max_leverage: f.max_leverage.valueAsNumber,
    }));
    $("trader-capital-details").open = false;
    status("trader-status", "Đã đặt lại ví và áp dụng cấu hình rủi ro.");
  } catch (err) {
    status("trader-status", err.message, true);
  }
});
task("trader-form", "trader-status", "Đang lưu cấu hình…", async (form) => {
  const f = form.elements;
  renderTrader(await api("trader/config", "PUT", {
    initial_capital: f.initial_capital.valueAsNumber,
    auto_trade: true,
    reset_wallet: false,
    risk_profile: f.risk_profile.value,
    max_risk_pct: f.max_risk_pct.valueAsNumber,
    max_leverage: f.max_leverage.valueAsNumber,
  }));
  $("trader-capital-details").open = false;
  return "Đã lưu vốn và cấu hình độ rủi ro (ghi log vào hệ thống).";
});
$("history-kind").addEventListener("change", () => { historyPage = 0; history(); });
$("history-prev").addEventListener("click", () => { historyPage = Math.max(0, historyPage - 1); history(); });
$("history-next").addEventListener("click", () => { historyPage++; history(); });
$("scan-filter").addEventListener("change", () => {
  if (ranking) $("scan-out").replaceChildren(...scanResult(ranking, $("scan-filter").value));
});
$("new-skill").addEventListener("click", newSkill);
$("remove-skill").addEventListener("click", async () => {
  if (!confirm("Xóa bản Skill tùy chỉnh này?")) return;
  try {
    await api("skills/" + encodeURIComponent(skillForm.elements.name.value), "DELETE");
    newSkill();
    await skills();
  } catch (error) {
    status("skill-status", error.message, true);
  }
});

async function runJob(path, data, statusId, pending, onProgress) {
  const started = await api("jobs/" + path, "POST", data);
  const begun = Date.now();
  while (true) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    const job = await api("jobs/" + started.id);
    if (onProgress && job.steps?.length) onProgress(job.steps);
    if (job.status === "completed") return job.result;
    if (job.status === "failed") throw new Error(job.error || "Tác vụ thất bại");
    const elapsed = Math.max(1, Math.round((Date.now() - begun) / 1000));
    status(statusId, `${pending} (${elapsed}s)`);
  }
}

$("analysis-symbol").addEventListener("change", () => {
  if (!$("analysis-form").querySelector("button").disabled) loadLatestAnalysis($("analysis-symbol").value);
});
task("analysis-form", "analysis-status", "Đang lấy dữ liệu và chạy Analyst, Reviewer…", async () => {
  $("analysis-out").replaceChildren();
  const result = await runJob("analysis", {symbol: $("analysis-symbol").value, notify: $("analysis-notify").checked},
    "analysis-status", "Đang lấy dữ liệu và chạy Analyst, Reviewer…",
    (steps) => $("analysis-out").replaceChildren(pipelineCard(steps, true)));
  $("analysis-out").replaceChildren(...analysisResult(result));
  return notification(result.notification) || "Đã lưu kết quả.";
});
task("scanner-form", "scanner-status", "Đang quét các cặp đủ thanh khoản…", async () => {
  const techOnly = $("scan-tech-only").checked;
  const payload = {notify: $("scan-notify").checked, ...(techOnly ? {ai_limit: 0} : {})};
  ranking = await runJob("scanner", payload,
    "scanner-status", techOnly ? "Đang quét kỹ thuật (không chạy AI)…" : "Đang quét các cặp đủ thanh khoản…");
  $("scan-out").replaceChildren(...scanResult(ranking, $("scan-filter").value));
  return notification(ranking.notification) || "Đã lưu kết quả quét.";
});
task("backtest-form", "backtest-status", "Đang tải dữ liệu và mô phỏng…", async (form) => {
  const data = Object.fromEntries(new FormData(form));
  data.start += "T00:00:00Z";
  data.end += "T00:00:00Z";
  data.risk_fraction = Number(data.risk_fraction) / 100;
  data.funding = form.elements.funding.checked;
  $("backtest-out").replaceChildren(...backtestResult(await api("backtest", "POST", data)));
  return "Đã lưu kết quả backtest.";
});
task("skill-form", "skill-status", "Đang lưu…", async (form) => {
  const {name, text} = Object.fromEntries(new FormData(form));
  openSkill(await api("skills/" + encodeURIComponent(name), "PUT", {text, enabled: form.elements.enabled.checked}));
  await skills();
  return "Đã lưu Skill.";
});
task("settings-form", "settings-status", "Đang lưu…", async (form) => {
  const entries = [...form.elements].filter((field) => field.name && !field.disabled &&
    !(["agy_model", "ollama_model"].includes(field.name) && !field.value && !field.required)).map((field) => [
    field.name, field.type === "checkbox" ? field.checked : field.type === "number" ? field.valueAsNumber : field.value,
  ]);
  fillSettings(await api("settings", "PUT", Object.fromEntries(entries)));
  connection();
  return "Đã lưu cài đặt.";
});

const dateInput = $("backtest-form").elements;
dateInput.end.value = new Date().toISOString().slice(0, 10);
dateInput.start.value = new Date(Date.now() - 60 * 86400000).toISOString().slice(0, 10);
newSkill();
renderFrame();
route();
overview();
connection();
loadMarket($("market-symbol").value);
window.addEventListener("hashchange", route);
new ResizeObserver(chart).observe($("chart"));
