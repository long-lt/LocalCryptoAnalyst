"use strict";
// Decision card, AI pipeline trace, scanner, backtest, history and skills.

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
  head.append(titleWrap, el("span", time(result.snapshot?.as_of ?? result.started_at), "step-meta"));
  box.append(head);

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
    if (step.duration_ms != null) meta.append(el("span", `${dec(step.duration_ms / 1000, 1)}s`));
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
  const execution = executionLabel(result.execution);
  if (execution) nodes.push(card("Thực thi paper", el("p", execution)));
  if (a || r) {
    const pair = el("div", null, "pair");
    const evidenceNode = a?.supporting_evidence?.length
      ? (() => {
          const wrap = el("div", null, "step-tags");
          for (const item of a.supporting_evidence) wrap.append(el("span", item, "badge"));
          return wrap;
        })()
      : "—";
    const analystCard = card("Analyst", el("p", a?.thesis || "—"), definitions([
      ["Đề xuất", a?.direction ? el("span", a.direction, `badge ${dirBadgeCls(a.direction)}`) : "—"],
      ["Luận điểm đối lập", a?.counter_thesis],
      ["Kích hoạt", a?.activation],
      ["Vô hiệu hóa", a?.invalidation],
      ["Nguồn dữ liệu", evidenceNode],
    ]));

    const reviewerHead = el("div", null, "decision-title");
    reviewerHead.append(
      el("h2", "Reviewer"),
      r?.verdict ? el("span", r.verdict, `badge ${verdictBadgeCls(r.verdict)}`) : el("span", "—"),
    );
    const reviewerCard = el("article");
    reviewerCard.append(reviewerHead, definitions([
      ["Vấn đề chặn", r?.blocking_issues?.join(" · ") || "—"],
      ["Lưu ý", r?.non_blocking_issues?.join(" · ") || "—"],
      ["Luận điểm đối lập", r?.counter_thesis],
      ["Điều chỉnh", r?.corrections?.join(" · ") || "—"],
    ]));
    pair.append(analystCard, reviewerCard);
    const discussion = el("details");
    discussion.append(el("summary", "Xem Analyst và Reviewer"), pair);
    for (const turn of result.turns || []) discussion.append(renderAgentTurn(turn));
    nodes.push(discussion);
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

function contractExplanation(item) {
  const rows = Object.entries(item.breakdown || {});
  if (!rows.length) return item.symbol;
  const panel = el("details");
  panel.append(el("summary", item.symbol), table(
    ["Khung", "EMA20/50", "EMA200", "RSI", "MACD", "Volume", "Trọng số", "Điểm đóng góp"],
    rows.map(([tf, frame]) => [tf, frame.components.trend, frame.components.ema200,
      frame.components.rsi, frame.components.macd, frame.components.volume, frame.weight,
      dec(frame.weighted_points, 1)])),
    el("p", `Tổng điểm có dấu: ${dec(item.signed_score, 1)}`),
    detail("Chỉ báo tại thời điểm quét", Object.fromEntries(rows.map(([tf, f]) =>
      [tf, {closed_at: time(f.closed_at), ...f.indicators}]))));
  return panel;
}

function scanResult(result, filter = "") {
  if (result.filters?.scope === "perpetual") {
    return [
      el("p", `${result.ranking.length} hợp đồng đủ bốn khung · ${result.eligible} hợp đồng qua lọc thanh khoản`, "panel-note"),
      table(["Hợp đồng", "Điểm 0–100", "Thiên hướng", "Volume 24h (USDT)", "Thao tác"],
        result.ranking.map(item => [
          contractExplanation(item),
          dec(item.score, 1),
          item.bias,
          dec(item.quote_volume, 0),
          button("Phân tích AI", () => {
            $("analysis-symbol").value = item.symbol;
            location.hash = "#analysis";
            $("analysis-form").requestSubmit();
          }),
        ])),
      detail("Bộ lọc và dữ liệu bị loại", {filters: result.filters, excluded: result.excluded}),
    ];
  }
  return [
    el("p", `${result.eligible} cặp qua lọc thanh khoản · ${result.ranking.length} cặp xếp hạng · ${result.excluded.length} cặp thiếu dữ liệu`, "panel-note"),
    table(
      [{label: "Hạng", cls: "num"}, "Symbol", {label: "Điểm", cls: "num"}, {label: "Volume 24h", cls: "num"}, "Trạng thái", "Reviewer"],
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
    const kpi = el("div", null, "metrics grid-4 flat-strip");
    for (const [label, value, cls] of [
      ["Lợi suất", pct(m.total_return, 2), signedCls(m.total_return)],
      ["Drawdown", pct(m.max_drawdown, 2), m.max_drawdown ? "negative" : ""],
      ["Tỷ lệ thắng", pct(m.win_rate, 2)],
      ["Profit factor", dec(m.profit_factor, 2)],
      ["Sharpe", dec(m.sharpe, 2)],
      ["R trung bình", dec(m.average_r, 2)],
      ["Số lệnh", m.count],
      ["Phí · Funding", `${dec(m.fees, 2)} · ${dec(m.funding, 2)}`],
      ...((result.config?.leverage > 1 || m.liquidations)
        ? [["Đòn bẩy · Thanh lý", `${dec(result.config?.leverage ?? 1, 1)}x · ${m.liquidations ?? 0}`, m.liquidations ? "negative" : ""]]
        : []),
    ]) {
      const box = el("div", null, "metric");
      box.append(el("span", label), el("strong", value, cls || ""));
      kpi.append(box);
    }
    panels.push(card(title, kpi, plot, detail(`Nhật ký lệnh (${pass.trades?.length || 0})`, pass.trades)));
  }
  if (result.single_target_comparison) {
    const base = result.single_target_comparison;
    panels.push(card("So với một mục tiêu " + dec(base.target_r, 1) + "R",
      table(["Giai đoạn", "Lợi suất nhiều TP", "Lợi suất một TP", "Drawdown nhiều TP", "Drawdown một TP"],
        [["in_sample", "Trong mẫu"], ["out_of_sample", "Ngoài mẫu"]].map(([key, title]) =>
          [title, pct(result[key].metrics.total_return), pct(base[key].total_return),
            pct(result[key].metrics.max_drawdown), pct(base[key].max_drawdown)]))));
  }
  panels.push(card("Kiểm tra độ bền", el("p", "Mốc tách mẫu: " + time(result.split_at)),
    detail("Chi phí gấp đôi và stop rộng hơn", result.robustness), detail("Giả định mô phỏng", result.assumptions)));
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

function executionLabel(check) {
  if (check?.status === "CLOSED") return `Đã đóng ${check.close_reason} · Giá thoát ${price(check.exit_price)}`;
  if (check?.status === "OPEN") return `Đã khớp tại ${price(check.entry)}`;
  if (check?.reason) return (check.terminal ? "Đã chặn · " : "Chưa khớp · ") + check.reason;
  return "";
}

function openRecord(id, kind = "analysis") {
  const prefix = {backtest: "backtest-record", alert: "alert-record", scan: "scan-record"}[kind] || "record";
  location.hash = prefix + "/" + encodeURIComponent(id);
}

async function showRecord(id) {
  const hash = location.hash;
  try {
    const record = await api("history/" + id);
    if (location.hash !== hash) return;
    const result = {...record.payload, execution: record.execution, turns: record.turns, id};
    clearBacktestObservers();
    $("compare").className = "";
    $("compare").replaceChildren(...(
      record.kind === "analysis" ? analysisResult(result) : record.kind === "backtest" ? backtestResult(result) :
        record.kind === "scan" ? [card("Kết quả scan", ...scanResult(result))] : [card("Thông báo", detail("Bản ghi", result))]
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
    status("skill-status", error.message, true, skills);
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

