"use strict";
// Decision card, deterministic pipeline trace, Strategy Replay backtest & history.

function priceLadder(result, expired) {
  const d = result.decision;
  if (d.entry == null || d.stop == null || d.target == null) return null;
  const entry = Number(d.entry);
  const stop = Number(d.stop);
  const target = Number(d.target);
  const minP = Math.min(stop, entry, target);
  const maxP = Math.max(stop, entry, target);
  const span = maxP - minP;
  if (!Number.isFinite(span) || span <= 0) return null;

  const isShort = d.direction === "SHORT";
  const riskPct = Math.abs(entry - stop) / span * 100;
  const rewardPct = Math.abs(target - entry) / span * 100;

  const wrap = el("div", null, "price-ladder");
  const head = el("div", null, "price-ladder-head");
  const liveMark = liveQuotes.get(result.symbol)?.mark_price;
  head.append(
    el("span", "Thước kế hoạch Entry / SL / TP"),
    el("span", liveMark != null ? `Mark live: ${price(liveMark)}` : `R/R ${dec(d.risk_reward, 2)}`),
  );

  const bar = el("div", null, `price-ladder-bar${isShort ? " ladder-bar-short" : ""}`);
  const riskSeg = el("div", null, "ladder-risk");
  riskSeg.style.width = `${riskPct.toFixed(2)}%`;
  const rewardSeg = el("div", null, "ladder-reward");
  rewardSeg.style.width = `${rewardPct.toFixed(2)}%`;
  if (isShort) bar.append(rewardSeg, riskSeg);
  else bar.append(riskSeg, rewardSeg);

  if (liveMark != null && !expired) {
    const pos = Math.max(0, Math.min(100, (Number(liveMark) - minP) / span * 100));
    const marker = el("div", null, "ladder-marker");
    marker.style.left = `${pos.toFixed(2)}%`;
    marker.title = `Mark live: ${price(liveMark)}`;
    bar.append(marker);
  }

  const labels = el("div", null, "price-ladder-labels");
  if (isShort) {
    labels.append(
      el("span", `TP ${price(target)}`),
      el("strong", `Entry ${price(entry)}`),
      el("span", `SL ${price(stop)}`),
    );
  } else {
    labels.append(
      el("span", `SL ${price(stop)}`),
      el("strong", `Entry ${price(entry)}`),
      el("span", `TP ${price(target)}`),
    );
  }
  wrap.append(head, bar, labels);
  return wrap;
}

function decisionCard(result) {
  const d = result.decision;
  const box = el("article");
  const expired = d.direction !== "NO TRADE" && d.expires_at != null && Date.now() >= d.expires_at;
  const head = el("div", null, "decision-head");
  const titleWrap = el("div", null, "decision-title");
  titleWrap.append(
    el("h2", result.symbol),
    el("span", d.direction, `badge lg ${expired ? "" : dirBadgeCls(d.direction)}`),
  );
  if (expired) titleWrap.append(el("span", "Đã hết hạn", "badge blocked lg"));
  if (d.confidence) titleWrap.append(el("span", `Độ tin cậy: ${d.confidence}`, "badge"));
  const modeBadge = result.decision_mode === "ai_agent"
    ? ["AI Agent", "done"]
    : result.decision_mode === "deterministic_fallback"
      ? ["Fallback Deterministic", "blocked"]
      : ["Deterministic", "done"];
  titleWrap.append(el("span", modeBadge[0], `badge ${modeBadge[1]}`));
  if (result.model && result.model !== "Deterministic Core") {
    titleWrap.append(el("span", result.model, "badge"));
  }
  if (result.regime?.regime) titleWrap.append(el("span", result.regime.regime, "badge"));
  head.append(titleWrap, el("span", time(result.snapshot?.as_of ?? result.started_at), "step-meta"));
  box.append(head);

  if (result.ai_fallback_reason) {
    box.append(el("div", `AI Agent lỗi nên đã fallback sang Deterministic: ${result.ai_fallback_reason}`, "notice-strip"));
  }
  if (expired) {
    box.append(el("div", `Tín hiệu đã hết hiệu lực lúc ${time(d.expires_at)} — chỉ dùng để tham khảo lịch sử.`, "notice-strip"));
  }

  if (d.direction === "NO TRADE") {
    const rows = [
      ["Vấn đề còn lại", d.unresolved_issues?.join(" · ") || "Chưa đạt điều kiện vào lệnh"],
      ...(d.entry_condition ? [["Điều kiện kích hoạt", d.entry_condition]] : []),
      ...(d.invalidation ? [["Vô hiệu hóa", d.invalidation]] : []),
    ];
    box.append(definitions(rows));
    return box;
  }

  const metrics = el("div", null, "metrics grid-4 flat-strip");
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
  box.append(metrics);
  const ladder = priceLadder(result, expired);
  if (ladder) box.append(ladder);
  box.append(definitions([
    ["Kích hoạt", d.entry_condition],
    ["Vô hiệu hóa", d.invalidation],
    ["Logic Stop / Target", [d.stop_logic, d.target_logic].filter(Boolean).join(" · ") || "—"],
    ["Hết hạn", time(d.expires_at)],
    ...(d.unresolved_issues?.length ? [["Lưu ý", d.unresolved_issues.join(" · ")]] : []),
  ]));
  return box;
}

const stepKindLabels = {data: "Dữ liệu", filter: "Lọc", gate: "Gate", ai: "AI Agent"};
const stepStatusLabels = {running: "Đang chạy…", done: "Hoàn tất", blocked: "Đứng ngoài", error: "Lỗi"};

function fallbackTrace(result) {
  const steps = [];
  if (result.snapshot) {
    const close = result.snapshot.timeframes?.["15m"]?.indicators?.close;
    steps.push({id: "market", title: "Thu thập dữ liệu Binance (1D, 4H, 1H, 15m & Futures)", kind: "data",
      status: "done", summary: `Đã xác minh 4 khung thời gian · Giá đóng 15m: ${num(close)}`});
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
    box.dataset.state = step.status;
    const head = el("div", null, "step-head");
    const title = el("div", null, "step-title");
    title.append(
      el("span", `${idx + 1}.`, "step-num"),
      el("span", stepKindLabels[step.kind] || step.kind, `badge ${step.kind || ""}`),
      el("span", step.title),
    );
    const meta = el("div", null, "step-meta");
    if (step.duration_ms != null) meta.append(el("span", `${dec(step.duration_ms / 1000, 1)}s`));
    meta.append(el("span", stepStatusLabels[step.status] || step.status, `badge ${step.status || ""}`));
    head.append(title, meta);
    box.append(head);
    if (step.summary) box.append(el("p", step.summary, "step-body"));
    wrap.append(box);
  });
  return wrap;
}

function pipelineCard(steps, expanded = false) {
  if (expanded) return card("Tiến trình Pipeline", pipelineList(steps));
  const wrap = el("details");
  wrap.append(el("summary", `Xem chi tiết Pipeline (${steps.length} bước)`), pipelineList(steps));
  return card("Luồng xử lý Deterministic", wrap);
}

const methodTitles = {
  trend: "Xu hướng đa khung",
  momentum: "Động lượng và khối lượng",
  structure: "Cấu trúc giá",
  regime: "Trạng thái thị trường",
  futures: "Dữ liệu Futures",
  plans: "Lập và lọc kịch bản",
  ai: "AI Agent (Phân tích & Phản biện)",
  decision: "Quyết định cuối cùng",
};
const methodLabels = {
  waiting: "Đang chờ", running: "Đang chạy", done: "Có kết quả",
  unavailable: "Thiếu dữ liệu", skipped: "Bỏ qua", error: "Lỗi", offline: "Mất kết nối",
};

function methodStates(trace) {
  return Object.fromEntries((trace || []).filter(item => item.kind === "method")
    .map(item => [item.id.slice(7), {state: item.status, output: item.summary}]));
}

function setMethodState(item, state) {
  if (item.dataset.state === state) return;
  item.dataset.state = state;
  let badge = item.querySelector(".method-state");
  if (!badge) {
    badge = el("span", "", "method-state");
    item.querySelector("h3").append(badge);
  }
  badge.textContent = methodLabels[state];
}

function liveMethods(host, states, fallback = "waiting") {
  let list = host.querySelector(".live-methods");
  if (!list) {
    list = el("ol", null, "method-list live-methods");
    for (const [key, title] of Object.entries(methodTitles)) {
      const item = el("li");
      item.dataset.method = key;
      item.append(el("h3", title), el("div", "", "method-output"));
      list.append(item);
    }
    host.replaceChildren(list);
  }
  for (const item of list.children) {
    const progress = states[item.dataset.method];
    setMethodState(item, progress?.state || fallback);
    const output = item.querySelector(".method-output");
    if (output.textContent !== (progress?.output || "")) output.textContent = progress?.output || "";
  }
}

function manualMethodProgress(steps) {
  liveMethods($("analysis-out"), methodStates(steps));
}

function analysisMethods(result) {
  const frames = result.snapshot?.timeframes;
  const decision = result.decision || {};
  const steps = el("ol", null, "method-list");
  const states = methodStates(result.trace);
  function step(key, purpose, output) {
    const item = el("li");
    item.dataset.method = key;
    item.append(el("h3", methodTitles[key]), el("p", purpose, "panel-note"), el("div", output, "method-output"));
    const fallback = key === "decision" ? (decision.direction ? "done" : "skipped") : (!frames ? "skipped" : "done");
    setMethodState(item, states[key]?.state || (Object.keys(states).length ? "skipped" : fallback));
    steps.append(item);
    return item;
  }
  if (frames) {
    const micro = frames["15m"] || {};
    const indicators = micro.indicators || {};
    const structure = micro.structure || {};
    const event = structure.events?.at(-1);
    const futures = result.snapshot.futures || {};
    const metrics = result.regime?.metrics || {};
    const frameRows = ["1d", "4h", "1h", "15m"].filter(tf => frames[tf]).map(tf => {
      const i = frames[tf].indicators || {};
      return [tf.toUpperCase(), price(i.ema20), price(i.ema50), price(i.ema200), trend(i.trend) || "—"];
    });
    step("trend", "So sánh EMA20, EMA50 và EMA200 trên từng khung để xác định hướng giá.", "")
      .append(table(["Khung", "EMA20", "EMA50", "EMA200", "Xu hướng"], frameRows));
    step("momentum", "RSI 15m giúp lọc Pullback mua đuổi hoặc bán đuổi. MACD và khối lượng bổ sung bối cảnh.",
      `RSI14 ${dec(indicators.rsi14, 1)} · MACD histogram ${num(indicators.macd_histogram)} · Khối lượng / trung bình 20 nến ${dec(indicators.volume_ratio)}×`);
    step("structure", "Dùng đỉnh, đáy và vùng hỗ trợ, kháng cự để xác định mức giá cho kịch bản vào lệnh.",
      `15m · Hỗ trợ ${price(indicators.support)} · Kháng cự ${price(indicators.resistance)} · Cấu trúc ${trend(structure.bias) || "—"} · Sự kiện gần nhất: ${event ? event.kind + " tại " + price(event.price) : "chưa ghi nhận"}`);
    step("regime", "ADX đo sức mạnh xu hướng. ATR và độ rộng Bollinger giúp nhận diện biến động để lọc kịch bản và điều chỉnh rủi ro.",
      `ADX 1H ${dec(metrics.adx_1h)} · ATR 1H / giá ${num(metrics.atr_pct_1h)}% · Phân vị độ rộng Bollinger ${num(metrics.bb_percentile_1h)} · ${result.regime?.regime || "Chưa xác định"} · Hệ số rủi ro ${num(result.regime?.risk_multiplier)}×`);
    step("futures", "Kiểm tra phí funding và quan sát thay đổi vị thế mở, lực mua chủ động cùng độ lệch sổ lệnh.",
      `Funding ${pct(futures.funding?.rate, 4)} · OI 15m ${pct(futures.oi_context?.oi_change)} · Mua chủ động ${pct(futures.taker?.buy_share, 1)} · Lệch sổ lệnh ${pct(futures.order_book?.imbalance, 1)}`);
    const plans = Object.entries(result.plans || {});
    const shortlist = step("plans", "Đối chiếu Pullback, Retest hoặc Breakout với trạng thái thị trường và tỷ lệ lợi nhuận/rủi ro.",
      `R/R cấu hình ≥ ${num(result.policy?.min_rr)} · ${plans.length} kịch bản sau lọc trạng thái và phong cách.`);
    if (plans.length) shortlist.append(table(["Kịch bản", "Vào", "SL", "TP", "R/R"], plans.map(([name, p]) =>
      [name, price(p.entry), price(p.stop), price(p.target), dec(p.risk_reward)])));
    const aiOut = result.decision_mode === "ai_agent"
      ? `${decision.ai_verdict || "—"} · ${decision.ai_thesis || "Đã hoàn tất phân tích & phản biện"}`
      : result.ai_fallback_reason
        ? `Fallback Deterministic: ${result.ai_fallback_reason}`
        : (states.ai?.output || "AI Agent đang tắt hoặc chưa áp dụng.");
    step("ai", "AI Analyst chọn kịch bản hợp lệ; AI Critic phản biện rủi ro trước khi khóa lệnh.", aiOut);
  } else {
    for (const key of Object.keys(methodTitles).slice(0, -1)) step(key, "", states[key]?.output || "");
  }
  const reasons = decision.unresolved_issues?.join(" · ");
  const end = step("decision", "Bộ quy tắc Deterministic kiểm tra kế hoạch đủ điều kiện.",
    reasons || decision.plan_id || result.summary || "Chưa có giải thích.");
  end.querySelector("h3").append(" ", el("span", decision.direction || "Chưa có", "badge " + dirBadgeCls(decision.direction)));
  if (decision.selector_notes?.length) end.append(el("p", decision.selector_notes.join(" · "), "panel-note"));
  return steps;
}

const methodRecords = new Map();
let methodRequest = 0;
let displayedMethodId = "";
let pendingMethodKey = "";
async function showMethods(symbol, id) {
  const key = symbol + "/" + (id || "latest");
  if (pendingMethodKey === key) return;
  pendingMethodKey = key;
  const request = ++methodRequest;
  const host = $("method-results");
  try {
    if (!id) {
      const [latest] = await api("history?kind=analysis&limit=1&symbol=" + encodeURIComponent(symbol));
      id = latest?.id;
    }
    if (request !== methodRequest) return;
    if (!id) {
      $("method-record").textContent = symbol + " · Chưa có bản phân tích.";
      host.replaceChildren();
      displayedMethodId = "";
      return;
    }
    if (displayedMethodId === id) return;
    host.replaceChildren();
    $("method-record").textContent = symbol + " · Đang tải kết quả…";
    const record = await api("history/" + encodeURIComponent(id));
    if (request !== methodRequest) return;
    host.replaceChildren(analysisMethods(record.payload));
    displayedMethodId = id;
    methodRecords.set(symbol, id);
    $("method-record").textContent = symbol + " · Bản phân tích hoàn tất lúc " + time(record.created_at);
  } catch (error) {
    if (request !== methodRequest) return;
    displayedMethodId = "";
    host.replaceChildren();
    $("method-record").textContent = symbol + " · " + error.message;
  } finally {
    if (request === methodRequest) pendingMethodKey = "";
  }
}

function aiCouncilCard(result) {
  const attempts = result.attempts || [];
  if (!attempts.length) return null;
  const wrap = el("div", null, "pipeline");
  attempts.forEach((item) => {
    const a = item.analyst || {};
    const r = item.reviewer || {};
    const box = el("div", null, "step");
    const head = el("div", null, "step-head");
    const title = el("div", null, "step-title");
    title.append(
      el("span", `Vòng ${item.attempt}`, "step-num"),
      el("span", a.plan_id || a.direction || "NO TRADE", `badge ${dirBadgeCls(a.direction)}`),
      el("span", r.verdict || "—", `badge ${r.verdict === "ACCEPT" ? "done" : r.verdict === "REJECT" ? "error" : "blocked"}`),
    );
    head.append(title, el("span", a.confidence ? `Tin cậy: ${a.confidence}` : "", "step-meta"));
    box.append(head);
    box.append(definitions([
      ["Luận điểm Analyst", a.thesis || "—"],
      ["Phản biện Analyst", a.counter_thesis || "—"],
      ["Bằng chứng trích dẫn", (a.supporting_evidence || []).join(", ") || "—"],
      ["Phản biện Critic", r.counter_thesis || "—"],
      ...((r.blocking_issues || []).length ? [["Lỗi chặn (Blocking)", r.blocking_issues.join(" · ")]] : []),
      ...((r.non_blocking_issues || []).length ? [["Lưu ý thêm", r.non_blocking_issues.join(" · ")]] : []),
      ...((item.gate_violations || []).length ? [["Hard Gate chặn", item.gate_violations.join(" · ")]] : []),
    ]));
    wrap.append(box);
  });
  return card(`Hội đồng AI Agent (${result.model || "AI"})`, wrap);
}

function analysisResult(result) {
  const steps = result.trace?.length ? result.trace : fallbackTrace(result);
  const nodes = [decisionCard(result)];
  const aiCard = aiCouncilCard(result);
  if (aiCard) nodes.push(aiCard);
  nodes.push(card("Các phương pháp phân tích", analysisMethods(result)));
  const execution = executionLabel(result.execution);
  if (execution) nodes.push(card("Thực thi Bot", el("p", execution)));
  if (result.summary) {
    nodes.push(card("Tóm tắt quyết định", el("p", result.summary)));
  }
  if (result.snapshot) {
    const frames = Object.entries(result.snapshot.timeframes);
    nodes.push(card("Đa khung thời gian", table(
      ["Khung", "Xu hướng", "Cấu trúc", {label: "RSI", cls: "num"}, {label: "ATR", cls: "num"}, {label: "Volume", cls: "num"}, "Nến đóng"],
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
  const archive = [el("p", `${result.model || "Deterministic Core"} · ${result.prompt_version || ""}`)];
  if (result.snapshot) {
    const f = result.snapshot.futures || {};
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
  nodes.push(card("Hồ sơ & Dữ liệu gốc", ...archive));
  return nodes;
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
    const kpi = el("div", null, "metrics grid-4 flat-strip");
    for (const [label, value, cls] of [
      ["Lợi suất", pct(m.total_return, 2), signedCls(m.total_return)],
      ["Drawdown", pct(m.max_drawdown, 2), m.max_drawdown ? "negative" : ""],
      ["Tỷ lệ thắng", pct(m.win_rate, 2)],
      ["Profit factor", dec(m.profit_factor, 2)],
      ["Expectancy (R)", signedDec(m.average_r, 3, "R"), signedCls(m.average_r)],
      ["Sharpe", dec(m.sharpe, 2)],
      ["Số lệnh", m.count],
      ["Phí · Funding", `${dec(m.fees, 2)} · ${signedDec(m.funding, 2)}`],
    ]) {
      const box = el("div", null, "metric");
      box.append(el("span", label), el("strong", value, cls || ""));
      kpi.append(box);
    }
    const extra = [];
    const regimeEntries = Object.entries(m.by_regime || {});
    if (regimeEntries.length) {
      extra.push(table(
        ["Regime", "Lệnh", "Win Rate", "Exp (R)", "Net (USDT)"],
        regimeEntries.map(([r, v]) => [r, v.count, pct(v.win_rate, 1), signedDec(v.expectancy_r, 3, "R"), signedDec(v.net, 2)]),
      ));
    }
    panels.push(card(title, kpi, plot, ...extra, detail(`Nhật ký lệnh (${pass.trades?.length || 0})`, pass.trades)));
  }
  const df = result.robustness?.double_friction;
  panels.push(card(
    "Kiểm tra độ bền (OOS 2x Chi phí)",
    el("p", `Mốc tách mẫu: ${time(result.split_at)}`),
    df ? definitions([
      ["OOS 2x Chi phí · Lợi suất", pct(df.total_return, 2)],
      ["OOS 2x Chi phí · Expectancy", signedDec(df.average_r, 3, "R")],
      ["OOS 2x Chi phí · Drawdown", pct(df.max_drawdown, 2)],
    ]) : null,
    detail("Giả định mô phỏng", result.assumptions),
  ));
  return panels;
}

async function history() {
  const page = historyPage;
  const kind = $("history-kind").value;
  const pageInfo = $("history-page-info");
  if (pageInfo) pageInfo.textContent = `Trang ${page + 1}`;
  try {
    const data = await api(`history?kind=${kind}&offset=${page * 20}`);
    if (page !== historyPage || kind !== $("history-kind").value) return;
    $("history-prev").disabled = page === 0;
    $("history-next").disabled = data.length < 20;
    $("history-out").replaceChildren(table(
      ["Thời gian", "Symbol", "Quyết định", {label: "Bản ghi", cls: "col-actions"}, {label: "So sánh", cls: "col-actions"}],
      data.map((record) => {
        const selected = comparison.some((entry) => entry.id === record.id);
        return [
          time(record.created_at),
          record.symbol || "—",
          record.decision ? el("span", record.decision, `badge ${dirBadgeCls(record.decision)}`) : "—",
          button("Mở", () => openRecord(record.id, kind)),
          kind === "analysis" ? button(selected ? "Bỏ" : "So sánh", () => compareRecord(record.id)) : "—",
        ];
      }),
      "Chưa có bản ghi nào.",
    ));
    status("history-status", "");
  } catch (error) {
    status("history-status", error.message, true, history);
  }
}

function closeCompare() {
  clearBacktestObservers();
  comparison = [];
  $("compare").replaceChildren();
  $("compare-actions").hidden = true;
  if (location.hash === "#history") history();
}

function recordLink(label, id) {
  if (!id) return label;
  const link = el("a", label);
  link.href = "#record/" + encodeURIComponent(id);
  link.title = "Xem tín hiệu gốc";
  return link;
}

function closeReasonLabel(reason) {
  return {
    OPPOSITE_SIGNAL: "Đảo chiều 15m",
    REGIME_DISLOCATED: "Regime DISLOCATED",
    KILL_SWITCH: "Kill Switch",
    EXCHANGE_SYNC: "Đồng bộ sàn",
    MANUAL: "Thủ công",
  }[reason] || reason || "—";
}

function executionLabel(check) {
  if (check?.status === "CLOSED") return `Đã đóng ${closeReasonLabel(check.close_reason)} · Giá thoát ${price(check.exit_price)}`;
  if (check?.status === "OPEN") return `Đã khớp tại ${price(check.entry)}`;
  if (check?.reason) {
    if (check.reason.startsWith("Đã dùng để đóng")) return check.reason;
    return (check.terminal ? "Đã chặn · " : "Chưa khớp · ") + check.reason;
  }
  return "";
}

function openRecord(id, kind = "analysis") {
  const prefix = {backtest: "backtest-record", alert: "alert-record"}[kind] || "record";
  location.hash = prefix + "/" + encodeURIComponent(id);
}

async function showRecord(id) {
  const hash = location.hash;
  try {
    const record = await api("history/" + id);
    if (location.hash !== hash) return;
    const result = {...record.payload, execution: record.execution, id};
    clearBacktestObservers();
    $("compare").className = "";
    $("compare").replaceChildren(...(
      record.kind === "analysis" ? analysisResult(result) : record.kind === "backtest" ? backtestResult(result) :
        [card("Thông báo", detail("Bản ghi", result))]
    ));
    $("compare-title").textContent = `Chi tiết bản ghi ${record.symbol || ""} · ${time(record.created_at)}`;
    $("compare-actions").hidden = false;
    $("compare").scrollIntoView({block: "start"});
  } catch (error) {
    status("history-status", error.message, true);
  }
}

async function compareRecord(id) {
  try {
    clearBacktestObservers();
    if (comparison.some((entry) => entry.id === id)) {
      comparison = comparison.filter((entry) => entry.id === id);
    } else {
      const record = await api("history/" + id);
      comparison = [...comparison.filter((entry) => entry.id !== id), record].slice(-2);
    }
    $("compare").className = "pair";
    $("compare").replaceChildren(...comparison.map(({payload}) => decisionCard(payload)));
    $("compare-actions").hidden = comparison.length === 0;
    $("compare-title").textContent = `Đang so sánh ${comparison.length}/2 bản phân tích`;
    history();
  } catch (error) {
    status("history-status", error.message, true);
  }
}
