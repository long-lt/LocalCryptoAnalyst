"use strict";
// Full-market Binance Futures live monitor (WS, depth, stats and CSV logs).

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
  if (bytes < 1024 * 1024) return `${dec(bytes / 1024, 1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${dec(bytes / (1024 * 1024), 2)} MB`;
  return `${dec(bytes / (1024 * 1024 * 1024), 2)} GB`;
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

function lmSyncSortHeaders() {
  for (const btn of document.querySelectorAll("#lm-table .th-sort")) {
    const th = btn.closest("th");
    const ind = btn.querySelector(".sort-ind");
    if (btn.dataset.sort === lmSortKey) {
      th.setAttribute("aria-sort", lmSortDesc ? "descending" : "ascending");
      if (ind) ind.textContent = lmSortDesc ? "▼" : "▲";
    } else {
      th.setAttribute("aria-sort", "none");
      if (ind) ind.textContent = "";
    }
  }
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
    const box = button("", () => {
      $("market-symbol").value = sym;
      location.hash = "market";
      loadMarket(sym);
    }, "quote");
    const head = el("div", null, "quote-head");
    head.append(
      el("span", sym, "token"),
      el("span", chgValid ? signedDec(chg, 2, "%") : "—", chgValid ? (signedCls(chg) || "meta") : "meta"),
    );
    const funding = x.funding_rate == null ? "—" : pct(x.funding_rate, 4);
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
    const td = el("td", q ? "Không tìm thấy symbol phù hợp." : "Đang chờ dữ liệu Binance WebSocket…", "table-empty-cell");
    td.colSpan = 7;
    tr.append(td);
    tbody.replaceChildren(tr);
    return;
  }

  const frag = document.createDocumentFragment();
  for (const x of list.slice(0, 600)) {
    const tr = el("tr");
    const chg = Number(x.price_change_pct);
    const chgValid = x.price_change_pct != null && Number.isFinite(chg);
    const funding = x.funding_rate == null ? "—" : pct(x.funding_rate, 4);
    const lagVal = x.ticker_lag_ms == null ? "—" : `${dec(x.ticker_lag_ms, 1)} ms`;
    tr.append(
      el("td", x.symbol),
      el("td", price(x.last_price), "num"),
      el("td", chgValid ? signedDec(chg, 2, "%") : "—", `num ${chgValid ? signedCls(chg) : ""}`),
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
      ["Tên file", {label: "Dung lượng", cls: "num"}, "Cập nhật cuối", {label: "Thao tác", cls: "col-actions"}],
      (data.files || []).map((f) => {
        const link = el("a", "Tải xuống", "btn-link compact");
        link.href = `/api/live-monitor/csv/${encodeURIComponent(f.name)}`;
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

$("agent-prompt-filter").addEventListener("change", () => loadAgentChat());
