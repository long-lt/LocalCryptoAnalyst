"use strict";
// Bot Trader wallet, positions, kill switch, WebSocket updates and system logs.

const riskProfileLabels = {safe: "An toàn", balanced: "Cân bằng", aggressive: "Mạo hiểm"};
const sleeveShortLabels = {
  long_term: "Dài hạn",
  trend: "Xu hướng",
  alt_meme: "Coin rác",
  high_risk: "Mạo hiểm",
};
const riskProfilePresets = {
  safe: {max_risk_pct: 0.75, max_leverage: 2},
  balanced: {max_risk_pct: 1.5, max_leverage: 3},
  aggressive: {max_risk_pct: 2.5, max_leverage: 5},
};
let lastCompleteValuation = null;
let currentKillSwitch = false;
let latestSleevesPayload = null;
let sleevesEditorInitialized = false;

function setTraderBadge(ok, label) {
  const badge = $("trader-live-badge");
  if (!badge) return;
  badge.className = `badge ${ok ? "done" : "error"}`;
  badge.replaceChildren(el("span", null, `dot ${ok ? "ok" : "err"}`), el("span", label));
}

function renderTrader(data) {
  traderInitialLoaded = true;
  const s = data.summary;
  const a = data.account;
  const cb = data.circuit_breaker || {};
  const mode = (data.mode || "paper").toUpperCase();
  currentKillSwitch = Boolean(data.kill_switch ?? a.kill_switch);

  const modeBadge = $("trader-mode-badge");
  if (modeBadge) {
    modeBadge.textContent = mode;
    modeBadge.className = `badge ${mode === "LIVE" ? "error" : mode === "TESTNET" ? "blocked" : "done"}`;
  }
  const reconcileBtn = $("trader-reconcile");
  if (reconcileBtn) reconcileBtn.hidden = mode === "PAPER";

  const ksBtn = $("trader-kill-switch");
  if (ksBtn) {
    ksBtn.textContent = currentKillSwitch ? "Tắt Kill Switch" : "Kill Switch";
    ksBtn.className = currentKillSwitch ? "secondary" : "danger";
  }

  const guard = $("trader-risk-guard");
  if (guard) {
    if (cb.state && cb.state !== "ACTIVE") {
      guard.hidden = false;
      const reasonText = (cb.reasons || []).join(" · ") || cb.state;
      guard.textContent = `Risk Guard [${cb.state}]: ${reasonText}`;
    } else {
      guard.hidden = true;
    }
  }

  const form = $("trader-form").elements;
  const profile = a.risk_profile || "balanced";
  const maxRisk = a.max_risk_pct ?? 1.5;
  const maxLev = a.max_leverage ?? 3;
  const slipBps = a.slippage_bps ?? 2.0;
  if (!$("trader-capital-details")?.open) {
    form.auto_trade.checked = a.auto_trade;
    form.initial_capital.value = a.initial_capital;
    form.risk_profile.value = profile;
    form.max_risk_pct.value = maxRisk;
    form.max_leverage.value = maxLev;
    if (form.slippage_bps) form.slippage_bps.value = slipBps;
  }
  const capSummary = $("trader-capital-summary");
  if (capSummary) {
    capSummary.textContent = `Vốn ban đầu: ${dec(a.initial_capital, 2)} USDT · Rủi ro: ${riskProfileLabels[profile] || profile} (≤${dec(maxRisk, 2)}%/lệnh · ≤${dec(maxLev, 1)}x) · Slippage ${dec(slipBps, 1)} bps · Chỉnh sửa`;
  }
  setTraderBadge(!currentKillSwitch && a.auto_trade, currentKillSwitch ? "Kill Switch BẬT" : (a.auto_trade ? "Tự mở lệnh" : "Tạm dừng mở lệnh mới"));
  const syncLabel = $("trader-sync-time");
  if (syncLabel) {
    const lat = data.live_health?.latency_ms;
    syncLabel.textContent = `Live WS${lat != null ? ` (${dec(lat, 0)}ms)` : ""} · ${new Date().toLocaleTimeString("vi-VN")}`;
  }

  let realizedHint = "";
  if (data.closed_positions.length) {
    const displayedSum = data.closed_positions.reduce((acc, p) => acc + Math.round(Number(p.realized_pnl || 0) * 100) / 100, 0);
    const summaryRounded = Math.round(Number(s.realized_pnl || 0) * 100) / 100;
    const totalClosed = Number(s.closed_count ?? data.closed_positions.length);
    if (totalClosed > data.closed_positions.length) {
      realizedHint = `Toàn bộ lịch sử (${totalClosed} lệnh): ${signedDec(s.realized_pnl, 2)} · Bảng bên dưới hiển thị ${data.closed_positions.length} lệnh gần nhất (${signedDec(displayedSum, 2)})`;
    } else if (Math.abs(displayedSum - summaryRounded) >= 0.005) {
      realizedHint = `Tổng chính xác chưa làm tròn: ${signedDec(s.realized_pnl, 2)} (tổng các dòng làm tròn 2 số: ${signedDec(displayedSum, 2)})`;
    }
  }

  const valuationComplete = s.valuation_complete !== false && s.equity != null;
  if (valuationComplete) {
    lastCompleteValuation = {
      equity: s.equity,
      total_return_pct: s.total_return_pct,
      valuation_at: s.valuation_at || Date.now(),
    };
  }
  const missingList = Array.isArray(s.missing_price_symbols) && s.missing_price_symbols.length
    ? s.missing_price_symbols.join(", ")
    : "một số vị thế đang mở";
  const lastValNote = lastCompleteValuation
    ? ` · Định giá đầy đủ gần nhất: ${dec(lastCompleteValuation.equity, 2)} USDT lúc ${new Date(lastCompleteValuation.valuation_at).toLocaleTimeString("vi-VN")}`
    : "";
  const missingHint = valuationComplete ? "" : `Thiếu mark price live cho ${missingList}${lastValNote}`;

  const statItems = [
    ["Tổng tài sản (USDT)", valuationComplete ? dec(s.equity, 2) : "Thiếu giá", valuationComplete ? "" : "muted", true, missingHint],
    ["Vốn khả dụng", dec(s.cash, 2), "", false, ""],
    ["Ký quỹ đang dùng", dec(s.used_margin, 2), "", false, ""],
    ["Vị thế đang mở", `${data.open_positions.length} lệnh`, "", false, ""],
    ["Lãi/Lỗ tạm tính", valuationComplete ? signedDec(s.unrealized_pnl, 2) : "Thiếu giá", valuationComplete ? signedCls(s.unrealized_pnl) : "muted", false, missingHint],
    ["Lãi/Lỗ đã chốt", signedDec(s.realized_pnl, 2), signedCls(s.realized_pnl), false, realizedHint],
    ["Tỷ suất lợi nhuận", valuationComplete ? signedDec(s.total_return_pct, 2, "%") : "Thiếu giá", valuationComplete ? signedCls(s.total_return_pct) : "muted", false, missingHint],
    ["Tỷ lệ thắng", s.win_rate_pct == null ? "—" : dec(s.win_rate_pct, 2) + "%", "", false, ""],
  ];
  $("trader-stats").replaceChildren(...statItems.map(([label, value, cls, isLead, hint]) => {
    const node = el("div", null, `metric${isLead ? " lead" : ""}`);
    const labelEl = el("span", label);
    const valEl = el("strong", value, cls || "");
    if (hint) {
      labelEl.title = hint;
      valEl.title = hint;
    }
    node.append(labelEl, valEl);
    return node;
  }));

  if (data.sleeves) renderSleeves(data.sleeves);
  renderQuantAndPortfolioRisk(data.quant_metrics, data.portfolio_risk);

  const liveMap = data.live_prices || {};
  $("trader-open").replaceChildren(table(
    [
      "Symbol", "Chiều", "Rủi ro / Đòn bẩy",
      {label: "Entry", cls: "num"},
      {label: "Giá Realtime", cls: "num"},
      {label: "SL / TP", cls: "num"},
      {label: "Ký quỹ (KL)", cls: "num"},
      {label: "Funding ròng", cls: "num"},
      {label: "PnL tạm tính", cls: "num"},
      {label: "Thao tác", cls: "col-actions"},
    ],
    data.open_positions.map((p) => {
      const liveMark = p.mark_price ?? liveMap[p.symbol] ?? liveQuotes.get(p.symbol)?.mark_price;
      const pnlNode = p.unrealized_pnl == null ? "—"
        : el("strong", `${signedDec(p.unrealized_pnl, 2)} (${signedDec(p.roe_pct, 2, "%")})`, signedCls(p.unrealized_pnl));
      const riskText = p.risk_pct != null
        ? `${dec(p.risk_pct, 2)}%${p.risk_amount != null ? ` (${dec(p.risk_amount, 2)} USDT)` : ""} · ${dec(p.leverage, 1)}x`
        : `${dec(p.leverage, 1)}x`;
      const markNode = liveMark == null ? "—" : el("strong", price(liveMark));
      const sltpNode = el("div");
      sltpNode.append(document.createTextNode(`${price(p.stop)} / ${price(p.target)}`));
      if (p.tp1_hit) {
        sltpNode.append(document.createTextNode(" "), el("span", "TP1 BE", "badge done"));
      }
      const closeBtn = button("Đóng lệnh", async () => {
        const pnlText = p.unrealized_pnl == null ? "—" : `${signedDec(p.unrealized_pnl, 2)} USDT`;
        if (!confirm(`Đóng thủ công vị thế ${p.symbol} (${p.direction})?\nEntry: ${price(p.entry)} · PnL tạm tính: ${pnlText}`)) return;
        closeBtn.disabled = true;
        try {
          const res = await api("trader/close/" + encodeURIComponent(p.id), "POST");
          renderTrader(res.state || res);
          status("trader-status", `Đã đóng thủ công lệnh ${p.symbol}.`);
        } catch (err) {
          closeBtn.disabled = false;
          status("trader-status", err.message, true);
        }
      }, "danger");
      const symNode = el("div");
      symNode.append(recordLink(p.symbol, p.analysis_id));
      if (p.sleeve && sleeveShortLabels[p.sleeve]) {
        symNode.append(document.createTextNode(" "), el("span", sleeveShortLabels[p.sleeve], "badge"));
      }
      return [
        symNode,
        el("span", p.direction, `badge ${dirBadgeCls(p.direction)}`),
        el("span", riskText, "badge agent"),
        price(p.entry),
        markNode,
        sltpNode,
        `${dec(p.margin, 2)} (${dec(p.quantity, 4)})`,
        signedDec(p.funding_net || 0, 2),
        pnlNode,
        closeBtn,
      ];
    }), "Chưa có vị thế nào đang mở — Bot đang theo dõi thị trường."));

  const openSymbols = new Set(data.open_positions.map((p) => p.symbol));
  const openDirections = new Map(data.open_positions.map((p) => [p.symbol, p.direction]));
  const openAnalyses = new Set(data.open_positions.map((p) => p.analysis_id));
  const nowTs = Date.now();
  const buildSignalRow = (sig) => {
    const expired = !sig.expires_at || nowTs >= sig.expires_at;
    const opened = openAnalyses.has(sig.id);
    const sameSymbolOpen = openSymbols.has(sig.symbol);
    const isOppositeToOpen = sameSymbolOpen && openDirections.get(sig.symbol) !== sig.direction;
    const stateLabel = executionLabel(sig.execution) || (opened ? "Đang mở lệnh"
      : expired ? "Hết hạn"
      : isOppositeToOpen ? (nowTs < sig.confirmation_at ? "Chờ xác nhận 15m để đóng lệnh cũ" : "Kiểm tra xác nhận 15m đóng lệnh cũ")
      : sameSymbolOpen ? "Đã có vị thế cùng mã"
      : nowTs < sig.confirmation_at ? "Chờ nến 15m đóng"
      : "Kiểm tra nến và giá khớp");
    const liveMark = sig.mark_price ?? liveMap[sig.symbol] ?? liveQuotes.get(sig.symbol)?.mark_price;
    const liveNode = liveMark == null ? "—" : el("strong", price(liveMark));
    const rrText = sig.live_rr != null && !openSymbols.has(sig.symbol) && !expired
      ? `${dec(sig.risk_reward, 2)} (live ${dec(sig.live_rr, 2)})`
      : dec(sig.risk_reward, 2);
    return [
      time(sig.created_at),
      recordLink(sig.symbol, sig.id),
      el("span", sig.direction, `badge ${expired ? "" : dirBadgeCls(sig.direction)}`),
      price(sig.entry),
      liveNode,
      price(sig.stop),
      price(sig.target),
      rrText,
      el("span", [stateLabel, sig.entry_condition].filter(Boolean).join(" · "), "execution-detail"),
    ];
  };
  const activeSignals = data.recent_signals.filter((sig) => sig.expires_at && nowTs < sig.expires_at);
  const expiredSignals = data.recent_signals.filter((sig) => !sig.expires_at || nowTs >= sig.expires_at);
  const keepExpiredOpen = $("trader-signals")?.querySelector("details")?.open;
  const signalHeaders = [
    "Thời gian", "Symbol", "Chiều",
    {label: "Entry", cls: "num"},
    {label: "Giá Realtime", cls: "num"},
    {label: "SL", cls: "num"},
    {label: "TP", cls: "num"},
    {label: "R/R", cls: "num"},
    "Trạng thái",
  ];
  const signalNodes = [
    table(
      signalHeaders,
      activeSignals.map(buildSignalRow),
      "Hiện chưa có tín hiệu LONG/SHORT nào còn hiệu lực.",
    ),
  ];
  if (expiredSignals.length) {
    const expiredWrap = el("details");
    expiredWrap.open = !!keepExpiredOpen;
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
    [
      "Đóng lúc", "Symbol", "Chiều", "Rủi ro / Đòn bẩy",
      {label: "Entry", cls: "num"},
      {label: "Exit", cls: "num"},
      "Lý do",
      {label: "Phí", cls: "num"},
      {label: "Funding ròng", cls: "num"},
      {label: "Lãi/Lỗ ròng", cls: "num"},
    ],
    data.closed_positions.map((p) => {
      const reasonCls = p.close_reason === "TP" ? "done"
        : (p.close_reason === "SL" || p.close_reason === "REGIME_DISLOCATED" || p.close_reason === "KILL_SWITCH") ? "error" : "blocked";
      const reasonBadge = el("span", closeReasonLabel(p.close_reason), `badge ${reasonCls}`);
      if (p.close_note) reasonBadge.title = p.close_note;
      const pnl = el("strong", signedDec(p.realized_pnl, 2), signedCls(p.realized_pnl));
      const riskCol = p.risk_pct != null
        ? `${dec(p.risk_pct, 2)}%${p.risk_amount != null ? ` (${dec(p.risk_amount, 2)})` : ""} · ${dec(p.leverage, 1)}x`
        : `${dec(p.leverage, 1)}x`;
      return [
        time(p.closed_at), recordLink(p.symbol, p.analysis_id), p.direction, riskCol, price(p.entry), price(p.exit_price),
        reasonBadge, dec((p.entry_fee || 0) + (p.exit_fee || 0), 2), signedDec(p.funding_net || 0, 2), pnl,
      ];
    }), "Chưa có lệnh nào đã đóng."));
}

async function loadTrader() {
  if (!traderInitialLoaded) {
    $("trader-open").replaceChildren(skeletonBlock(2));
    $("trader-signals").replaceChildren(skeletonBlock(2));
  }
  try {
    const data = await api("trader");
    renderTrader(data);
    status("trader-status", data.closed_now?.length
      ? `Hệ thống vừa tự động đóng ${data.closed_now.length} lệnh.`
      : "");
  } catch (error) {
    setTraderBadge(false, "Mất kết nối");
    if (!traderInitialLoaded) {
      $("trader-open").replaceChildren(el("p", "Không tải được dữ liệu vị thế.", "panel-note"));
      $("trader-signals").replaceChildren(el("p", "Không tải được tín hiệu Bot.", "panel-note"));
    }
    status("trader-status", error.message, true, loadTrader);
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
  const h = location.hash || "#trader";
  if (h !== "#trader") return;
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/api/trader/ws`);
  traderSocket = ws;
  ws.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data);
      renderTrader(data);
      if (data.closed_now?.length) {
        status("trader-status", `Hệ thống vừa tự động đóng ${data.closed_now.length} lệnh.`);
      }
    } catch (err) {
      status("trader-status", "Lỗi đồng bộ WebSocket Trader: " + (err?.message || "dữ liệu không hợp lệ"), true, loadTrader);
    }
  };
  ws.onclose = () => {
    if (traderSocket === ws) traderSocket = null;
    if ((location.hash || "#trader") === "#trader") {
      setTraderBadge(false, "Đang kết nối lại");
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
    const query = selected ? `logs?symbol=${encodeURIComponent(selected)}&limit=${logLimit}` : `logs?limit=${logLimit}`;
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
    const stageClass = {GATE: "gate", TRADER: "done", MONITOR: "", DATA: "", RISK: "error", FILTER: "agent"};
    const levelClass = {ERROR: "error", WARN: "blocked"};
    $("logs-out").replaceChildren(table(
      ["Thời gian", "Mã", "Giai đoạn", "Mức", {label: "Nội dung", cls: "col-msg"}],
      data.logs.map((row) => [
        time(row.created_at),
        el("strong", row.symbol),
        el("span", row.stage, `badge ${stageClass[row.stage] || ""}`),
        row.level === "INFO"
          ? el("span", "INFO", "log-level-muted")
          : el("span", row.level, `badge ${levelClass[row.level] || ""}`),
        row.message,
      ]),
      "Chưa có dòng log nào.",
    ));
    const moreWrap = $("logs-more-wrap");
    if (moreWrap) moreWrap.hidden = data.logs.length < logLimit || logLimit >= 200;
    status("logs-status", `Hiển thị ${data.logs.length} dòng log${select.value ? " của " + select.value : ""}.`);
  } catch (error) {
    status("logs-status", error.message, true, loadLogs);
  }
}

function renderSleeves(sleeves) {
  latestSleevesPayload = sleeves;
  const grid = $("trader-sleeves-grid");
  const summary = $("trader-sleeves-summary");
  const badgeEl = $("trader-sleeves-badge");
  if (!grid || !sleeves || !sleeves.items) return;

  if (badgeEl) {
    badgeEl.textContent = sleeves.configured ? "Đang áp dụng" : "Chưa kích hoạt";
    badgeEl.className = `badge ${sleeves.configured ? "done" : "blocked"}`;
  }
  if (summary) {
    summary.textContent = `Đã phân bổ ${dec(sleeves.allocated_pct, 1)}% vốn (${dec(sleeves.total_equity, 2)} USDT) · Dự phòng: ${dec(sleeves.reserve_pct, 1)}% (${dec(sleeves.reserve_capital, 2)} USDT)`;
  }

  const order = sleeves.order || Object.keys(sleeves.items);
  const stateCls = {ACTIVE: "done", FULL: "blocked", PAUSED: "error", KILL_SWITCH: "error", OFF: ""};
  grid.replaceChildren(...order.map((key) => {
    const item = sleeves.items[key];
    if (!item) return el("div");
    const card = el("div", null, `sleeve-card${item.enabled ? "" : " is-off"}`);
    const head = el("div", null, "sleeve-head");
    head.append(
      el("strong", `${item.label} (${dec(item.allocation_pct, 0)}%)`),
      el("span", item.state, `badge ${stateCls[item.state] || ""}`),
    );
    const cap = el("div", `Vốn rổ: ${dec(item.allocated_capital, 2)} USDT · Khả dụng: ${dec(item.available_capital, 2)} USDT`, "sleeve-meta");
    const pnl = el("div", null, "sleeve-meta");
    pnl.append(
      document.createTextNode("PnL hôm nay: "),
      el("strong", signedDec(item.daily_pnl, 2), signedCls(item.daily_pnl)),
      document.createTextNode(" · Đã chốt: "),
      el("strong", signedDec(item.total_realized_pnl, 2), signedCls(item.total_realized_pnl)),
      document.createTextNode(` · Mở: ${item.open_count}/${item.max_open_positions}`),
    );
    const rules = el(
      "div",
      `Risk ≤${dec(item.max_risk_pct, 2)}% · Lev ≤${dec(item.max_leverage, 1)}x · R/R ≥${dec(item.min_rr, 1)} · Trần lỗ ngày ${dec(item.daily_loss_limit_pct, 1)}% · ${item.trading_style}`,
      "sleeve-rules",
    );
    const syms = el("div", (item.symbols || []).length ? item.symbols.join(", ") : "Chưa gán mã coin", "sleeve-syms");
    card.append(head, cap, pnl, rules, syms);
    if (item.profile) {
      card.append(el("div", `Bộ chỉ báo: ${item.profile}`, "sleeve-profile"));
    }
    if (item.profit_sweep && item.profit_sweep.recommended) {
      card.append(el("div", `Chốt lãi xoay vòng: ${item.profit_sweep.message}`, "sleeve-sweep"));
    }
    if (item.blocked_reasons && item.blocked_reasons.length && item.state !== "OFF") {
      card.append(el("div", item.blocked_reasons.join(" · "), "sleeve-warn"));
    }
    return card;
  }));

  if (!sleevesEditorInitialized || !$("trader-sleeves-editor")?.open) {
    renderSleevesEditor(sleeves);
    sleevesEditorInitialized = true;
  }
}

function renderQuantAndPortfolioRisk(quant, prisk) {
  const host = $("trader-quant-metrics");
  const badgeEl = $("trader-turbulence-badge");
  const summaryEl = $("trader-quant-summary");
  const corrEl = $("trader-corr-note");
  if (!host) return;

  const turb = prisk?.turbulence || {};
  const state = turb.state || "NORMAL";
  const hasTurb = turb.status === "ok";
  if (badgeEl) {
    if (hasTurb) {
      const cls = state === "EXTREME" ? "error" : state === "ELEVATED" ? "blocked" : "done";
      const label = turb.value != null ? `Turbulence: ${state} (${dec(turb.value, 2)} · P${dec(turb.percentile, 0)})` : `Turbulence: ${state}`;
      badgeEl.textContent = label;
      badgeEl.className = `badge ${cls}`;
    } else {
      badgeEl.textContent = "Turbulence: Chưa đủ dữ liệu";
      badgeEl.className = "badge";
    }
  }

  const q = quant || {};
  if (summaryEl) {
    if (hasTurb) {
      summaryEl.textContent = `Đo nhiễu loạn trên ${turb.symbols_used?.length || 0} mã (${turb.samples || 0} nến 1H) · Hệ số rủi ro: ${dec(prisk?.risk_multiplier ?? 1, 2)}x.`;
    } else {
      summaryEl.textContent = "Đang tích lũy đủ lịch sử nến 1H để tính Turbulence & ma trận tương quan đa mã.";
    }
  }

  const cards = [
    ["Sharpe / Sortino", `${q.sharpe_ratio == null ? "—" : dec(q.sharpe_ratio, 2)} / ${q.sortino_ratio == null ? "—" : dec(q.sortino_ratio, 2)}`, ""],
    ["Max Drawdown", q.max_drawdown_pct == null ? "—" : `${dec(q.max_drawdown_pct, 2)}% (-${dec(q.max_drawdown_usdt ?? 0, 2)} USDT)`, (q.max_drawdown_pct || 0) > 0 ? "down" : ""],
    ["Profit Factor / Expectancy", `${q.profit_factor == null ? "—" : dec(q.profit_factor, 2)} · ${q.expectancy_usdt == null ? "—" : signedDec(q.expectancy_usdt, 2) + " USDT"}`, (q.expectancy_usdt || 0) >= 0 ? "up" : "down"],
    ["Alpha vs BTC (Buy&Hold)", q.alpha_vs_btc_pct == null ? "—" : `${signedDec(q.alpha_vs_btc_pct, 2, "%")} (BTC ${signedDec(q.btc_baseline_return_pct, 2, "%")})`, q.alpha_vs_btc_pct == null ? "" : signedCls(q.alpha_vs_btc_pct)],
  ];
  host.replaceChildren(...cards.map(([label, val, cls]) => {
    const box = el("div", null, "metric");
    box.append(el("span", label), el("strong", val, cls || ""));
    return box;
  }));

  if (corrEl) {
    const pairs = prisk?.top_correlated_pairs || [];
    if (pairs.length) {
      const pairTxt = pairs.map((p) => `${p.a}↔${p.b}: ${dec(p.correlation, 2)}`).join(" · ");
      const hasPos = pairs.some((p) => Number(p.correlation) >= 0.75);
      corrEl.textContent = hasPos
        ? `Cặp tương quan cao (|r| ≥ 0.75): ${pairTxt}. Risk Engine tự giảm khối lượng khi mở thêm lệnh cùng chiều với các cặp tương quan dương.`
        : `Cặp tương quan ngược chiều mạnh (|r| ≥ 0.75): ${pairTxt}.`;
    } else {
      corrEl.textContent = hasTurb
        ? "Chưa có cặp nào vượt ngưỡng |r| ≥ 0.75 trong cửa sổ hiện tại."
        : "";
    }
  }
}

function renderSleevesEditor(sleeves) {
  const host = $("sleeves-form-rows");
  if (!host || !sleeves || !sleeves.items) return;
  const order = sleeves.order || Object.keys(sleeves.items);
  host.replaceChildren(...order.map((key) => {
    const item = sleeves.items[key];
    const row = el("fieldset", null, "sleeve-editor-row");
    row.dataset.sleeveKey = key;
    const legend = el("legend", item.label);
    const fields = el("div", null, "form-grid-4");

    const mkCheck = (name, label, checked) => {
      const wrap = el("label", null, "check");
      const inp = el("input");
      inp.type = "checkbox";
      inp.name = name;
      inp.checked = Boolean(checked);
      wrap.append(inp, document.createTextNode(` ${label}`));
      return wrap;
    };
    const mkInput = (name, label, type, value, attrs = {}) => {
      const wrap = el("label", label);
      const inp = el("input");
      inp.type = type;
      inp.name = name;
      inp.value = value;
      Object.entries(attrs).forEach(([k, v]) => inp.setAttribute(k, String(v)));
      wrap.append(inp);
      return wrap;
    };
    const mkSelect = (name, label, value, options) => {
      const wrap = el("label", label);
      const sel = el("select");
      sel.name = name;
      options.forEach(([val, text]) => {
        const opt = el("option", text);
        opt.value = val;
        if (val === value) opt.selected = true;
        sel.append(opt);
      });
      wrap.append(sel);
      return wrap;
    };

    fields.append(
      mkCheck("enabled", "Bật rổ", item.enabled),
      mkInput("allocation_pct", "Phân bổ (%)", "number", item.allocation_pct, {min: 0, max: 100, step: 0.01}),
      mkInput("max_risk_pct", "Risk/lệnh (%)", "number", item.max_risk_pct, {min: 0.25, max: 5, step: 0.01}),
      mkInput("max_leverage", "Đòn bẩy tối đa (x)", "number", item.max_leverage, {min: 1, max: 10, step: 0.01}),
      mkInput("min_rr", "R/R tối thiểu", "number", item.min_rr, {min: 1.2, max: 10, step: 0.01}),
      mkInput("max_open_positions", "Lệnh mở tối đa", "number", item.max_open_positions, {min: 1, max: 3, step: 1}),
      mkInput("daily_loss_limit_pct", "Trần lỗ ngày (%)", "number", item.daily_loss_limit_pct, {min: 1, max: 15, step: 0.01}),
      mkSelect("trading_style", "Phong cách", item.trading_style, [
        ["pullback", "Pullback (Hồi xu hướng)"],
        ["intraday", "Intraday (Tất cả setup)"],
        ["retest", "Retest (Kiểm định lại)"],
      ]),
    );
    const symInput = mkInput("symbols", "Danh sách coin (phẩy)", "text", (item.symbols || []).join(","));
    symInput.className = "span-all";
    fields.append(symInput);
    row.append(legend, fields);
    return row;
  }));
}

function bindSleevesForm() {
  const form = $("sleeves-form");
  if (!form || form.dataset.bound) return;
  form.dataset.bound = "1";
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const rows = form.querySelectorAll(".sleeve-editor-row");
    const expectedCount = (latestSleevesPayload?.order || []).length || 4;
    if (rows.length < expectedCount) {
      status("sleeves-status", "Cấu hình 4 rổ chưa tải xong, vui lòng đợi một chút rồi thử lại.", true);
      return;
    }
    const sleeves = {};
    rows.forEach((row) => {
      const key = row.dataset.sleeveKey;
      const getVal = (name) => row.querySelector(`[name="${name}"]`);
      const baseItem = latestSleevesPayload?.items?.[key] || {};
      sleeves[key] = {
        enabled: getVal("enabled").checked,
        allocation_pct: Number(getVal("allocation_pct").value),
        max_risk_pct: Number(getVal("max_risk_pct").value),
        max_leverage: Number(getVal("max_leverage").value),
        min_rr: Number(getVal("min_rr").value),
        max_open_positions: Number(getVal("max_open_positions").value),
        daily_loss_limit_pct: Number(getVal("daily_loss_limit_pct").value),
        trading_style: getVal("trading_style").value,
        symbols: getVal("symbols").value,
        allowed_regimes: baseItem.allowed_regimes,
      };
    });
    const syncWatchlist = Boolean($("sleeves-sync-watchlist")?.checked);
    try {
      const updated = await api("sleeves", "PUT", {sleeves, sync_watchlist: syncWatchlist});
      renderSleeves(updated);
      status("sleeves-status", `Đã lưu phân bổ vốn (${dec(updated.allocated_pct, 1)}% phân bổ · ${dec(updated.reserve_pct, 1)}% dự phòng).`);
      if (typeof loadSettings === "function" && syncWatchlist) loadSettings();
    } catch (err) {
      status("sleeves-status", err.message, true);
    }
  });
}

document.addEventListener("DOMContentLoaded", bindSleevesForm);

function syncLogTimer(active) {
  if (logTimer) {
    clearInterval(logTimer);
    logTimer = null;
  }
  if (active && $("log-auto").checked) {
    logTimer = setInterval(loadLogs, 5000);
  }
}
