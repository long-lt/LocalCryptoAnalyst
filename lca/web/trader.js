"use strict";
// Paper Trader wallet, positions, WebSocket updates and system logs.

const riskProfileLabels = {safe: "An toàn", balanced: "Cân bằng", aggressive: "Mạo hiểm"};
const riskProfilePresets = {
  safe: {max_risk_pct: 0.75, max_leverage: 2},
  balanced: {max_risk_pct: 1.5, max_leverage: 3},
  aggressive: {max_risk_pct: 2.5, max_leverage: 5},
};
let lastCompleteValuation = null;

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
  const form = $("trader-form").elements;
  const profile = a.risk_profile || "balanced";
  const maxRisk = a.max_risk_pct ?? 1.5;
  const maxLev = a.max_leverage ?? 3;
  if (!$("trader-capital-details")?.open) {
    form.auto_trade.checked = a.auto_trade;
    form.initial_capital.value = a.initial_capital;
    form.risk_profile.value = profile;
    form.max_risk_pct.value = maxRisk;
    form.max_leverage.value = maxLev;
  }
  const capSummary = $("trader-capital-summary");
  if (capSummary) {
    capSummary.textContent = `Vốn ban đầu: ${dec(a.initial_capital, 2)} USDT · Rủi ro: ${riskProfileLabels[profile] || profile} (≤${dec(maxRisk, 2)}%/lệnh · ≤${dec(maxLev, 1)}x) · Chỉnh sửa`;
  }
  setTraderBadge(true, a.auto_trade ? "Tự mở lệnh paper" : "Tạm dừng mở lệnh mới");
  const syncLabel = $("trader-sync-time");
  if (syncLabel) {
    syncLabel.textContent = `Live WebSocket · ${new Date().toLocaleTimeString("vi-VN")}`;
  }

  // Reconcile displayed closed PnL sum against summary realized_pnl without misattributing pagination limits to rounding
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
      return [
        recordLink(p.symbol, p.analysis_id),
        el("span", p.direction, `badge ${dirBadgeCls(p.direction)}`),
        el("span", riskText, "badge agent"),
        price(p.entry),
        markNode,
        `${price(p.stop)} / ${price(p.target)}`,
        `${dec(p.margin, 2)} (${dec(p.quantity, 4)})`,
        signedDec(p.funding_net || 0, 2),
        pnlNode,
        closeBtn,
      ];
    }), "Chưa có vị thế nào đang mở — AI đang theo dõi thị trường."));

  const openSymbols = new Set(data.open_positions.map((p) => p.symbol));
  const openAnalyses = new Set(data.open_positions.map((p) => p.analysis_id));
  const nowTs = Date.now();
  const buildSignalRow = (sig) => {
    const expired = !sig.expires_at || nowTs >= sig.expires_at;
    const opened = openAnalyses.has(sig.id);
    const stateLabel = executionLabel(sig.execution) || (opened ? "Đang mở lệnh"
      : expired ? "Hết hạn"
      : openSymbols.has(sig.symbol) ? "Đã có vị thế cùng mã"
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
      const reasonBadge = el("span", p.close_reason || "—",
        `badge ${p.close_reason === "TP" ? "done" : p.close_reason === "SL" ? "error" : "blocked"}`);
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
      ? `Hệ thống vừa tự động khớp ${data.closed_now.length} lệnh chạm SL/TP.`
      : "");
  } catch (error) {
    setTraderBadge(false, "Mất kết nối");
    if (!traderInitialLoaded) {
      $("trader-open").replaceChildren(el("p", "Không tải được dữ liệu vị thế.", "panel-note"));
      $("trader-signals").replaceChildren(el("p", "Không tải được tín hiệu AI.", "panel-note"));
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
    } catch (err) {
      status("trader-status", "Lỗi đồng bộ WebSocket Trader: " + (err?.message || "dữ liệu không hợp lệ"), true, loadTrader);
    }
  };
  ws.onclose = () => {
    if (traderSocket === ws) traderSocket = null;
    if (location.hash === "#trader") {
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
    const stageClass = {SKILL: "skill", AGENT: "agent", GATE: "gate", TRADER: "done", MONITOR: "", SCAN: "running", DATA: ""};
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

function syncLogTimer(active) {
  if (logTimer) {
    clearInterval(logTimer);
    logTimer = null;
  }
  if (active && $("log-auto").checked) {
    logTimer = setInterval(loadLogs, 5000);
  }
}

