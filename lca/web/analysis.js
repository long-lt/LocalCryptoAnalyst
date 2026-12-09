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
  if ($("analysis-out") && !document.hidden) {
    liveMethods($("analysis-out"), methodStates(steps));
  }
  if (typeof updateLivePipelineFromManualJob === "function") {
    updateLivePipelineFromManualJob(steps);
  }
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

const REPLAY_EXIT_REASON_LABELS = {
  take_profit: "Take Profit",
  stop_loss: "Stop Loss",
  breakeven: "Breakeven",
  timeout: "Hết thời gian",
};

function replayFmtReason(reason) {
  if (!reason) return "—";
  return REPLAY_EXIT_REASON_LABELS[reason] || String(reason);
}

function replayNumOrNull(value) {
  if (value == null || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function replaySafePass(sample) {
  return {
    trades: Array.isArray(sample?.trades) ? sample.trades : [],
    equity_curve: Array.isArray(sample?.equity_curve) ? sample.equity_curve : [],
    metrics: sample?.metrics && typeof sample.metrics === "object" ? sample.metrics : {},
  };
}

function replayDrawdownInfo(dd) {
  const n = replayNumOrNull(dd);
  if (n == null) return {text: "—", cls: ""};
  if (n > 0) return {text: "-" + pct(n, 2), cls: "negative"};
  return {text: pct(0, 2), cls: ""};
}

function replayMetricText(count, value, formatter) {
  const n = replayNumOrNull(value);
  if (count === 0 || n == null) return "—";
  return formatter(n);
}

function replaySortGroupEntries(obj) {
  if (!obj || typeof obj !== "object") return [];
  return Object.entries(obj).sort((a, b) => (Number(b[1]?.count) || 0) - (Number(a[1]?.count) || 0));
}

function replayCurveWindowRange(curve) {
  if (!curve.length) return "Chưa có dữ liệu điểm vốn";
  const first = curve[0]?.at;
  const last = curve[curve.length - 1]?.at;
  if (first == null || last == null) return "—";
  return `${shortTime(first)} → ${shortTime(last)}`;
}

function drawReplayEquityCurve(canvas, points, options = {}) {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const ratio = (typeof devicePixelRatio !== "undefined" ? devicePixelRatio : 1) || 1;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.scale(ratio, ratio);

  if (!Array.isArray(points) || !points.length) {
    return;
  }

  const colors = themeTokens();
  const values = points.map((p) => Number(p.equity)).filter((v) => Number.isFinite(v));
  if (!values.length) return;
  const baseEquity = replayNumOrNull(options.initialEquity) ?? values[0];
  const allVals = [...values, baseEquity];
  const rawHigh = Math.max(...allVals);
  const rawLow = Math.min(...allVals);
  const rawSpread = rawHigh - rawLow || Math.abs(rawHigh) * 0.02 || 1;
  const paddedLow = rawLow - rawSpread * 0.12;
  const paddedHigh = rawHigh + rawSpread * 0.12;
  const tickStep = niceStep(paddedHigh - paddedLow, 4);
  const low = Math.floor(paddedLow / tickStep) * tickStep;
  const high = Math.ceil(paddedHigh / tickStep) * tickStep;
  const spread = high - low || 1;

  const pad = 12;
  const bottom = height - 24;
  const right = Math.max(pad + 40, width - 78);
  const y = (value) => bottom - (value - low) * (bottom - pad) / spread;
  const x = (index) => points.length === 1
    ? (pad + right) / 2
    : pad + index * (right - pad) / (points.length - 1);

  ctx.font = "11px -apple-system, system-ui, sans-serif";
  const tickCount = Math.max(2, Math.min(5, Math.round((high - low) / tickStep)));
  for (let j = 0; j <= tickCount; j++) {
    const level = low + (high - low) * j / tickCount;
    const cy = bottom - j * (bottom - pad) / tickCount;
    ctx.strokeStyle = j === 0 ? colors.lineStrong : colors.line;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad, cy);
    ctx.lineTo(right, cy);
    ctx.stroke();
    ctx.fillStyle = colors.muted;
    ctx.fillText(dec(level, level >= 100 ? 0 : 2), right + 6, cy + 4);
  }

  // Baseline dashed reference at initial equity
  if (baseEquity >= low && baseEquity <= high) {
    const by = y(baseEquity);
    ctx.save();
    ctx.strokeStyle = colors.muted;
    ctx.globalAlpha = 0.45;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(pad, by);
    ctx.lineTo(right, by);
    ctx.stroke();
    ctx.restore();
  }

  const lastEq = values[values.length - 1];
  const lineColor = lastEq > baseEquity ? colors.green : lastEq < baseEquity ? colors.red : colors.accent;

  if (points.length >= 2) {
    ctx.save();
    ctx.beginPath();
    points.forEach((p, i) => {
      const px = x(i);
      const py = y(Number(p.equity));
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.lineTo(x(points.length - 1), bottom);
    ctx.lineTo(x(0), bottom);
    ctx.closePath();
    ctx.fillStyle = lineColor;
    ctx.globalAlpha = 0.08;
    ctx.fill();
    ctx.restore();

    ctx.strokeStyle = lineColor;
    ctx.lineWidth = 2;
    ctx.beginPath();
    points.forEach((p, i) => {
      const px = x(i);
      const py = y(Number(p.equity));
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.stroke();
  }

  // Highlight last point (or single point when 0 trades)
  const endX = x(points.length - 1);
  const endY = y(lastEq);
  ctx.fillStyle = lineColor;
  ctx.beginPath();
  ctx.arc(endX, endY, 3.5, 0, Math.PI * 2);
  ctx.fill();

  // X-axis timestamps
  ctx.fillStyle = colors.muted;
  if (points.length === 1) {
    const lbl = shortTime(points[0].at);
    const w = ctx.measureText(lbl).width;
    ctx.fillText(lbl, Math.max(pad, endX - w / 2), height - 6);
  } else {
    const marks = width > 460 ? 4 : 3;
    for (let m = 0; m < marks; m++) {
      const idx = Math.min(points.length - 1, Math.round((points.length - 1) * m / (marks - 1)));
      const label = shortTime(points[idx].at);
      const labelW = ctx.measureText(label).width;
      let tx = x(idx) - labelW / 2;
      if (m === 0) tx = pad;
      if (m === marks - 1) tx = right - labelW;
      ctx.fillText(label, tx, height - 6);
    }
  }

  const hoverIdx = options.hoverIndex ?? -1;
  if (hoverIdx >= 0 && hoverIdx < points.length) {
    const pt = points[hoverIdx];
    const hx = x(hoverIdx);
    const hy = y(Number(pt.equity));
    ctx.save();
    ctx.strokeStyle = colors.muted;
    ctx.globalAlpha = 0.5;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(hx, pad);
    ctx.lineTo(hx, bottom);
    ctx.stroke();
    ctx.restore();
    ctx.fillStyle = colors.accent;
    ctx.beginPath();
    ctx.arc(hx, hy, 4, 0, Math.PI * 2);
    ctx.fill();
  }
}

function renderReplayContextBar(result, options = {}) {
  const cfg = result.config || {};
  const isHistory = options.source === "history";
  const bar = el("div", null, `replay-context-bar${isHistory ? " is-history" : ""}`);

  const main = el("div", null, "replay-context-main");
  main.append(
    el("span", result.symbol || cfg.symbol || "—", "replay-context-symbol"),
    el("span", (cfg.interval || "—").toUpperCase(), "badge"),
  );
  if (result.method) main.append(el("span", result.method, "badge replay-chip-method"));
  if (cfg.start && cfg.end) {
    const startDate = String(cfg.start).slice(0, 10);
    const endDate = String(cfg.end).slice(0, 10);
    main.append(el("span", `UTC ${startDate} → ${endDate}`));
  }

  const meta = el("div", null, "replay-context-meta");
  if (isHistory) {
    meta.append(
      el("span", "Bản ghi lịch sử", "badge agent"),
      el("span", options.savedAt ? `Đã lưu lúc ${time(options.savedAt)}` : "Báo cáo đã lưu"),
    );
  } else {
    meta.append(el("span", "Đã lưu vào Lịch sử", "badge done"));
    if (options.savedAt) meta.append(el("span", time(options.savedAt)));
    if (result.id) {
      const recLink = el("a", "Mở bản ghi", "replay-context-link");
      recLink.href = "#backtest-record/" + encodeURIComponent(result.id);
      meta.append(recLink);
    }
  }

  bar.append(main, meta);
  return bar;
}

function renderReplayOosSummary(result, oosPass, initialEquity) {
  const m = oosPass.metrics;
  const count = Number(m.count) || 0;
  const curve = oosPass.equity_curve;
  const startEq = replayNumOrNull(curve[0]?.equity) ?? initialEquity;
  const endEq = replayNumOrNull(curve[curve.length - 1]?.equity);
  const netUsdt = startEq != null && endEq != null ? endEq - startEq : null;
  const wins = oosPass.trades.filter((t) => Number(t?.net) > 0).length;
  const longCount = Number(m.sides?.LONG?.count) || 0;
  const shortCount = Number(m.sides?.SHORT?.count) || 0;
  const dd = replayDrawdownInfo(m.max_drawdown);

  const cardNode = el("article", null, "replay-card replay-oos-card");
  const head = el("div", null, "replay-card-head");
  const titleBox = el("div");
  const kicker = el("div", null, "replay-kicker");
  kicker.append(el("span", "KẾT QUẢ NGOÀI MẪU · 30% CUỐI CHUỖI"));
  const h2 = el("h2", `Out-of-Sample · ${result.symbol || result.config?.symbol || "—"}`);
  titleBox.append(kicker, h2);
  head.append(titleBox, el("span", "PRIMARY VALIDATION", "badge skill"));
  cardNode.append(head);

  const kpiGrid = el("div", null, "replay-kpi-grid");
  const kpiItems = [
    [
      "Lợi suất ròng",
      pct(m.total_return, 2),
      signedCls(m.total_return),
      netUsdt != null ? `${signedDec(netUsdt, 2, " USDT")}` : "30% ngoài mẫu",
    ],
    [
      "Max Drawdown",
      dd.text,
      dd.cls,
      "Sụt giảm đỉnh–đáy tối đa",
    ],
    [
      "Profit Factor",
      replayMetricText(count, m.profit_factor, (v) => dec(v, 2)),
      "",
      count === 0 ? "Chưa có lệnh" : "Tổng lãi / Tổng lỗ",
    ],
    [
      "Tỷ lệ thắng",
      replayMetricText(count, m.win_rate, (v) => pct(v, 1)),
      "",
      count > 0 ? `${wins} / ${count} lệnh` : "Không có lệnh đóng",
    ],
    [
      "Số lệnh",
      String(count),
      "",
      count > 0 ? `LONG ${longCount} · SHORT ${shortCount}` : "Không khớp lệnh nào",
    ],
  ];

  for (const [label, val, valCls, sub] of kpiItems) {
    const item = el("div", null, "replay-kpi");
    item.append(
      el("span", label, "replay-kpi-label"),
      el("strong", val, `replay-kpi-val${valCls ? " " + valCls : ""}`),
      el("span", sub, "replay-kpi-sub"),
    );
    kpiGrid.append(item);
  }
  cardNode.append(kpiGrid);

  const secStrip = el("div", null, "replay-secondary-strip");
  const avgR = replayNumOrNull(m.average_r);
  const sharpe = replayNumOrNull(m.sharpe);
  const secItems = [
    ["Expectancy (R)", replayMetricText(count, avgR, (v) => signedDec(v, 3, "R")), count > 0 ? signedCls(avgR) : ""],
    ["Sharpe", replayMetricText(count, sharpe, (v) => dec(v, 2)), ""],
    ["Tổng phí", `${dec(m.fees ?? 0, 2)} USDT`, ""],
    ["Funding ròng", `${signedDec(m.funding ?? 0, 2, " USDT")}`, signedCls(m.funding)],
  ];
  for (const [label, val, valCls] of secItems) {
    const cell = el("div", null, "replay-sec-item");
    cell.append(el("span", label), el("strong", val, valCls));
    secStrip.append(cell);
  }
  cardNode.append(secStrip);

  const splitBar = el("div", null, "replay-split-bar");
  const splitLeft = el("span");
  splitLeft.append("Mốc tách mẫu (70% IS / 30% OOS): ", el("strong", time(result.split_at)));
  splitBar.append(splitLeft, el("span", "IS và OOS được mô phỏng độc lập từ vốn ban đầu."));
  cardNode.append(splitBar);

  if (count === 0) {
    cardNode.append(el("div", "Không có lệnh trong giai đoạn này (Out-of-Sample). Các chỉ số tỷ lệ hiển thị “—” thay vì tự suy diễn.", "replay-no-trades"));
  }
  return cardNode;
}

function renderReplayIsComparison(isPass) {
  const m = isPass.metrics;
  const count = Number(m.count) || 0;
  const dd = replayDrawdownInfo(m.max_drawdown);
  const cardNode = el("article", null, "replay-card replay-is-card");
  const head = el("div", null, "replay-card-head");
  const titleBox = el("div");
  titleBox.append(
    el("h2", "Đối chiếu Trong mẫu · In-Sample (70% đầu chuỗi)"),
    el("p", "Bối cảnh khớp luật trên tập dữ liệu trước mốc tách mẫu — dùng để phát hiện quá khớp (overfitting) so với OOS.", "sub-line"),
  );
  head.append(titleBox, el("span", "IN-SAMPLE · 70%", "badge"));
  cardNode.append(head);

  const grid = el("div", null, "replay-is-grid");
  const avgR = replayNumOrNull(m.average_r);
  const cells = [
    ["Lợi suất ròng", pct(m.total_return, 2), signedCls(m.total_return)],
    ["Max Drawdown", dd.text, dd.cls],
    ["Profit Factor", replayMetricText(count, m.profit_factor, (v) => dec(v, 2)), ""],
    ["Tỷ lệ thắng", replayMetricText(count, m.win_rate, (v) => pct(v, 1)), ""],
    ["Số lệnh", String(count), ""],
    ["Expectancy (R)", replayMetricText(count, avgR, (v) => signedDec(v, 3, "R")), count > 0 ? signedCls(avgR) : ""],
    ["Sharpe", replayMetricText(count, m.sharpe, (v) => dec(v, 2)), ""],
    ["Phí · Funding", `${dec(m.fees ?? 0, 2)} · ${signedDec(m.funding ?? 0, 2)}`, ""],
  ];
  for (const [label, val, cls] of cells) {
    const cell = el("div", null, "replay-is-cell");
    cell.append(el("span", label), el("strong", val, cls));
    grid.append(cell);
  }
  cardNode.append(grid);

  if (count === 0) {
    cardNode.append(el("div", "Không có lệnh trong giai đoạn này (In-Sample).", "replay-no-trades"));
  }
  return cardNode;
}

function renderReplayRobustness(oosPass, robustness) {
  const df = robustness?.double_friction || null;
  const oosRet = replayNumOrNull(oosPass.metrics?.total_return);
  const dfCount = df ? Number(df.count) || 0 : 0;
  const dfRet = df ? replayNumOrNull(df.total_return) : null;
  const dfDd = df ? replayDrawdownInfo(df.max_drawdown) : {text: "—", cls: ""};
  const dfExp = df ? replayNumOrNull(df.average_r) : null;

  let verdictText = "Chưa đủ dữ liệu";
  let verdictCls = "badge";
  if (df && dfCount > 0 && dfRet != null) {
    if (dfRet > 0) {
      verdictText = "Vẫn dương sau stress test";
      verdictCls = "badge done";
    } else if (dfRet < 0) {
      verdictText = "Âm sau stress test";
      verdictCls = "badge error";
    } else {
      verdictText = "Hòa vốn sau stress test";
      verdictCls = "badge blocked";
    }
  }

  const cardNode = el("article", null, "replay-card replay-robust-card");
  const head = el("div", null, "replay-card-head");
  const titleBox = el("div");
  titleBox.append(
    el("h2", "Kiểm tra độ bền · OOS 2× Chi phí (2× Fee & Slippage)"),
    el("p", "Chạy lại giai đoạn Out-of-Sample với mức phí và trượt giá gấp đôi để đánh giá độ nhạy chi phí khớp lệnh.", "sub-line"),
  );
  head.append(titleBox, el("span", verdictText, verdictCls));
  cardNode.append(head);

  const grid = el("div", null, "replay-robust-grid");
  const cells = [
    ["OOS Gốc (1× chi phí)", oosRet != null ? pct(oosRet, 2) : "—", oosRet != null ? signedCls(oosRet) : ""],
    ["OOS 2× Chi phí · Lợi suất", df && dfCount > 0 && dfRet != null ? pct(dfRet, 2) : (dfRet != null && dfCount === 0 ? pct(dfRet, 2) : "—"), dfRet != null ? signedCls(dfRet) : ""],
    ["OOS 2× · Max Drawdown", df ? dfDd.text : "—", df ? dfDd.cls : ""],
    ["OOS 2× · Expectancy (R)", replayMetricText(dfCount, dfExp, (v) => signedDec(v, 3, "R")), dfCount > 0 ? signedCls(dfExp) : ""],
  ];
  for (const [label, val, cls] of cells) {
    const cell = el("div", null, "replay-robust-cell");
    cell.append(el("span", label), el("strong", val, cls));
    grid.append(cell);
  }
  cardNode.append(grid);
  cardNode.append(el("p", "Lưu ý: Kết quả dương sau stress test chỉ cho thấy chiến lược chịu được ma sát 2× trên cửa sổ này, không tự động bảo đảm lợi nhuận tương lai.", "replay-robust-note"));
  return cardNode;
}

function renderReplayCurvePanel(pass, {title, badgeText, badgeCls, isOos, initialEquity}) {
  const curve = pass.equity_curve;
  const startEq = replayNumOrNull(curve[0]?.equity) ?? initialEquity;
  const endEq = replayNumOrNull(curve[curve.length - 1]?.equity);
  const cardNode = el("article", null, `replay-curve-card${isOos ? " is-oos" : ""}`);

  const head = el("div", null, "replay-curve-head");
  const left = el("div");
  const titleRow = el("div", null, "replay-curve-title");
  titleRow.append(el("h3", title), el("span", badgeText, `badge ${badgeCls || ""}`));
  left.append(titleRow, el("div", replayCurveWindowRange(curve), "replay-curve-range"));

  const right = el("div", null, "replay-curve-summary");
  if (startEq != null && endEq != null) {
    const span = el("div");
    span.append(el("span", `${dec(startEq, 2)} → `), el("strong", `${dec(endEq, 2)} USDT`));
    right.append(span, el("div", "Độc lập từ vốn ban đầu", "sub-line"));
  } else {
    right.append(el("span", "Chưa có dữ liệu vốn"));
  }
  head.append(left, right);

  const readout = el("div", null, "replay-curve-readout");
  const defaultReadout = curve.length
    ? "Di chuột vào đường vốn để xem mốc thời gian và số dư"
    : "Không có dữ liệu đường vốn trong giai đoạn này";
  const readoutText = el("span", defaultReadout);
  const readoutTrades = el("span", `${pass.metrics?.count ?? 0} lệnh`);
  readout.append(readoutText, readoutTrades);

  const wrap = el("div", null, "replay-chart-wrap");
  const canvas = el("canvas");
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", `Đường vốn · ${title}`);
  wrap.append(canvas);

  if (!curve.length) {
    wrap.append(el("div", "Chưa có dữ liệu đường vốn.", "replay-chart-empty"));
  } else {
    let hoverIdx = -1;
    const redraw = () => drawReplayEquityCurve(canvas, curve, {initialEquity: startEq, hoverIndex: hoverIdx});
    canvas.addEventListener("pointermove", (ev) => {
      if (curve.length < 2) return;
      const rect = canvas.getBoundingClientRect();
      const pad = 12;
      const rightEdge = Math.max(pad + 40, rect.width - 78);
      const px = ev.clientX - rect.left;
      if (px < pad || px > rightEdge) {
        if (hoverIdx !== -1) {
          hoverIdx = -1;
          readoutText.textContent = defaultReadout;
          redraw();
        }
        return;
      }
      const ratio = (px - pad) / (rightEdge - pad);
      const idx = Math.max(0, Math.min(curve.length - 1, Math.round(ratio * (curve.length - 1))));
      if (idx !== hoverIdx) {
        hoverIdx = idx;
        const pt = curve[idx];
        const eq = replayNumOrNull(pt.equity);
        const ret = startEq && eq != null ? (eq / startEq - 1) : null;
        readoutText.textContent = `${time(pt.at)} · Vốn ${dec(eq, 2)} USDT${ret != null ? ` (${signedDec(ret * 100, 2, "%")})` : ""}`;
        redraw();
      }
    });
    const resetHover = () => {
      if (hoverIdx !== -1) {
        hoverIdx = -1;
        readoutText.textContent = defaultReadout;
        redraw();
      }
    };
    canvas.addEventListener("pointerleave", resetHover);
    canvas.addEventListener("pointercancel", resetHover);
    if (typeof ResizeObserver !== "undefined") {
      const observer = new ResizeObserver(redraw);
      observer.observe(canvas);
      backtestObservers.push(observer);
    }
    redraw();
  }

  cardNode.append(head, readout, wrap);
  return cardNode;
}

function renderReplayEquityCurves(isPass, oosPass, initialEquity) {
  const grid = el("div", null, "replay-curves-grid");
  grid.setAttribute("aria-label", "Biểu đồ đường vốn In-Sample và Out-of-Sample tách biệt");
  grid.append(
    renderReplayCurvePanel(isPass, {
      title: "In-Sample · 70%",
      badgeText: "70% ĐẦU",
      badgeCls: "",
      isOos: false,
      initialEquity,
    }),
    renderReplayCurvePanel(oosPass, {
      title: "Out-of-Sample · 30%",
      badgeText: "30% CUỐI",
      badgeCls: "skill",
      isOos: true,
      initialEquity,
    }),
  );
  return grid;
}

function renderReplayDiagnostics(isPass, oosPass) {
  const state = {
    sample: "out_of_sample",
    leftTab: "regime",
    rightTab: "side",
  };
  const cardNode = el("article", null, "replay-card replay-diag-card");
  const head = el("div", null, "replay-card-head");
  const titleBox = el("div");
  titleBox.append(
    el("h2", "Phân tích hiệu suất chi tiết"),
    el("p", "Phân rã theo Regime, Trigger, Chiều (LONG/SHORT) và Lý do thoát lệnh.", "sub-line"),
  );

  const scopeTabs = el("div", null, "replay-scope-tabs");
  scopeTabs.setAttribute("role", "group");
  scopeTabs.setAttribute("aria-label", "Chọn mẫu dữ liệu chẩn đoán");
  const oosBtn = button("Out-of-Sample (30%)", () => { state.sample = "out_of_sample"; sync(); });
  const isBtn = button("In-Sample (70%)", () => { state.sample = "in_sample"; sync(); });
  scopeTabs.append(oosBtn, isBtn);
  head.append(titleBox, scopeTabs);
  cardNode.append(head);

  const grid = el("div", null, "replay-diag-grid");
  const leftPane = el("div", null, "replay-diag-pane");
  const rightPane = el("div", null, "replay-diag-pane");
  grid.append(leftPane, rightPane);
  cardNode.append(grid);

  function renderGroupTable(mapObj, categoryLabel, emptyText) {
    const entries = replaySortGroupEntries(mapObj);
    return table(
      [
        categoryLabel,
        {label: "Lệnh", cls: "num"},
        {label: "Win Rate", cls: "num"},
        {label: "Exp (R)", cls: "num"},
        {label: "Net (USDT)", cls: "num"},
      ],
      entries.map(([name, v]) => {
        const count = Number(v?.count) || 0;
        const exp = replayNumOrNull(v?.expectancy_r);
        const net = replayNumOrNull(v?.net);
        return [
          name,
          count,
          replayMetricText(count, v?.win_rate, (val) => pct(val, 1)),
          el("span", replayMetricText(count, exp, (val) => signedDec(val, 3, "R")), count > 0 ? signedCls(exp) : ""),
          el("span", net != null ? signedDec(net, 2) : "—", net != null ? signedCls(net) : ""),
        ];
      }),
      emptyText,
    );
  }

  function renderShareBar(share) {
    const wrap = el("span", null, "replay-share-cell");
    const bar = el("span", null, "replay-share-bar");
    const fill = el("span", null, "replay-share-fill");
    fill.style.width = `${Math.max(0, Math.min(100, share * 100)).toFixed(1)}%`;
    bar.append(fill);
    wrap.append(bar, el("span", pct(share, 1)));
    return wrap;
  }

  function renderSideTable(sides) {
    const rows = ["LONG", "SHORT"]
      .filter((s) => sides && sides[s])
      .map((s) => [s, Number(sides[s].count) || 0, replayNumOrNull(sides[s].net)]);
    const total = rows.reduce((acc, r) => acc + r[1], 0);
    return table(
      ["Chiều", {label: "Lệnh", cls: "num"}, {label: "Tỷ trọng", cls: "num"}, {label: "Net (USDT)", cls: "num"}],
      total > 0 ? rows.map(([side, cnt, net]) => [
        el("span", side, `badge ${dirBadgeCls(side)}`),
        cnt,
        renderShareBar(cnt / total),
        el("span", net != null ? signedDec(net, 2) : "—", net != null ? signedCls(net) : ""),
      ]) : [],
      "Không có lệnh LONG/SHORT trong giai đoạn này.",
    );
  }

  function renderExitTable(reasons) {
    const entries = Object.entries(reasons || {}).sort((a, b) => (Number(b[1]) || 0) - (Number(a[1]) || 0));
    const total = entries.reduce((acc, [, c]) => acc + (Number(c) || 0), 0);
    return table(
      ["Lý do thoát", {label: "Số lệnh", cls: "num"}, {label: "Tỷ lệ", cls: "num"}],
      total > 0 ? entries.map(([reason, cnt]) => {
        const count = Number(cnt) || 0;
        return [
          replayFmtReason(reason),
          count,
          renderShareBar(count / total),
        ];
      }) : [],
      "Chưa ghi nhận lý do thoát lệnh.",
    );
  }

  function sync() {
    oosBtn.setAttribute("aria-pressed", String(state.sample === "out_of_sample"));
    isBtn.setAttribute("aria-pressed", String(state.sample === "in_sample"));
    const m = (state.sample === "out_of_sample" ? oosPass : isPass).metrics || {};

    // Left pane: By Regime / By Trigger
    const leftHead = el("div", null, "replay-diag-pane-head");
    const leftTabs = el("div", null, "replay-scope-tabs");
    leftTabs.setAttribute("role", "tablist");
    const regimeTab = button("Theo Regime", () => { state.leftTab = "regime"; sync(); });
    regimeTab.setAttribute("role", "tab");
    regimeTab.setAttribute("aria-selected", String(state.leftTab === "regime"));
    const triggerTab = button("Theo Trigger", () => { state.leftTab = "trigger"; sync(); });
    triggerTab.setAttribute("role", "tab");
    triggerTab.setAttribute("aria-selected", String(state.leftTab === "trigger"));
    leftTabs.append(regimeTab, triggerTab);
    leftHead.append(el("h3", "Phân nhóm tín hiệu"), leftTabs);

    const leftBody = state.leftTab === "regime"
      ? renderGroupTable(m.by_regime, "Regime", "Chưa có dữ liệu phân nhóm theo Regime.")
      : renderGroupTable(m.by_trigger_kind, "Trigger", "Chưa có dữ liệu phân nhóm theo Trigger.");
    leftPane.replaceChildren(leftHead, leftBody);

    // Right pane: By Side / Exit Reasons
    const rightHead = el("div", null, "replay-diag-pane-head");
    const rightTabs = el("div", null, "replay-scope-tabs");
    rightTabs.setAttribute("role", "tablist");
    const sideTab = button("Theo Chiều", () => { state.rightTab = "side"; sync(); });
    sideTab.setAttribute("role", "tab");
    sideTab.setAttribute("aria-selected", String(state.rightTab === "side"));
    const exitTab = button("Lý do thoát", () => { state.rightTab = "exit"; sync(); });
    exitTab.setAttribute("role", "tab");
    exitTab.setAttribute("aria-selected", String(state.rightTab === "exit"));
    rightTabs.append(sideTab, exitTab);
    rightHead.append(el("h3", "Cơ cấu lệnh & Thoát lệnh"), rightTabs);

    const rightBody = state.rightTab === "side"
      ? renderSideTable(m.sides)
      : renderExitTable(m.exit_reasons);
    rightPane.replaceChildren(rightHead, rightBody);
  }

  sync();
  return cardNode;
}

function renderReplayTradeJournal(isPass, oosPass) {
  const state = {
    sample: "out_of_sample",
    query: "",
    side: "",
    reason: "",
    sortKey: "time",
    sortDir: "desc",
  };

  const cardNode = el("article", null, "replay-card replay-journal-card");
  const head = el("div", null, "replay-card-head");
  const titleBox = el("div");
  titleBox.append(
    el("h2", "Nhật ký giao dịch"),
    el("p", "Mặc định sắp xếp mới nhất trước. Bấm tiêu đề cột để đổi thứ tự hoặc mở JSON gốc để đối soát.", "sub-line"),
  );

  const scopeTabs = el("div", null, "replay-scope-tabs");
  const oosBtn = button(`Out-of-Sample (${oosPass.trades.length})`, () => {
    state.sample = "out_of_sample";
    state.reason = "";
    syncReasonOptions();
    syncTable();
  });
  const isBtn = button(`In-Sample (${isPass.trades.length})`, () => {
    state.sample = "in_sample";
    state.reason = "";
    syncReasonOptions();
    syncTable();
  });
  scopeTabs.append(oosBtn, isBtn);
  head.append(titleBox, scopeTabs);
  cardNode.append(head);

  const toolbar = el("div", null, "replay-journal-toolbar");
  const filters = el("div", null, "replay-journal-filters");

  const searchInput = el("input");
  searchInput.type = "search";
  searchInput.placeholder = "Lọc regime, trigger, lý do…";
  searchInput.setAttribute("aria-label", "Tìm trong nhật ký giao dịch");
  searchInput.addEventListener("input", (ev) => {
    state.query = ev.target.value || "";
    syncTable();
  });

  const sideSelect = el("select");
  sideSelect.setAttribute("aria-label", "Lọc theo chiều giao dịch");
  for (const [val, lbl] of [["", "Tất cả chiều"], ["LONG", "LONG"], ["SHORT", "SHORT"]]) {
    const opt = el("option", lbl);
    opt.value = val;
    sideSelect.append(opt);
  }
  sideSelect.addEventListener("change", (ev) => {
    state.side = ev.target.value;
    syncTable();
  });

  const reasonSelect = el("select");
  reasonSelect.setAttribute("aria-label", "Lọc theo lý do thoát lệnh");
  reasonSelect.addEventListener("change", (ev) => {
    state.reason = ev.target.value;
    syncTable();
  });

  filters.append(searchInput, sideSelect, reasonSelect);
  const countLabel = el("span", "", "replay-journal-count");
  toolbar.append(filters, countLabel);
  cardNode.append(toolbar);

  const tableHost = el("div");
  const rawHost = el("div", null, "replay-raw-details");
  cardNode.append(tableHost, rawHost);

  function currentTrades() {
    return (state.sample === "out_of_sample" ? oosPass : isPass).trades;
  }

  function syncReasonOptions() {
    const reasons = [...new Set(currentTrades().map((t) => t?.reason).filter(Boolean))];
    const allOpt = el("option", "Tất cả lý do thoát");
    allOpt.value = "";
    reasonSelect.replaceChildren(
      allOpt,
      ...reasons.map((r) => {
        const opt = el("option", replayFmtReason(r));
        opt.value = r;
        return opt;
      }),
    );
    reasonSelect.value = reasons.includes(state.reason) ? state.reason : "";
  }

  function sortHeader(label, key, cls = "") {
    const btn = el("button", null, "th-sort");
    btn.type = "button";
    btn.append(el("span", label));
    if (state.sortKey === key) {
      btn.append(el("span", state.sortDir === "desc" ? "↓" : "↑", "sort-ind"));
    }
    btn.addEventListener("click", () => {
      if (state.sortKey === key) {
        state.sortDir = state.sortDir === "desc" ? "asc" : "desc";
      } else {
        state.sortKey = key;
        state.sortDir = "desc";
      }
      syncTable();
    });
    return {label: btn, cls, sortKey: key};
  }

  function buildJournalTable(rows, rawTrades) {
    const hasField = (field) => rawTrades.some((t) => t && t[field] !== undefined && t[field] !== null && t[field] !== "");
    const colSpecs = [];
    if (hasField("entry_at")) colSpecs.push({header: sortHeader("Thời gian vào", "time"), render: (t) => shortTime(t.entry_at), title: (t) => time(t.entry_at)});
    if (hasField("side")) colSpecs.push({header: "Chiều", render: (t) => t.side ? el("span", t.side, `badge ${dirBadgeCls(t.side)}`) : "—"});
    if (hasField("regime")) colSpecs.push({header: "Regime", render: (t) => t.regime || "—"});
    if (hasField("trigger_kind")) colSpecs.push({header: "Trigger", render: (t) => t.trigger_kind || "—"});
    if (hasField("entry")) colSpecs.push({header: {label: "Giá vào", cls: "num"}, cls: "num", render: (t) => price(t.entry)});
    if (hasField("exit")) colSpecs.push({header: {label: "Giá ra", cls: "num"}, cls: "num", render: (t) => price(t.exit)});
    if (hasField("r")) colSpecs.push({header: sortHeader("R", "r", "num"), cls: "num", render: (t) => el("span", t.r != null ? signedDec(t.r, 2, "R") : "—", signedCls(t.r))});
    if (hasField("net")) colSpecs.push({header: sortHeader("Net PnL", "net", "num"), cls: "num", render: (t) => el("span", t.net != null ? signedDec(t.net, 2) : "—", signedCls(t.net))});
    if (hasField("reason")) colSpecs.push({header: "Lý do thoát", render: (t) => replayFmtReason(t.reason)});

    if (!colSpecs.length) {
      return el("p", "Không có lệnh nào trong giai đoạn này.", "sub-line");
    }

    const wrap = el("div", null, "table-scroll");
    const grid = el("table");
    const thead = grid.createTHead().insertRow();
    for (const col of colSpecs) {
      const th = el("th", null, col.header.cls || col.cls || "");
      th.scope = "col";
      if (col.header.sortKey && state.sortKey === col.header.sortKey) {
        th.setAttribute("aria-sort", state.sortDir === "desc" ? "descending" : "ascending");
      }
      if (col.header.label instanceof Node) th.append(col.header.label);
      else th.textContent = typeof col.header === "string" ? col.header : col.header.label;
      thead.append(th);
    }

    const tbody = grid.createTBody();
    if (!rows.length) {
      const cell = tbody.insertRow().insertCell();
      cell.colSpan = colSpecs.length;
      cell.className = "table-empty-cell";
      cell.textContent = rawTrades.length ? "Không có lệnh nào khớp bộ lọc hiện tại." : "Không có lệnh nào trong giai đoạn này.";
    } else {
      for (const t of rows) {
        const tr = tbody.insertRow();
        for (const col of colSpecs) {
          const td = tr.insertCell();
          if (col.cls) td.className = col.cls;
          const val = col.render(t);
          if (val instanceof Node) td.append(val);
          else td.textContent = val ?? "—";
          if (col.title) td.title = col.title(t);
        }
      }
    }
    wrap.append(grid);
    return wrap;
  }

  function syncTable() {
    oosBtn.setAttribute("aria-pressed", String(state.sample === "out_of_sample"));
    isBtn.setAttribute("aria-pressed", String(state.sample === "in_sample"));
    const rawTrades = currentTrades();
    const q = state.query.trim().toLowerCase();
    const filtered = rawTrades.filter((t) => {
      if (!t || typeof t !== "object") return false;
      if (state.side && t.side !== state.side) return false;
      if (state.reason && t.reason !== state.reason) return false;
      if (q) {
        const haystack = [t.side, t.regime, t.trigger_kind, t.reason, replayFmtReason(t.reason), t.plan_id]
          .filter(Boolean)
          .join(" ")
          .toLowerCase();
        if (!haystack.includes(q)) return false;
      }
      return true;
    });

    const sorted = [...filtered].sort((a, b) => {
      const mult = state.sortDir === "desc" ? -1 : 1;
      if (state.sortKey === "r") return mult * ((Number(a.r) || 0) - (Number(b.r) || 0));
      if (state.sortKey === "net") return mult * ((Number(a.net) || 0) - (Number(b.net) || 0));
      const ta = Number(a.exit_at ?? a.entry_at ?? 0);
      const tb = Number(b.exit_at ?? b.entry_at ?? 0);
      return mult * (ta - tb);
    });

    countLabel.textContent = `Hiển thị ${sorted.length} / ${rawTrades.length} lệnh`;
    tableHost.replaceChildren(buildJournalTable(sorted, rawTrades));
    const sampleTitle = state.sample === "out_of_sample" ? "Out-of-Sample" : "In-Sample";
    rawHost.replaceChildren(detail(`Dữ liệu gốc Nhật ký lệnh · ${sampleTitle} (${rawTrades.length})`, rawTrades));
  }

  syncReasonOptions();
  syncTable();
  return cardNode;
}

function renderReplayMethodology(result) {
  const cfg = result.config || {};
  const wrap = el("details", null, "replay-methodology");
  wrap.append(el("summary", "Phương pháp luận, cấu hình snapshot & giả định mô phỏng"));

  const body = el("div", null, "replay-methodology-body");
  const riskPct = cfg.risk_fraction != null ? `${dec(Number(cfg.risk_fraction) * 100, 2)}%` : "—";
  const rangeText = cfg.start && cfg.end ? `${cfg.start} → ${cfg.end}` : "—";

  body.append(definitions([
    ["Phiên bản phương pháp", result.method || "—"],
    ["Symbol · Khung", `${result.symbol || cfg.symbol || "—"} · ${(cfg.interval || "—").toUpperCase()}`],
    ["Khoảng thời gian UTC", rangeText],
    ["Mốc tách mẫu 70/30", time(result.split_at)],
    ["Vốn ban đầu", cfg.initial_equity != null ? `${dec(cfg.initial_equity, 2)} USDT` : "—"],
    ["Rủi ro / lệnh", riskPct],
    ["Phí · Trượt giá", `${cfg.fee_bps ?? "—"} bps · ${cfg.slippage_bps ?? "—"} bps`],
    ["R/R tối thiểu · Giữ tối đa", `${cfg.min_rr ?? "—"} · ${cfg.max_hold_hours ?? "—"} giờ`],
    ["Bộ lọc & Cơ chế", [
      cfg.strict_mode != null ? `Strict: ${cfg.strict_mode ? "Bật" : "Tắt"}` : null,
      cfg.enable_tp1_be != null ? `TP1/BE: ${cfg.enable_tp1_be ? "Bật" : "Tắt"}` : null,
      cfg.funding != null ? `Funding: ${cfg.funding ? "Bật" : "Tắt"}` : null,
    ].filter(Boolean).join(" · ") || "—"],
  ]));

  const assumptions = Array.isArray(result.assumptions) ? result.assumptions : [];
  if (assumptions.length) {
    const ul = el("ul", null, "replay-assumptions-list");
    for (const line of assumptions) {
      ul.append(el("li", String(line)));
    }
    body.append(ul);
  }

  body.append(detail("Cấu hình JSON đầy đủ (config snapshot)", cfg));
  wrap.append(body);
  return wrap;
}

function backtestResult(result, options = {}) {
  clearBacktestObservers();
  if (!result || typeof result !== "object") {
    return [el("div", "Dữ liệu báo cáo Strategy Replay không hợp lệ.", "empty-state")];
  }
  const initialEquity = replayNumOrNull(result.config?.initial_equity);
  const oosPass = replaySafePass(result.out_of_sample);
  const isPass = replaySafePass(result.in_sample);

  return [
    renderReplayContextBar(result, options),
    renderReplayOosSummary(result, oosPass, initialEquity),
    renderReplayIsComparison(isPass),
    renderReplayRobustness(oosPass, result.robustness),
    renderReplayEquityCurves(isPass, oosPass, initialEquity),
    renderReplayDiagnostics(isPass, oosPass),
    renderReplayTradeJournal(isPass, oosPass),
    renderReplayMethodology(result),
  ];
}

function stripFallbackPrefix(text) {
  return String(text || "").replace(/^\[Fallback Deterministic\s*—\s*AI lỗi:[^\]]*\]\s*/i, "").trim();
}

function analysisSourceBadge(record) {
  if (record.decision_mode === "ai_agent") return el("span", record.model || "AI Agent", "badge done");
  if (record.decision_mode === "deterministic_fallback") return el("span", "Fallback", "badge blocked");
  return el("span", "Core", "badge");
}

async function history() {
  const page = historyPage;
  const kind = $("history-kind").value;
  const symbol = $("history-symbol")?.value || "";
  const decision = $("history-decision")?.value || "";
  if ($("history-decision-wrap")) $("history-decision-wrap").hidden = kind !== "analysis";
  const pageInfo = $("history-page-info");
  if (pageInfo) pageInfo.textContent = `Trang ${page + 1}`;
  try {
    const params = new URLSearchParams({kind, offset: String(page * 20)});
    if (symbol) params.set("symbol", symbol);
    if (kind === "analysis" && decision) params.set("decision", decision);
    const data = await api(`history?${params.toString()}`);
    if (page !== historyPage || kind !== $("history-kind").value) return;
    $("history-prev").disabled = page === 0;
    $("history-next").disabled = data.length < 20;
    const isAnalysis = kind === "analysis";
    const cols = isAnalysis
      ? ["Thời gian", "Symbol", "Quyết định", "Nguồn", "Regime / Tóm tắt", {label: "Bản ghi", cls: "col-actions"}, {label: "So sánh", cls: "col-actions"}]
      : ["Thời gian", "Symbol", "Quyết định", {label: "Bản ghi", cls: "col-actions"}, {label: "So sánh", cls: "col-actions"}];
    $("history-out").replaceChildren(table(
      cols,
      data.map((record) => {
        const selected = comparison.some((entry) => entry.id === record.id);
        if (!isAnalysis) {
          return [
            time(record.created_at),
            record.symbol || "—",
            record.decision ? el("span", record.decision, `badge ${dirBadgeCls(record.decision)}`) : "—",
            button("Mở", () => openRecord(record.id, kind)),
            "—",
          ];
        }
        const rawSummary = record.summary || "";
        const cleanSummary = stripFallbackPrefix(rawSummary);
        const regimePrefix = record.regime ? `[${record.regime}] ` : "";
        const summaryEl = el("span", (regimePrefix + cleanSummary) || "—");
        if (rawSummary) summaryEl.title = rawSummary;
        return [
          time(record.created_at),
          record.symbol || "—",
          record.decision ? el("span", record.decision, `badge ${dirBadgeCls(record.decision)}`) : "—",
          analysisSourceBadge(record),
          summaryEl,
          button("Mở", () => openRecord(record.id, kind)),
          button(selected ? "Bỏ" : "So sánh", () => compareRecord(record.id)),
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
  if (location.hash.startsWith("#record/")) {
    location.hash = "history";
    return;
  }
  if (location.hash.startsWith("#backtest-record/")) {
    location.hash = "backtest-history";
    return;
  }
  if (location.hash === "#history") history();
}

/* =========================================================
   Signal Intelligence & Live 7-Step Pipeline (#analysis)
   ========================================================= */
const SI_ICONS = {
  database: '<svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/><path d="M3 12c0 1.66 4 3 9 3s9-1.34 9-3"/></svg>',
  activity: '<svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M22 12h-4l-3 9L9 3l-3 9H2"/></svg>',
  gauge: '<svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><path d="m9 11 3 3L22 4"/></svg>',
  sliders: '<svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z"/></svg>',
  filter: '<svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z"/><path d="m9 12 2 2 4-4"/></svg>',
  cpu: '<svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M15 2v2M9 2v2M15 20v2M9 20v2M2 15h2M2 9h2M20 15h2M20 9h2"/></svg>',
  flag: '<svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z"/><line x1="4" y1="22" x2="4" y2="15"/></svg>',
};

const SI_STATUS_META = {
  pending: {label: "Chờ xử lý", glyph: "·"},
  processing: {label: "Đang chạy…", glyph: "●"},
  completed: {label: "Hoàn tất", glyph: "✓"},
  failed: {label: "Thất bại", glyph: "!"},
  skipped: {label: "Bỏ qua", glyph: "↷"},
  rejected: {label: "Từ chối", glyph: "✕"},
  fallback: {label: "Fallback", glyph: "⚠"},
};

const siState = {
  selectedSymbol: "",
  selectedNodeId: null,
  chartTab: "chart",
  chartTf: "15m",
  filterDir: "",
  sortBy: "default",
  page: 0,
  pageSize: 8,
  latestCycle: null,
  recordCache: new Map(),
  symbolLatestId: new Map(),
  marketCache: new Map(),
  renderedDetailKey: "",
  detailFetchKey: "",
  lastNodesSig: "",
  manualJob: null,
  expiryTimer: null,
  activeDetailRecord: null,
};

function siSvg(name) {
  const wrap = document.createElement("span");
  wrap.innerHTML = SI_ICONS[name] || "";
  return wrap.firstElementChild || document.createElement("span");
}

function fmtDurationMs(ms) {
  if (ms == null || Number.isNaN(Number(ms))) return "";
  const v = Number(ms);
  return v >= 1000 ? `${dec(v / 1000, 1)}s` : `${Math.round(v)}ms`;
}

function fmtClockHms(ms) {
  if (ms == null || Number.isNaN(Number(ms)) || ms <= 0) return "00:00:00";
  const totalSec = Math.floor(ms / 1000);
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  return [h, m, s].map((n) => String(n).padStart(2, "0")).join(":");
}

function buildSevenStepPipeline({payload = null, liveCurrent = null, manualSteps = null, aiProvider = "off"} = {}) {
  const trace = manualSteps || liveCurrent?.trace || payload?.trace || [];
  const methods = manualSteps
    ? methodStates(manualSteps)
    : liveCurrent?.methods || methodStates(trace);
  const findT = (id) => trace.find((item) => item.id === id) || null;
  const decision = payload?.decision || null;
  const regime = payload?.regime || null;
  const plansObj = payload?.plans || null;

  // 1. Market Data
  const tMarket = findT("market");
  const mFut = methods.futures;
  let s1Status = "pending";
  let s1Summary = "Lấy dữ liệu Binance (OHLCV, Funding, OI)";
  if (tMarket) {
    s1Status = tMarket.status === "done" ? "completed" : tMarket.status === "running" ? "processing" : tMarket.status === "error" ? "failed" : "pending";
    s1Summary = [tMarket.summary, mFut?.output ? `Futures: ${mFut.output}` : ""].filter(Boolean).join(" · ");
  } else if (liveCurrent) {
    s1Status = "processing";
    s1Summary = liveCurrent.step || "Đang tải nến 4 khung & Futures…";
  }

  // 2. Technical Analysis
  const taKeys = ["trend", "momentum", "structure", "technicals"];
  const taItems = taKeys.map((k) => methods[k]).filter(Boolean);
  const taDur = findT("method:trend")?.duration_ms ?? findT("method:momentum")?.duration_ms ?? null;
  let s2Status = "pending";
  let s2Summary = "EMA · RSI · MACD · Volume · Cấu trúc giá";
  if (taItems.some((m) => m.state === "error")) {
    s2Status = "failed";
    s2Summary = taItems.find((m) => m.state === "error")?.output || "Lỗi phân tích kỹ thuật";
  } else if (methods.trend?.state === "done" && methods.momentum?.state === "done") {
    s2Status = "completed";
    s2Summary = [methods.trend?.output, methods.momentum?.output, methods.structure?.output].filter(Boolean).join(" · ");
  } else if (taItems.some((m) => m.state === "running" || m.state === "done")) {
    s2Status = "processing";
    s2Summary = "Đang tính EMA, RSI, MACD, Volume & Cấu trúc…";
  }

  // 3. Market Regime
  const tRegime = findT("regime");
  const mRegime = methods.regime;
  let s3Status = "pending";
  let s3Summary = "Phân loại xu hướng (Trend / Range / Volatile)";
  if (tRegime) {
    s3Status = tRegime.status === "error" ? "failed" : tRegime.status === "blocked" ? "rejected" : tRegime.status === "done" ? "completed" : "processing";
    s3Summary = [regime?.regime || mRegime?.output, tRegime.summary].filter(Boolean).join(" · ");
  } else if (mRegime?.state === "error") {
    s3Status = "failed";
    s3Summary = mRegime.output || "Lỗi xác định Regime";
  } else if (mRegime?.state === "running") {
    s3Status = "processing";
    s3Summary = "Đang xác định Market Regime…";
  }

  // 4. Strategy Selector
  const tSel = findT("selector");
  const mPlans = methods.plans;
  let s4Status = "pending";
  let s4Summary = "Chọn chiến lược phù hợp với Market Regime";
  if (tSel) {
    s4Status = tSel.status === "error" ? "failed" : tSel.status === "blocked" ? "rejected" : tSel.status === "done" ? "completed" : "processing";
    s4Summary = tSel.summary || mPlans?.output || s4Summary;
  } else if (mPlans?.state === "done") {
    const hasPlans = plansObj ? Object.keys(plansObj).length > 0 : (mPlans.output && !/Không có kịch bản/i.test(mPlans.output));
    s4Status = hasPlans ? "completed" : "rejected";
    s4Summary = mPlans.output || s4Summary;
  } else if (mPlans?.state === "error") {
    s4Status = "failed";
    s4Summary = mPlans.output || "Lỗi chọn chiến lược";
  } else if (mPlans?.state === "running") {
    s4Status = "processing";
    s4Summary = "Đang lập và lọc kịch bản…";
  }

  // 5. Deterministic Filter
  const tDet = findT("deterministic");
  let s5Status = "pending";
  let s5Summary = "Kiểm tra điều kiện lọc & tính hợp lệ tín hiệu";
  if (tDet) {
    s5Status = tDet.status === "done" ? "completed" : tDet.status === "blocked" ? "rejected" : tDet.status === "error" ? "failed" : "processing";
    s5Summary = tDet.summary || s5Summary;
  } else if (s1Status === "failed") {
    s5Status = "skipped";
    s5Summary = "Bỏ qua do lỗi dữ liệu Binance";
  }

  // 6. AI Council (Optional)
  const mAi = methods.ai;
  const tAna = findT("ai_analyst");
  const tCri = findT("ai_critic");
  const tFb = findT("ai_fallback");
  let s6Status = "pending";
  let s6Summary = aiProvider === "off" ? "AI Council đang tắt" : "Đánh giá bổ sung (Analyst + Critic)";
  let s6Dur = null;
  if (tFb || payload?.decision_mode === "deterministic_fallback") {
    s6Status = "fallback";
    s6Dur = tFb?.duration_ms ?? null;
    s6Summary = tFb?.summary || payload?.ai_fallback_reason || mAi?.output || "AI lỗi — Fallback sang Deterministic";
  } else if (mAi?.state === "error" || tAna?.status === "error" || tCri?.status === "error") {
    s6Status = "failed";
    s6Dur = tCri?.duration_ms ?? tAna?.duration_ms ?? null;
    s6Summary = mAi?.output || tCri?.summary || tAna?.summary || "AI Council gặp lỗi";
  } else if (mAi?.state === "skipped") {
    s6Status = "skipped";
    s6Summary = mAi.output || "Bỏ qua AI Council";
  } else if (mAi?.state === "done" || payload?.decision_mode === "ai_agent") {
    s6Status = "completed";
    const dSum = [tAna?.duration_ms, tCri?.duration_ms].filter((v) => v != null).reduce((a, b) => a + b, 0);
    s6Dur = dSum > 0 ? dSum : null;
    s6Summary = mAi?.output || tCri?.summary || tAna?.summary || "AI Council đã hoàn tất phản biện";
  } else if (mAi?.state === "running" || tAna?.status === "running" || tCri?.status === "running") {
    s6Status = "processing";
    s6Summary = tCri?.summary || tAna?.summary || mAi?.output || "Đang chạy AI Analyst & Critic…";
  } else if (findT("gate")) {
    s6Status = "skipped";
    s6Summary = aiProvider === "off" ? "AI Council đang tắt (Skipped)" : "Không đủ điều kiện gọi AI (Skipped)";
  }

  // 7. Final Gate
  const tGate = findT("gate");
  const mDec = methods.decision;
  let s7Status = "pending";
  let s7Summary = "Tổng hợp quyết định LONG / SHORT / NO TRADE";
  let s7CustomLabel = null;
  if (tGate) {
    if (tGate.status === "error") {
      s7Status = "failed";
    } else if (decision?.direction === "LONG" || decision?.direction === "SHORT") {
      s7Status = "completed";
      s7CustomLabel = decision.direction;
    } else if (tGate.status === "blocked" || decision?.direction === "NO TRADE") {
      s7Status = "rejected";
      s7CustomLabel = "NO TRADE";
    } else {
      s7Status = "completed";
    }
    s7Summary = tGate.summary || mDec?.output || s7Summary;
    const gateSym = String(payload?.symbol || "").toUpperCase();
    if (gateSym && s7Summary) {
      const gateMentions = String(s7Summary).toUpperCase().match(/\b[A-Z0-9]{2,10}USDT\b/g) || [];
      if (gateMentions.length > 0 && !gateMentions.includes(gateSym)) {
        s7Summary = `Quyết định ${s7CustomLabel || decision?.direction || "NO TRADE"} cho ${gateSym}`;
      }
    }
  } else if (mDec?.state === "running") {
    s7Status = "processing";
    s7Summary = "Đang kiểm chứng Gate cuối cùng…";
  } else if (s1Status === "failed") {
    s7Status = "failed";
    s7Summary = "Không thể ra quyết định do lỗi dữ liệu";
  }

  return [
    {
      id: "market_data",
      num: 1,
      title: "1. Market Data",
      shortDesc: "Dữ liệu Binance\nOHLCV · Funding · OI",
      icon: "database",
      status: s1Status,
      duration_ms: tMarket?.duration_ms ?? null,
      summary: s1Summary,
      details: tMarket?.details || null,
    },
    {
      id: "technical_analysis",
      num: 2,
      title: "2. Technical Analysis",
      shortDesc: "EMA · RSI · MACD\nVolume · Momentum",
      icon: "activity",
      status: s2Status,
      duration_ms: taDur,
      summary: s2Summary,
      details: null,
    },
    {
      id: "market_regime",
      num: 3,
      title: "3. Market Regime",
      shortDesc: "Phân loại xu hướng\nTrend / Range / Volatile",
      icon: "gauge",
      status: s3Status,
      duration_ms: tRegime?.duration_ms ?? null,
      summary: s3Summary,
      details: tRegime?.details || regime || null,
    },
    {
      id: "strategy_selector",
      num: 4,
      title: "4. Strategy Selector",
      shortDesc: "Chọn chiến lược\nphù hợp Regime",
      icon: "sliders",
      status: s4Status,
      duration_ms: tSel?.duration_ms ?? null,
      summary: s4Summary,
      details: tSel?.details || null,
    },
    {
      id: "deterministic_filter",
      num: 5,
      title: "5. Deterministic Filter",
      shortDesc: "Kiểm tra điều kiện\n& lọc tín hiệu",
      icon: "filter",
      status: s5Status,
      duration_ms: tDet?.duration_ms ?? null,
      summary: s5Summary,
      details: tDet?.details || null,
    },
    {
      id: "ai_council",
      num: 6,
      title: "6. AI Council",
      shortDesc: "Đánh giá AI\n(Analyst + Critic)",
      icon: "cpu",
      status: s6Status,
      duration_ms: s6Dur,
      summary: s6Summary,
      details: payload?.attempts?.length ? payload.attempts : null,
    },
    {
      id: "final_gate",
      num: 7,
      title: "7. Final Gate",
      shortDesc: "LONG / SHORT\nhoặc NO TRADE",
      icon: "flag",
      status: s7Status,
      customLabel: s7CustomLabel,
      duration_ms: tGate?.duration_ms ?? null,
      summary: s7Summary,
      details: decision || null,
    },
  ];
}

function renderNodeDetailPanel(nodes) {
  const host = $("si-node-detail");
  if (!host) return;
  if (!siState.selectedNodeId) {
    host.hidden = true;
    host.replaceChildren();
    return;
  }
  const node = nodes.find((n) => n.id === siState.selectedNodeId);
  if (!node) {
    host.hidden = true;
    return;
  }
  const meta = SI_STATUS_META[node.status] || SI_STATUS_META.pending;
  const label = node.customLabel || meta.label;
  host.hidden = false;
  const head = el("div", null, "si-node-detail-head");
  const titleWrap = el("div", null, "decision-title");
  titleWrap.append(
    el("strong", node.title),
    el("span", label, `badge ${node.status === "completed" ? "done" : node.status === "failed" ? "error" : node.status === "processing" ? "agent" : node.status === "fallback" || node.status === "rejected" ? "blocked" : ""}`),
  );
  if (node.duration_ms != null) titleWrap.append(el("span", fmtDurationMs(node.duration_ms), "step-meta"));
  const closeBtn = button("Đóng", () => {
    siState.selectedNodeId = null;
    renderNodeDetailPanel(nodes);
    for (const btn of $("si-pipeline-nodes")?.children || []) {
      btn.classList.remove("is-selected");
    }
  }, "secondary si-btn-sm");
  head.append(titleWrap, closeBtn);
  const body = el("div", node.summary || "Chưa có thông tin chi tiết.", "si-node-detail-body");
  host.replaceChildren(head, body);
  if (node.details) {
    host.append(detail("Dữ liệu chi tiết bước xử lý", node.details));
  }
}

function renderLiveSignalPipeline(symbol, nodes, {isProcessing = false, totalDurationMs = null} = {}) {
  const cardEl = $("si-pipeline-card");
  const host = $("si-pipeline-nodes");
  const symEl = $("si-pipe-symbol");
  const elapsedEl = $("si-pipe-elapsed");
  const badgeEl = $("si-pipe-status-badge");
  const barEl = $("si-pipe-bar");
  const progEl = $("si-pipe-progress-text");
  if (!host) return;

  if (symEl) symEl.textContent = symbol || "—";
  if (cardEl) cardEl.classList.toggle("is-processing", isProcessing);

  const executedCount = nodes.filter((n) => ["completed", "rejected", "fallback"].includes(n.status)).length;
  const skippedCount = nodes.filter((n) => n.status === "skipped").length;
  const failedCount = nodes.filter((n) => n.status === "failed").length;
  const processingNode = nodes.find((n) => n.status === "processing");

  if (badgeEl) {
    if (isProcessing || processingNode) {
      badgeEl.textContent = "Đang xử lý…";
      badgeEl.className = "badge agent";
    } else if (failedCount > 0) {
      badgeEl.textContent = "Có lỗi";
      badgeEl.className = "badge error";
    } else if (executedCount > 0) {
      badgeEl.textContent = "Hoàn tất";
      badgeEl.className = "badge done";
    } else {
      badgeEl.textContent = "Chờ dữ liệu";
      badgeEl.className = "badge";
    }
  }

  if (elapsedEl) {
    if (totalDurationMs != null) {
      elapsedEl.textContent = fmtDurationMs(totalDurationMs);
    } else {
      const sumMs = nodes.reduce((acc, n) => acc + (Number(n.duration_ms) || 0), 0);
      elapsedEl.textContent = sumMs > 0 ? fmtDurationMs(sumMs) : (isProcessing ? "Đang đo…" : "—");
    }
  }

  const sig = JSON.stringify(nodes.map((n) => [n.id, n.status, n.duration_ms, n.customLabel, n.summary])) + "|" + siState.selectedNodeId;
  if (sig !== siState.lastNodesSig) {
    siState.lastNodesSig = sig;
    host.replaceChildren(...nodes.map((node) => {
      const meta = SI_STATUS_META[node.status] || SI_STATUS_META.pending;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `si-node${siState.selectedNodeId === node.id ? " is-selected" : ""}`;
      btn.dataset.status = node.status;
      btn.setAttribute("role", "listitem");
      btn.title = `${node.title}: ${node.summary || meta.label}`;
      btn.addEventListener("click", () => {
        siState.selectedNodeId = siState.selectedNodeId === node.id ? null : node.id;
        for (const child of host.children) {
          child.classList.toggle("is-selected", child === btn && siState.selectedNodeId === node.id);
        }
        renderNodeDetailPanel(nodes);
      });

      const icoWrap = el("div", null, "si-node-ico");
      icoWrap.append(siSvg(node.icon));
      if (node.status !== "pending") {
        icoWrap.append(el("span", meta.glyph, "si-node-check"));
      }

      const nameEl = el("div", node.title, "si-node-name");
      const descEl = el("div", node.shortDesc.replace(/\n/g, " · "), "si-node-desc");
      const foot = el("div", null, "si-node-foot");
      foot.append(el("span", node.customLabel || meta.label, "si-node-status"));
      const timeTxt = node.duration_ms != null
        ? fmtDurationMs(node.duration_ms)
        : node.status === "skipped"
          ? "Bỏ qua"
          : node.status === "processing"
            ? "Đang chạy…"
            : "—";
      foot.append(el("span", timeTxt, "si-node-time"));

      btn.append(icoWrap, nameEl, descEl, foot);
      return btn;
    }));
    renderNodeDetailPanel(nodes);
  }

  if (barEl) barEl.style.width = `${Math.round((executedCount / 7) * 100)}%`;
  if (progEl) {
    progEl.textContent = skippedCount > 0 && !processingNode
      ? `${executedCount} / 7 (${skippedCount} bỏ qua)`
      : `${executedCount} / 7`;
  }
}

function updateLivePipelineFromManualJob(steps) {
  const sym = ($("analysis-symbol")?.value || siState.selectedSymbol || "BTCUSDT").trim().toUpperCase();
  const stillRunning = (steps || []).some((s) => s.status === "running");
  siState.manualJob = stillRunning ? {symbol: sym, steps} : null;
  siState.selectedSymbol = sym;
  const nodes = buildSevenStepPipeline({
    manualSteps: steps,
    aiProvider: siState.latestCycle?.ai_provider || "off",
  });
  renderLiveSignalPipeline(sym, nodes, {isProcessing: stillRunning});
}

function renderSiMetricCards(data) {
  const rows = data.results || [];
  const totalSymbols = (data.symbols || []).length;
  const scanning = Boolean(data.state === "running" && !data.cycle_error && data.last_cycle_started > (data.last_cycle_finished || 0));
  const useLastSummary = !scanning && rows.length === 0 && Boolean(data.last_cycle);
  const tradeCount = useLastSummary
    ? Number(data.last_cycle.pending || 0)
    : rows.filter((r) => r.direction === "LONG" || r.direction === "SHORT").length;
  const candidateCount = useLastSummary
    ? Number(data.last_cycle.candidates || 0)
    : rows.filter((r) => (r.plans_count || 0) > 0 || r.direction === "LONG" || r.direction === "SHORT").length;
  const scannedCount = useLastSummary
    ? Number(data.last_cycle.scanned || 0)
    : rows.filter((r) => !r.error).length;
  const denom = Math.max(1, useLastSummary ? scannedCount : rows.length);
  const ratePct = (useLastSummary ? scannedCount : rows.length) > 0
    ? Math.round((tradeCount / denom) * 100)
    : 0;

  if ($("si-metric-signals")) $("si-metric-signals").textContent = String(tradeCount).padStart(2, "0");
  if ($("si-metric-candidates")) $("si-metric-candidates").textContent = String(candidateCount).padStart(2, "0");
  if ($("si-metric-scanned")) $("si-metric-scanned").textContent = `${scannedCount} / ${totalSymbols}`;
  if ($("si-metric-rate")) $("si-metric-rate").textContent = `${ratePct}%`;
  if ($("si-metric-rate-bar")) $("si-metric-rate-bar").style.width = `${ratePct}%`;
}

function siDirectionBadge(direction) {
  const arrow = direction === "LONG" ? "↗ " : direction === "SHORT" ? "↘ " : "";
  return el("span", `${arrow}${direction || "—"}`, `badge ${dirBadgeCls(direction)}`);
}

function siSignalStatusInfo(row, isScanningCurrent, isWaiting) {
  if (isScanningCurrent) return {label: "Đang phân tích", cls: "agent"};
  if (isWaiting) return {label: "Chờ quét", cls: ""};
  if (row?.error) return {label: "Lỗi", cls: "error"};
  if (!row || row.direction === "NO TRADE") return {label: "Không có", cls: ""};
  if (row.expires_at != null && Date.now() >= row.expires_at) return {label: "Hết hạn", cls: "blocked"};
  return {label: "Sẵn sàng", cls: "done"};
}

function buildSiTableRows(data) {
  const symbols = data.symbols || [];
  const results = data.results || [];
  const scanning = Boolean(data.state === "running" && !data.cycle_error && data.last_cycle_started > (data.last_cycle_finished || 0));
  const resultBySym = new Map(results.map((r) => [r.symbol, r]));
  const seen = new Set();
  const merged = [];

  for (const sym of symbols) {
    seen.add(sym);
    const row = resultBySym.get(sym);
    merged.push({
      symbol: sym,
      ...(row || {}),
      isScanningCurrent: scanning && data.current?.symbol === sym,
      isWaiting: scanning && !row && data.current?.symbol !== sym,
    });
  }
  for (const row of results) {
    if (!seen.has(row.symbol)) {
      merged.push({
        ...row,
        isScanningCurrent: scanning && data.current?.symbol === row.symbol,
        isWaiting: false,
      });
    }
  }

  let filtered = merged;
  if (siState.filterDir === "TRADE") {
    filtered = filtered.filter((r) => r.direction === "LONG" || r.direction === "SHORT");
  } else if (siState.filterDir) {
    filtered = filtered.filter((r) => r.direction === siState.filterDir);
  }

  if (siState.sortBy === "rr") {
    filtered = [...filtered].sort((a, b) => (Number(b.risk_reward) || -1) - (Number(a.risk_reward) || -1));
  } else if (siState.sortBy === "expiry") {
    filtered = [...filtered].sort((a, b) => (Number(a.expires_at) || Infinity) - (Number(b.expires_at) || Infinity));
  }
  return filtered;
}

function renderSiSignalTable(data) {
  const host = $("si-signal-table");
  if (!host) return;
  const allRows = buildSiTableRows(data);
  const total = allRows.length;
  const maxPage = Math.max(0, Math.ceil(total / siState.pageSize) - 1);
  if (siState.page > maxPage) siState.page = maxPage;
  const start = siState.page * siState.pageSize;
  const pageRows = allRows.slice(start, start + siState.pageSize);

  if ($("si-table-summary")) {
    $("si-table-summary").textContent = total
      ? `Hiển thị ${start + 1}–${start + pageRows.length} / ${total} mã`
      : "Không có mã nào khớp bộ lọc";
  }
  if ($("si-page-info")) $("si-page-info").textContent = `${siState.page + 1} / ${maxPage + 1}`;
  if ($("si-page-prev")) $("si-page-prev").disabled = siState.page <= 0;
  if ($("si-page-next")) $("si-page-next").disabled = siState.page >= maxPage;

  if (!pageRows.length) {
    host.replaceChildren(el("div", "Chưa có tín hiệu nào khớp bộ lọc.", "empty-state"));
    return;
  }

  const tbl = document.createElement("table");
  tbl.className = "si-table";
  const thead = document.createElement("thead");
  const headTr = document.createElement("tr");
  for (const label of ["Coin", "Hướng", "Tin cậy", "R/R", "Regime", "Trạng thái", "Hết hạn", "Thao tác"]) {
    const th = el("th", label);
    th.scope = "col";
    headTr.append(th);
  }
  thead.append(headTr);
  const tbody = document.createElement("tbody");

  for (const row of pageRows) {
    const cached = row.id ? siState.recordCache.get(row.id)?.payload : null;
    const rowConf = row.confidence ?? cached?.decision?.confidence ?? null;
    const rowRr = row.risk_reward ?? cached?.decision?.risk_reward ?? null;
    const rowRegime = row.regime ?? cached?.regime?.regime ?? null;

    const tr = document.createElement("tr");
    if (siState.selectedSymbol === row.symbol) tr.classList.add("is-selected");
    tr.tabIndex = 0;
    tr.setAttribute("aria-label", `Xem chi tiết tín hiệu ${row.symbol}`);
    tr.addEventListener("click", () => selectSignalSymbol(row.symbol, row.id));
    tr.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        selectSignalSymbol(row.symbol, row.id);
      }
    });

    const coinWrap = el("div", null, "si-coin-cell");
    coinWrap.append(
      el("span", row.symbol.replace(/USDT$/, "").slice(0, 3), "si-coin-avatar"),
      el("span", row.symbol),
    );
    const tdCoin = document.createElement("td");
    tdCoin.append(coinWrap);

    const tdDir = document.createElement("td");
    tdDir.append(row.direction ? siDirectionBadge(row.direction) : el("span", row.isScanningCurrent ? "Đang quét" : "—", "badge"));

    const tdConf = document.createElement("td");
    const isTradeDir = row.direction === "LONG" || row.direction === "SHORT";
    if (rowConf) {
      const confCls = !isTradeDir ? "badge" : rowConf === "HIGH" ? "badge done" : "badge blocked";
      tdConf.append(el("span", rowConf, confCls));
    } else {
      tdConf.append(document.createTextNode("—"));
    }

    const tdRr = document.createElement("td");
    tdRr.textContent = rowRr != null ? `${dec(rowRr, 2)}R` : "—";
    const tdRegime = document.createElement("td");
    tdRegime.textContent = rowRegime || "—";

    const stInfo = siSignalStatusInfo(row, row.isScanningCurrent, row.isWaiting);
    const tdState = document.createElement("td");
    tdState.append(el("span", stInfo.label, `badge ${stInfo.cls}`));

    const tdExp = document.createElement("td");
    if (row.direction && row.direction !== "NO TRADE" && row.expires_at != null) {
      const rem = row.expires_at - Date.now();
      tdExp.textContent = rem > 0 ? fmtClockHms(rem) : "Hết hạn";
      tdExp.dataset.siExpiry = String(row.expires_at);
    } else {
      tdExp.textContent = "—";
    }

    const tdAction = document.createElement("td");
    const viewBtn = button("Xem", (e) => {
      e.stopPropagation();
      selectSignalSymbol(row.symbol, row.id);
    }, "secondary si-btn-sm");
    tdAction.append(viewBtn);

    tr.append(tdCoin, tdDir, tdConf, tdRr, tdRegime, tdState, tdExp, tdAction);
    tbody.append(tr);
  }

  tbl.append(thead, tbody);
  host.replaceChildren(tbl);
}

async function fetchSiMarketSnapshot(symbol) {
  const cached = siState.marketCache.get(symbol);
  if (cached && Date.now() - cached.ts < 30_000) return cached.data;
  const data = await api("market/" + encodeURIComponent(symbol));
  siState.marketCache.set(symbol, {ts: Date.now(), data});
  return data;
}

function renderSiChartArea(symbol, payload) {
  const box = $("si-chart-box");
  if (!box) return;
  const tab = siState.chartTab || "chart";
  if (tab === "chart") {
    const canvas = document.createElement("canvas");
    canvas.id = "si-detail-canvas";
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", `Biểu đồ nến ${symbol}`);
    box.replaceChildren(canvas);
    fetchSiMarketSnapshot(symbol).then((mkt) => {
      if (siState.selectedSymbol !== symbol || siState.chartTab !== "chart") return;
      const frame = mkt?.timeframes?.[siState.chartTf] || mkt?.timeframes?.["15m"] || mkt?.timeframes?.["1h"];
      const allCandles = frame?.candles || [];
      if (!allCandles.length) {
        box.replaceChildren(el("div", "Chưa có dữ liệu nến từ Binance.", "empty-state"));
        return;
      }
      requestAnimationFrame(() => {
        if (siState.selectedSymbol !== symbol || siState.chartTab !== "chart") return;
        draw(canvas, allCandles.slice(-72), {
          allCandles,
          indicators: frame.indicators,
          showEma: true,
          showSR: true,
        });
      });
    }).catch((err) => {
      if (siState.selectedSymbol === symbol && siState.chartTab === "chart") {
        box.replaceChildren(el("div", err.message || "Không tải được biểu đồ.", "empty-state"));
      }
    });
    return;
  }

  const frames = payload?.snapshot?.timeframes || siState.marketCache.get(symbol)?.data?.timeframes;
  const futures = payload?.snapshot?.futures || siState.marketCache.get(symbol)?.data?.futures;
  if (!frames && tab !== "futures") {
    box.replaceChildren(el("div", "Đang tải dữ liệu đa khung…", "empty-state"));
    fetchSiMarketSnapshot(symbol).then(() => {
      if (siState.selectedSymbol === symbol && siState.chartTab === tab) renderSiChartArea(symbol, payload);
    }).catch(() => {});
    return;
  }

  const wrap = el("div", null, "si-tab-data");
  const tfList = ["1d", "4h", "1h", "15m"].filter((tf) => frames?.[tf]);
  if (tab === "ema") {
    wrap.append(table(
      ["Khung", "Giá đóng", "EMA 20", "EMA 50", "EMA 200", "Xu hướng"],
      tfList.map((tf) => {
        const i = frames[tf].indicators || {};
        return [tf.toUpperCase(), price(i.close), price(i.ema20), price(i.ema50), price(i.ema200), el("span", trend(i.trend), trendCls(i.trend))];
      }),
    ));
  } else if (tab === "rsi") {
    wrap.append(table(
      ["Khung", "RSI 14", "Hỗ trợ", "Kháng cự"],
      tfList.map((tf) => {
        const i = frames[tf].indicators || {};
        return [tf.toUpperCase(), dec(i.rsi14, 2), price(i.support), price(i.resistance)];
      }),
    ));
  } else if (tab === "macd") {
    wrap.append(table(
      ["Khung", "MACD", "Signal", "Histogram"],
      tfList.map((tf) => {
        const i = frames[tf].indicators || {};
        return [tf.toUpperCase(), num(i.macd), num(i.macd_signal), num(i.macd_histogram)];
      }),
    ));
  } else if (tab === "volume") {
    wrap.append(table(
      ["Khung", "Volume", "Vol / MA20", "ATR 14"],
      tfList.map((tf) => {
        const i = frames[tf].indicators || {};
        return [tf.toUpperCase(), dec(i.volume, 2), `${dec(i.volume_ratio, 2)}x`, price(i.atr14)];
      }),
    ));
  } else if (tab === "futures") {
    const f = futures || {};
    wrap.append(definitions([
      ["Mark price", price(f.funding?.mark_price)],
      ["Funding rate", pct(f.funding?.rate, 4)],
      ["Open Interest", dec(f.open_interest?.quantity, 2)],
      ["Thay đổi OI 15m", pct(f.oi_context?.oi_change, 2)],
      ["Taker Buy Share", pct(f.taker?.buy_share, 2)],
      ["Lệch sổ lệnh", pct(f.order_book?.imbalance, 2)],
    ]));
  }
  box.replaceChildren(wrap);
}

function updateSiExpiryCountdowns() {
  const now = Date.now();
  for (const cell of document.querySelectorAll("[data-si-expiry]")) {
    const exp = Number(cell.dataset.siExpiry);
    if (!Number.isFinite(exp)) continue;
    const rem = exp - now;
    cell.textContent = rem > 0 ? fmtClockHms(rem) : "Hết hạn";
  }
  const detailBar = $("si-detail-expiry");
  if (detailBar && detailBar.dataset.expiresAt) {
    const exp = Number(detailBar.dataset.expiresAt);
    const rem = exp - now;
    const leftSpan = el("span");
    if (rem <= 0) {
      detailBar.classList.add("expired");
      leftSpan.append("Hiệu lực: ", el("strong", "Expired"));
      detailBar.replaceChildren(leftSpan, el("span", `Đã hết hạn lúc ${time(exp)}`));
    } else {
      detailBar.classList.remove("expired");
      leftSpan.append("Hiệu lực còn: ", el("strong", fmtClockHms(rem)));
      detailBar.replaceChildren(leftSpan, el("span", `Hết hạn lúc ${time(exp)}`));
    }
  }
}

function renderSiDetailPanel(record) {
  const host = $("si-detail-body");
  if (!host) return;
  siState.activeDetailRecord = record;
  if (!record || !record.payload) {
    host.replaceChildren(el("div", "Chọn một coin trong Bảng tín hiệu để xem phân tích chi tiết.", "empty-state"));
    return;
  }
  const res = record.payload;
  if (siState.selectedSymbol && res.symbol && res.symbol !== siState.selectedSymbol) return;
  const d = res.decision || {};
  const frames = res.snapshot?.timeframes || {};
  const ind15 = frames["15m"]?.indicators || {};
  const ind1h = frames["1h"]?.indicators || {};
  const ind4h = frames["4h"]?.indicators || {};
  const regime = res.regime || {};
  const metrics = regime.metrics || {};
  const isLong = d.direction === "LONG";
  const isShort = d.direction === "SHORT";

  const nodes = [];

  // 1. Coin Header
  const head = el("div", null, "si-detail-head");
  const coinWrap = el("div", null, "si-detail-coin");
  coinWrap.append(
    el("span", res.symbol.replace(/USDT$/, "").slice(0, 3), "si-coin-avatar lg"),
    (() => {
      const t = document.createElement("div");
      t.append(el("h2", res.symbol), el("span", `${res.venue || "Binance USDⓈ-M"} · ${res.model || "Deterministic Core"}`));
      return t;
    })(),
  );
  const headActions = el("div", null, "si-detail-actions");
  if (record.id) {
    const recLink = el("a", "Hồ sơ", "btn-link compact");
    recLink.href = "#record/" + encodeURIComponent(record.id);
    recLink.title = "Mở bản ghi phân tích đầy đủ";
    headActions.append(recLink);
  }
  headActions.append(siDirectionBadge(d.direction));
  head.append(coinWrap, headActions);
  nodes.push(head);

  // 2. Real Breakdown Ring + 5 Bars (no fake score)
  const qGrid = el("div", null, "si-quality-grid");
  const ring = el("div", null, `si-ring ${isLong ? "long" : isShort ? "short" : ""}`);
  ring.append(
    el("strong", d.risk_reward != null ? `${dec(d.risk_reward, 2)}R` : "NO TRADE"),
    el("span", d.confidence ? `Tin cậy: ${d.confidence}` : (regime.regime || "—")),
  );

  const aligned = ind4h.trend && ind1h.trend && ind4h.trend === ind1h.trend;
  const breakdown = el("div", null, "si-breakdown");
  const bars = [
    ["Trend (4H/1H)", aligned ? 100 : 50, aligned ? "" : "warn", `${ind4h.trend || "—"} / ${ind1h.trend || "—"}`],
    ["RSI 15m", Math.max(0, Math.min(100, Number(ind15.rsi14) || 0)), (ind15.rsi14 > 70 || ind15.rsi14 < 30) ? "warn" : "", ind15.rsi14 != null ? dec(ind15.rsi14, 1) : "—"],
    ["Vol / MA20", Math.max(0, Math.min(100, (Number(ind15.volume_ratio) || 0) * 40)), (ind15.volume_ratio || 0) >= 1 ? "" : "neutral", ind15.volume_ratio != null ? `${dec(ind15.volume_ratio, 2)}x` : "—"],
    ["ADX 1H (Regime)", Math.max(0, Math.min(100, (Number(metrics.adx_1h) || 0) * 2)), regime.tradable ? "" : "warn", metrics.adx_1h != null ? `${dec(metrics.adx_1h, 1)} · ${regime.regime || ""}` : (regime.regime || "—")],
    ["Risk / Reward", Math.max(0, Math.min(100, (Number(d.risk_reward) || 0) * 25)), d.risk_reward >= 1.5 ? "" : "neutral", d.risk_reward != null ? `${dec(d.risk_reward, 2)}R` : "—"],
  ];
  for (const [label, pctVal, cls, valTxt] of bars) {
    const row = el("div", null, "si-bar-row");
    const track = el("div", null, "si-bar-track");
    const fill = el("div", null, `si-bar-fill ${cls}`);
    fill.style.width = `${Math.round(pctVal)}%`;
    track.append(fill);
    row.append(el("span", label), track, el("strong", valTxt));
    breakdown.append(row);
  }
  qGrid.append(ring, breakdown);
  nodes.push(qGrid);

  // 3. Trade Levels
  const levels = el("div", null, "si-levels-row");
  for (const [cls, lbl, val] of [
    ["rr", "R/R", d.risk_reward != null ? dec(d.risk_reward, 2) : "—"],
    ["entry", "Entry", d.entry != null ? price(d.entry) : "—"],
    ["sl", "Stop Loss", d.stop != null ? price(d.stop) : "—"],
    ["tp", "Take Profit", d.target != null ? price(d.target) : "—"],
  ]) {
    const box = el("div", null, `si-level-box ${cls}`);
    box.append(el("span", lbl), el("strong", val));
    levels.append(box);
  }
  nodes.push(levels);

  // 4. Signal Expiration
  if (d.expires_at != null && d.direction !== "NO TRADE") {
    const expBar = el("div", null, "si-expiry-bar");
    expBar.id = "si-detail-expiry";
    expBar.dataset.expiresAt = String(d.expires_at);
    nodes.push(expBar);
  }

  // 5. Chart Area (6 Tabs + 4 Timeframes)
  const chartHead = el("div", null, "si-chart-head");
  const chartTabs = el("div", null, "si-chart-tabs");
  chartTabs.setAttribute("role", "tablist");
  for (const [tabId, tabLabel] of [
    ["chart", "Chart"],
    ["ema", "EMA"],
    ["rsi", "RSI"],
    ["macd", "MACD"],
    ["volume", "Volume"],
    ["futures", "Futures"],
  ]) {
    const tabBtn = button(tabLabel, () => {
      siState.chartTab = tabId;
      for (const child of chartTabs.children) {
        child.setAttribute("aria-selected", String(child === tabBtn));
      }
      renderSiChartArea(res.symbol, res);
    });
    tabBtn.setAttribute("role", "tab");
    tabBtn.setAttribute("aria-selected", String(siState.chartTab === tabId));
    chartTabs.append(tabBtn);
  }
  const tfPills = el("div", null, "si-tf-pills");
  tfPills.setAttribute("role", "group");
  tfPills.setAttribute("aria-label", "Khung thời gian biểu đồ");
  for (const tfKey of ["15m", "1h", "4h", "1d"]) {
    const tfBtn = button(tfKey.toUpperCase(), () => {
      siState.chartTf = tfKey;
      for (const child of tfPills.children) {
        child.setAttribute("aria-pressed", String(child === tfBtn));
      }
      if (siState.chartTab !== "chart") {
        siState.chartTab = "chart";
        for (const child of chartTabs.children) {
          child.setAttribute("aria-selected", String(child.textContent === "Chart"));
        }
      }
      renderSiChartArea(res.symbol, res);
    });
    tfBtn.setAttribute("aria-pressed", String(siState.chartTf === tfKey));
    tfPills.append(tfBtn);
  }
  chartHead.append(chartTabs, tfPills);
  const chartBox = el("div", null, "si-chart-box");
  chartBox.id = "si-chart-box";
  nodes.push(chartHead, chartBox);

  // 6. Analysis & Reasons + Trade Plan
  const bottom = el("div", null, "si-bottom-grid");
  const reasonsBox = el("div", null, "si-sub-box");
  reasonsBox.append(el("h3", "Phân tích & Lý do"));
  const ul = el("ul", null, "si-reason-list");
  const curSym = String(res.symbol || "").toUpperCase();
  const isCrossSymbolMismatch = (txt) => {
    const upper = String(txt || "").toUpperCase();
    const mentions = upper.match(/\b[A-Z0-9]{2,10}USDT\b/g) || [];
    return mentions.length > 0 && curSym && !mentions.includes(curSym);
  };
  const seenReasons = new Set();
  const reasonItems = [];
  const rawCandidates = [
    ...(d.ai_thesis ? [d.ai_thesis] : []),
    ...(d.entry_condition ? [`Kích hoạt: ${d.entry_condition}`] : []),
    ...(d.unresolved_issues || []),
    ...(d.selector_notes || []),
    ...(regime.reasons || []),
  ];
  for (const raw of rawCandidates) {
    const txt = String(raw || "").trim();
    if (!txt || isCrossSymbolMismatch(txt)) continue;
    const key = txt.toLowerCase();
    if (seenReasons.has(key)) continue;
    seenReasons.add(key);
    reasonItems.push(txt);
    if (reasonItems.length >= 5) break;
  }
  if (!reasonItems.length && res.summary) {
    const fallbackSum = stripFallbackPrefix(res.summary);
    if (!isCrossSymbolMismatch(fallbackSum)) reasonItems.push(fallbackSum);
  }
  if (!reasonItems.length && regime.regime) {
    reasonItems.push(`Trạng thái thị trường hiện tại: ${regime.regime} (${regime.tradable ? "Có thể giao dịch" : "Không đủ điều kiện mở lệnh"}).`);
  }
  for (const txt of reasonItems) {
    const li = document.createElement("li");
    li.append(el("span", isLong || isShort ? "✓" : "•"), el("span", txt));
    ul.append(li);
  }
  reasonsBox.append(ul);

  const planBox = el("div", null, "si-sub-box");
  planBox.append(el("h3", "Ngữ cảnh thực thi"));
  const execText = executionLabel(record.execution) || (d.direction === "NO TRADE" ? "Đứng ngoài" : "Chưa khớp lệnh");
  const condText = d.entry_condition ? String(d.entry_condition) : (d.direction === "NO TRADE" ? "Không kích hoạt lệnh mới" : "Theo dõi xác nhận nến 15m");
  planBox.append(definitions([
    ["Thực thi Trader", execText],
    ["Trạng thái Regime", `${regime.regime || "—"}${regime.tradable === false ? " (Chặn mở mới)" : ""}`],
    ["Khung chuẩn", String(siState.chartTf || "15m").toUpperCase()],
    ["Điều kiện kích hoạt", condText],
    ["Cập nhật lúc", time(res.created_at || record.created_at)],
  ]));
  bottom.append(reasonsBox, planBox);
  nodes.push(bottom);

  // 7. Fixed disclaimer
  nodes.push(el(
    "div",
    "LONG hoặc SHORT là tín hiệu phân tích, không đồng nghĩa hệ thống đã vào lệnh. Việc thực thi lệnh thuộc quy trình Trader riêng và phải tuân thủ các điều kiện xác nhận của hệ thống.",
    "si-fixed-notice",
  ));

  host.replaceChildren(...nodes);
  updateSiExpiryCountdowns();
  renderSiChartArea(res.symbol, res);
}

async function selectSignalSymbol(symbol, knownRecordId = null) {
  if (!symbol) return;
  const changed = siState.selectedSymbol !== symbol;
  siState.selectedSymbol = symbol;
  if ($("analysis-symbol") && changed) $("analysis-symbol").value = symbol;
  if (siState.latestCycle) renderSiSignalTable(siState.latestCycle);

  const data = siState.latestCycle;
  const scanning = Boolean(data?.state === "running" && !data?.cycle_error && data?.last_cycle_started > (data?.last_cycle_finished || 0));
  const row = data?.results?.find((r) => r.symbol === symbol);
  const recordId = knownRecordId || row?.id || siState.symbolLatestId.get(symbol) || null;
  const detailKey = `${symbol}:${recordId || "none"}`;

  if (scanning && data?.current?.symbol === symbol) {
    const nodes = buildSevenStepPipeline({liveCurrent: data.current, aiProvider: data.ai_provider});
    renderLiveSignalPipeline(symbol, nodes, {isProcessing: true});
    return;
  }

  if (recordId && siState.recordCache.has(recordId)) {
    const rec = siState.recordCache.get(recordId);
    const nodes = buildSevenStepPipeline({payload: rec.payload, aiProvider: data?.ai_provider});
    renderLiveSignalPipeline(symbol, nodes, {isProcessing: false, totalDurationMs: rec.payload?.duration_ms ?? null});
    if (siState.renderedDetailKey !== detailKey) {
      siState.renderedDetailKey = detailKey;
      renderSiDetailPanel(rec);
    }
    return;
  }

  if (scanning && !row) {
    const nodes = buildSevenStepPipeline({aiProvider: data?.ai_provider});
    renderLiveSignalPipeline(symbol, nodes, {isProcessing: false});
  }

  if (siState.detailFetchKey === detailKey) return;
  siState.detailFetchKey = detailKey;
  if (changed && $("si-detail-body")) {
    $("si-detail-body").replaceChildren(skeletonBlock(4));
  }
  try {
    let targetId = recordId;
    if (!targetId) {
      const [latest] = await api(`history?kind=analysis&limit=1&symbol=${encodeURIComponent(symbol)}`);
      targetId = latest?.id || null;
    }
    if (siState.selectedSymbol !== symbol) return;
    if (!targetId) {
      siState.renderedDetailKey = detailKey;
      renderLiveSignalPipeline(symbol, buildSevenStepPipeline({aiProvider: data?.ai_provider}), {isProcessing: false});
      renderSiDetailPanel(null);
      return;
    }
    siState.symbolLatestId.set(symbol, targetId);
    const rec = await api("history/" + encodeURIComponent(targetId));
    siState.recordCache.set(targetId, rec);
    if (siState.selectedSymbol !== symbol) return;
    siState.renderedDetailKey = `${symbol}:${targetId}`;
    const nodes = buildSevenStepPipeline({payload: rec.payload, aiProvider: data?.ai_provider});
    renderLiveSignalPipeline(symbol, nodes, {isProcessing: false, totalDurationMs: rec.payload?.duration_ms ?? null});
    renderSiDetailPanel(rec);
  } catch (err) {
    if (siState.selectedSymbol === symbol && $("si-detail-body")) {
      $("si-detail-body").replaceChildren(el("div", err.message || "Không tải được chi tiết tín hiệu.", "empty-state"));
    }
  } finally {
    if (siState.detailFetchKey === detailKey) siState.detailFetchKey = "";
  }
}

function renderSignalIntelligence(data, scanning) {
  siState.latestCycle = data;
  for (const row of data.results || []) {
    if (row.id) siState.symbolLatestId.set(row.symbol, row.id);
  }

  const updEl = $("si-last-updated");
  if (updEl) {
    const ts = data.last_cycle_finished || data.last_cycle_started || null;
    updEl.textContent = ts ? `Cập nhật: ${time(ts)} · 15m` : "Cập nhật: — · 15m";
  }

  const stateEl = $("cycle-state");
  if (stateEl) {
    stateEl.classList.toggle("is-running", scanning && !data.cycle_error);
    stateEl.classList.toggle("is-error", Boolean(data.cycle_error));
  }

  renderSiMetricCards(data);

  if (!siState.selectedSymbol) {
    const firstTrade = (data.results || []).find((r) => r.direction === "LONG" || r.direction === "SHORT");
    siState.selectedSymbol = firstTrade?.symbol || data.current?.symbol || (data.symbols || [])[0] || "BTCUSDT";
  }

  renderSiSignalTable(data);

  if (location.hash === "#analysis") {
    if (siState.manualJob && siState.manualJob.symbol === siState.selectedSymbol) {
      renderLiveSignalPipeline(siState.selectedSymbol, buildSevenStepPipeline({
        manualSteps: siState.manualJob.steps,
        aiProvider: data.ai_provider,
      }), {isProcessing: true});
    } else {
      selectSignalSymbol(siState.selectedSymbol);
    }
  }
}

function syncSiExpiryTimer(active) {
  if (siState.expiryTimer) {
    clearInterval(siState.expiryTimer);
    siState.expiryTimer = null;
  }
  if (active) {
    siState.expiryTimer = setInterval(updateSiExpiryCountdowns, 1000);
  }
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
      record.kind === "analysis" ? analysisResult(result)
        : record.kind === "backtest" ? backtestResult(result, {source: "history", savedAt: record.created_at, recordId: id})
        : [card("Thông báo", detail("Bản ghi", result))]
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
