"use strict";
// Bot Trader Control Center: account overview, real performance chart, positions, bot control, risk guard, quant, watchlist & WebSocket.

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
const circuitBreakerLabels = {
  ACTIVE: "Trong giới hạn",
  PAUSED: "Tạm chặn mở lệnh",
  KILL_SWITCH: "Kill Switch đang kích hoạt",
  EMERGENCY_PAUSED: "Dừng do điều kiện khẩn cấp",
};

let lastCompleteValuation = null;
let currentKillSwitch = false;
let currentTraderMode = "PAPER";
let lastTraderDataAt = null;
let traderWsConnected = false;
let traderWsHadDisconnect = false;
let traderDataEpoch = 0;

let traderWatchlistDraft = [];
let traderWatchlistDirty = false;
let traderAvailableSymbols = [];
let traderSymbolsLoaded = false;
let currentOpenSymbols = new Set();
let traderPerfObserverBound = false;

const expandedPositionIds = new Set();
const closingPositionIds = new Set();

const WATCHLIST_PRESETS = {
  default10: ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT", "LINKUSDT", "ADAUSDT", "AVAXUSDT", "1000PEPEUSDT", "TRXUSDT"],
  top: ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT"],
  trend: ["XRPUSDT", "LINKUSDT", "AVAXUSDT", "SUIUSDT"],
  meme: ["DOGEUSDT", "1000PEPEUSDT", "WIFUSDT"],
};

function trSvgIcon(kind) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.9");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");

  const addPath = (d, fill) => {
    const p = document.createElementNS(ns, "path");
    p.setAttribute("d", d);
    if (fill) p.setAttribute("fill", fill);
    svg.append(p);
  };

  if (kind === "wallet") {
    addPath("M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1");
    addPath("M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4");
  } else if (kind === "layers") {
    addPath("M12 2 2 7l10 5 10-5-10-5Z");
    addPath("m2 17 10 5 10-5");
    addPath("m2 12 10 5 10-5");
  } else if (kind === "trending") {
    addPath("m22 7-8.5 8.5-5-5L2 17");
    addPath("M16 7h6v6");
  } else if (kind === "shield") {
    addPath("M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z");
    addPath("m9 12 2 2 4-4");
  } else if (kind === "play") {
    const poly = document.createElementNS(ns, "polygon");
    poly.setAttribute("points", "8,5 19,12 8,19");
    poly.setAttribute("fill", "currentColor");
    poly.setAttribute("stroke", "none");
    svg.append(poly);
  } else if (kind === "pause") {
    const r1 = document.createElementNS(ns, "rect");
    r1.setAttribute("x", "7");
    r1.setAttribute("y", "5");
    r1.setAttribute("width", "3.5");
    r1.setAttribute("height", "14");
    r1.setAttribute("rx", "1");
    r1.setAttribute("fill", "currentColor");
    r1.setAttribute("stroke", "none");
    const r2 = document.createElementNS(ns, "rect");
    r2.setAttribute("x", "13.5");
    r2.setAttribute("y", "5");
    r2.setAttribute("width", "3.5");
    r2.setAttribute("height", "14");
    r2.setAttribute("rx", "1");
    r2.setAttribute("fill", "currentColor");
    r2.setAttribute("stroke", "none");
    svg.append(r1, r2);
  } else if (kind === "stop") {
    const r = document.createElementNS(ns, "rect");
    r.setAttribute("x", "6.5");
    r.setAttribute("y", "6.5");
    r.setAttribute("width", "11");
    r.setAttribute("height", "11");
    r.setAttribute("rx", "2");
    r.setAttribute("fill", "currentColor");
    r.setAttribute("stroke", "none");
    svg.append(r);
  } else if (kind === "chevron") {
    addPath("m6 9 6 6 6-6");
  }
  return svg;
}

function trCoinAvatar(symbol) {
  const base = String(symbol || "").replace(/^1000/, "").replace(/USDT$/, "");
  const clsMap = {BTC: "btc", ETH: "eth", BNB: "bnb", SOL: "sol", XRP: "xrp", DOGE: "doge"};
  const cls = clsMap[base] || "";
  const label = base.slice(0, 3) || "?";
  const badge = el("span", label, `tr-coin-avatar ${cls}`.trim());
  badge.setAttribute("aria-hidden", "true");
  return badge;
}

function hexToRgba(color, alpha) {
  const c = String(color || "").trim();
  if (c.startsWith("#")) {
    const raw = c.slice(1);
    const full = raw.length === 3 ? raw.split("").map((ch) => ch + ch).join("") : raw;
    if (full.length === 6) {
      const r = parseInt(full.slice(0, 2), 16);
      const g = parseInt(full.slice(2, 4), 16);
      const b = parseInt(full.slice(4, 6), 16);
      if (Number.isFinite(r) && Number.isFinite(g) && Number.isFinite(b)) {
        return `rgba(${r}, ${g}, ${b}, ${alpha})`;
      }
    }
  }
  const m = c.match(/rgba?\((\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i);
  if (m) return `rgba(${m[1]}, ${m[2]}, ${m[3]}, ${alpha})`;
  return `rgba(18, 94, 204, ${alpha})`;
}

function formatEntryCondition(raw) {
  const text = String(raw || "").trim();
  if (!text) return "";
  return text
    .replace(/Next\s+15m\s+candle\s+closes?\s*(<=|>=|<|>)\s*/gi, "Nến 15m kế tiếp đóng $1 ")
    .replace(/Next\s+15m\s+candle\s+confirm(?:ed|ation)?/gi, "Xác nhận nến 15m kế tiếp")
    .replace(/Confirm(?:ed|ation)?\s+15m\s+close/gi, "Xác nhận đóng nến 15m");
}

let traderWatchlistBackupDraft = null;

function setTraderBadge(state, label) {
  const badge = $("trader-live-badge");
  if (!badge) return;
  let cls = "done";
  let dotCls = "ok";
  if (state === true || state === "on") {
    cls = "done";
    dotCls = "ok";
  } else if (state === "kill") {
    cls = "error";
    dotCls = "err";
  } else if (state === false || state === "off") {
    cls = "blocked";
    dotCls = "warn";
  } else if (state === "disconnected") {
    cls = "error";
    dotCls = "err";
  }
  badge.className = `badge tr-auto-badge ${cls}`;
  badge.replaceChildren(el("span", null, `dot ${dotCls}`), el("span", label));
}

function formatDirectionLabel(dir) {
  if (dir === "LONG") return "▲ LONG";
  if (dir === "SHORT") return "▼ SHORT";
  return dir || "—";
}

function updateTraderConnectionStrip(data) {
  const wsEl = $("trader-ws-status");
  const mktEl = $("trader-market-status");
  const syncEl = $("trader-sync-time");
  const wsBanner = $("trader-ws-banner");

  if (wsEl) {
    wsEl.className = `tr-conn-item ${traderWsConnected ? "is-ok" : "is-warn"}`;
    wsEl.replaceChildren(
      el("span", null, `dot ${traderWsConnected ? "ok" : "warn"}`),
      el("span", traderWsConnected ? "Dashboard WS: Đã kết nối" : "Dashboard WS: Đang kết nối lại…"),
    );
  }
  if (mktEl) {
    const lh = data?.live_health;
    if (!lh) {
      mktEl.className = "tr-conn-item";
      mktEl.replaceChildren(el("span", null, "dot"), el("span", "Binance Live: Chưa có trạng thái"));
    } else if (lh.connected) {
      const latTxt = lh.latency_ms != null ? ` (${dec(lh.latency_ms, 0)}ms)` : "";
      mktEl.className = "tr-conn-item is-ok";
      mktEl.replaceChildren(el("span", null, "dot ok"), el("span", `Binance Live: Đã kết nối${latTxt}`));
    } else {
      mktEl.className = "tr-conn-item is-err";
      mktEl.replaceChildren(el("span", null, "dot err"), el("span", "Binance Live: Mất kết nối"));
    }
  }
  if (syncEl) {
    const tsText = lastTraderDataAt ? new Date(lastTraderDataAt).toLocaleTimeString("vi-VN") : "—";
    syncEl.textContent = `Cập nhật: ${tsText}`;
  }
  if (wsBanner) {
    if (traderWsConnected) {
      wsBanner.hidden = true;
      wsBanner.replaceChildren();
    } else if (traderInitialLoaded) {
      const lastTxt = lastTraderDataAt ? new Date(lastTraderDataAt).toLocaleTimeString("vi-VN") : "chưa rõ";
      wsBanner.hidden = false;
      wsBanner.replaceChildren(
        el("div", `Đang mất kết nối cập nhật Trader. Dữ liệu hiển thị có thể đã cũ (nhận lần cuối lúc ${lastTxt}).`),
        el("span", "Đang tự động kết nối lại…", "tr-banner-meta"),
      );
    }
  }
}

function updateRestoreAvailability(mode) {
  const restoreBtn = $("trader-restore");
  const restoreNote = $("trader-restore-note");
  const isPaper = String(mode || "PAPER").toUpperCase() === "PAPER";
  if (restoreBtn) {
    restoreBtn.disabled = !isPaper;
    restoreBtn.title = isPaper ? "Khôi phục dữ liệu tài khoản và vị thế từ tệp sao lưu JSON" : "Khôi phục chỉ khả dụng ở chế độ PAPER";
  }
  if (restoreNote) {
    restoreNote.hidden = isPaper;
    restoreNote.textContent = isPaper
      ? ""
      : `Đang ở chế độ ${mode} — chỉ cho phép khôi phục backup khi Broker ở chế độ PAPER.`;
  }
}

function updateAsideAccount(data) {
  if (!data || !data.summary) return;
  const s = data.summary;
  const mode = (data.mode || "paper").toUpperCase();
  const modeEl = $("aside-account-mode");
  const openEl = $("aside-account-open");
  const balEl = $("aside-account-balance");
  const pnlEl = $("aside-account-pnl");
  if (modeEl) modeEl.textContent = `Tài khoản · ${mode}`;
  if (openEl) openEl.textContent = `${(data.open_positions || []).length} mở`;
  const valuationComplete = s.valuation_complete !== false && s.equity != null;
  const balance = mode === "PAPER" ? (valuationComplete ? s.equity : null) : data.exchange_wallet?.wallet;
  if (balEl) balEl.textContent = balance == null ? "—" : `${dec(balance, 2)} USDT`;
  if (pnlEl) {
    if (mode !== "PAPER" && !data.exchange_wallet) {
      pnlEl.textContent = data.credentials_configured ? "Chờ đồng bộ sàn Demo" : "Chưa nhập API Key Demo";
      pnlEl.className = "aside-account-sub";
    } else if (s.total_return_pct != null) {
      pnlEl.textContent = `${signedDec(s.total_return_pct, 2, "%")} (${signedDec(s.realized_pnl || 0, 2)} USDT)`;
      pnlEl.className = `aside-account-sub ${signedCls(s.total_return_pct)}`;
    } else {
      pnlEl.textContent = "Chưa có dữ liệu ví";
      pnlEl.className = "aside-account-sub";
    }
  }
}

function renderTraderSkeleton() {
  const stats = $("trader-stats");
  if (stats) {
    const primary = el("div", null, "tr-kpi-primary");
    for (let i = 0; i < 4; i++) {
      const cardEl = el("div", null, `tr-kpi-card${i === 0 ? " is-lead" : ""}`);
      cardEl.append(skeletonBlock(2));
      primary.append(cardEl);
    }
    stats.replaceChildren(primary);
  }
  $("trader-open")?.replaceChildren(skeletonBlock(3));
  $("trader-signals")?.replaceChildren(skeletonBlock(3));
  $("trader-risk-body")?.replaceChildren(skeletonBlock(3));
}

function renderAccountOverview(data) {
  const host = $("trader-stats");
  if (!host) return;
  const s = data.summary || {};
  const openCount = s.open_count ?? (data.open_positions || []).length;
  const closedCount = Number(s.closed_count ?? (data.closed_positions || []).length);

  let realizedHint = "";
  if ((data.closed_positions || []).length) {
    const displayedSum = data.closed_positions.reduce((acc, p) => acc + Math.round(Number(p.realized_pnl || 0) * 100) / 100, 0);
    const summaryRounded = Math.round(Number(s.realized_pnl || 0) * 100) / 100;
    if (closedCount > data.closed_positions.length) {
      realizedHint = `Toàn bộ ${closedCount} lệnh: ${signedDec(s.realized_pnl, 2)} USDT`;
    } else if (Math.abs(displayedSum - summaryRounded) >= 0.005) {
      realizedHint = `Tổng chưa làm tròn: ${signedDec(s.realized_pnl, 2)} USDT`;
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
  const equitySub = valuationComplete
    ? `Định giá lúc ${s.valuation_at ? new Date(s.valuation_at).toLocaleTimeString("vi-VN") : "hiện tại"} · Hoàn chỉnh`
    : `Thiếu mark price: ${missingList}` + (lastCompleteValuation
      ? ` · Lần định giá đầy đủ gần nhất: ${dec(lastCompleteValuation.equity, 2)} USDT lúc ${new Date(lastCompleteValuation.valuation_at).toLocaleTimeString("vi-VN")}`
      : "");

  const unrealVal = !valuationComplete || s.unrealized_pnl == null
    ? "Chưa đủ dữ liệu"
    : `${signedDec(s.unrealized_pnl, 2)} USDT`;
  const unrealCls = !valuationComplete || s.unrealized_pnl == null ? "muted" : signedCls(s.unrealized_pnl);

  const realizedVal = s.realized_pnl == null ? "—" : `${signedDec(s.realized_pnl, 2)} USDT`;
  const realizedCls = s.realized_pnl == null ? "muted" : signedCls(s.realized_pnl);

  const exchange = data.mode === "testnet" || data.mode === "live";
  const wallet = data.exchange_wallet;
  const venue = data.mode === "testnet" ? "Binance Demo" : "Binance Futures";
  const available = exchange ? wallet?.available : s.cash;
  const primaryCards = [
    {
      label: exchange ? `Số dư ví ${venue}` : "Tổng tài sản",
      icon: "wallet",
      icoCls: "tr-ico-blue",
      badge: exchange ? null : valuationComplete ? el("span", "LIVE VALUATION", "badge done") : el("span", "THIẾU MARK PRICE", "badge blocked"),
      value: exchange ? (wallet ? `${dec(wallet.wallet, 2)} USDT` : "Chờ đối soát") : valuationComplete ? `${dec(s.equity, 2)} USDT` : "Chưa đủ dữ liệu định giá",
      cls: valuationComplete ? "" : "muted",
      sub: exchange ? (wallet ? `Đối soát lúc ${new Date(wallet.as_of).toLocaleTimeString("vi-VN")}` : "Chưa có số dư từ sàn") : equitySub,
      lead: true,
    },
    {
      label: "Vốn khả dụng",
      icon: "layers",
      icoCls: "tr-ico-cyan",
      badge: null,
      value: available == null ? "—" : `${dec(available, 2)} USDT`,
      cls: available == null ? "muted" : "",
      sub: exchange ? `USDT khả dụng trên ${venue}` : "Số dư sẵn sàng cho ký quỹ lệnh mới",
      lead: false,
    },
    {
      label: "Lãi/Lỗ tạm tính",
      icon: "trending",
      icoCls: unrealCls === "negative" ? "tr-ico-amber" : "tr-ico-green",
      badge: null,
      value: unrealVal,
      cls: unrealCls,
      sub: valuationComplete ? "Chưa chốt (tính theo Mark Price hiện tại)" : `Thiếu mark price cho ${missingList}`,
      lead: false,
    },
    {
      label: "Lãi/Lỗ đã chốt",
      icon: "shield",
      icoCls: realizedCls === "negative" ? "tr-ico-amber" : "tr-ico-green",
      badge: null,
      value: realizedVal,
      cls: realizedCls,
      sub: realizedHint || `${closedCount} lệnh đã đóng`,
      lead: false,
    },
  ];

  const primaryGrid = el("div", null, "tr-kpi-primary");
  for (const item of primaryCards) {
    const cardEl = el("div", null, `tr-kpi-card${item.lead ? " is-lead" : ""}`);
    const top = el("div", null, "tr-kpi-top");
    const ico = el("span", null, `tr-card-ico ${item.icoCls}`);
    ico.setAttribute("aria-hidden", "true");
    ico.append(trSvgIcon(item.icon));

    const body = el("div", null, "tr-kpi-body");
    const head = el("div", null, "tr-kpi-label");
    head.append(el("span", item.label));
    if (item.badge) head.append(item.badge);
    const valEl = el("strong", item.value, `tr-kpi-value ${item.cls}`.trim());
    body.append(head, valEl);

    top.append(ico, body);
    const subEl = el("span", item.sub, "tr-kpi-sub");
    cardEl.append(top, subEl);
    primaryGrid.append(cardEl);
  }

  const totalReturnVal = !valuationComplete || s.total_return_pct == null
    ? "Không khả dụng"
    : signedDec(s.total_return_pct, 2, "%");
  const totalReturnCls = !valuationComplete || s.total_return_pct == null ? "muted" : signedCls(s.total_return_pct);
  const winRateVal = closedCount > 0 && s.win_rate_pct != null ? `${dec(s.win_rate_pct, 2)}%` : "—";

  const secStrip = el("div", null, "tr-kpi-secondary");
  for (const [label, value, cls] of [
    ["Ký quỹ đang dùng", s.used_margin == null ? "—" : `${dec(s.used_margin, 2)} USDT`, ""],
    ["Vị thế đang mở", `${openCount} lệnh`, ""],
    ["Tổng lợi suất", totalReturnVal, totalReturnCls],
    ["Tỷ lệ thắng", winRateVal, closedCount > 0 ? "" : "muted"],
  ]) {
    const box = el("div", null, "tr-kpi-sec-item");
    box.append(el("span", label), el("strong", value, cls));
    secStrip.append(box);
  }

  host.replaceChildren(primaryGrid, secStrip);
}

function renderPerformanceChart(data) {
  const canvas = $("trader-perf-chart");
  const emptyEl = $("trader-perf-empty");
  const badgeEl = $("trader-perf-badge");
  const subEl = $("trader-perf-sub");
  const dotEl = $("trader-perf-pnl-dot");
  if (!canvas) return;

  if (!traderPerfObserverBound && typeof ResizeObserver === "function") {
    traderPerfObserverBound = true;
    new ResizeObserver(() => {
      if (lastRenderedTraderData) renderPerformanceChart(lastRenderedTraderData);
    }).observe(canvas.parentElement || canvas);
  }

  const a = data?.account || {};
  const s = data?.summary || {};
  const initCap = Number(a.initial_capital || 0);
  const closed = [...(data?.closed_positions || [])]
    .filter((p) => p.closed_at != null && p.realized_pnl != null)
    .sort((x, y) => Number(x.closed_at) - Number(y.closed_at));

  if (badgeEl) {
    const valOk = s.valuation_complete !== false && s.total_return_pct != null;
    badgeEl.textContent = valOk ? signedDec(s.total_return_pct, 2, "%") : "—";
    badgeEl.className = `badge ${!valOk ? "" : Number(s.total_return_pct) >= 0 ? "done" : "error"}`;
  }
  if (dotEl) {
    const isNegBadge = s.valuation_complete !== false && s.total_return_pct != null && Number(s.total_return_pct) < 0;
    dotEl.className = `tr-legend-dot ${isNegBadge ? "is-loss" : "is-pnl"}`;
  }

  if (!closed.length || initCap <= 0) {
    const ctx = canvas.getContext("2d");
    if (ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
    if (emptyEl) {
      emptyEl.hidden = false;
      emptyEl.textContent = "Chưa có lịch sử lệnh đã đóng để vẽ biểu đồ hiệu suất. Đường PnL tích lũy sẽ tự động hiển thị sau lệnh chốt đầu tiên.";
    }
    if (subEl) subEl.textContent = "Chờ giao dịch đã chốt đầu tiên từ dữ liệu thực";
    return;
  }

  if (emptyEl) emptyEl.hidden = true;
  if (subEl) subEl.textContent = `Dựa trên ${closed.length} giao dịch đã chốt gần đây · Vốn ban đầu ${dec(initCap, 2)} USDT`;

  // Reconstruct real cumulative closed equity backwards from realized_pnl baseline
  const totalRealized = Number(s.realized_pnl || 0);
  const displayedRealized = closed.reduce((acc, p) => acc + Number(p.realized_pnl || 0), 0);
  const priorRealized = totalRealized - displayedRealized;
  const firstTime = Number(closed[0].opened_at || closed[0].closed_at) || Date.now();
  let runningEq = initCap + priorRealized;

  const points = [
    {
      ts: firstTime,
      eq: runningEq,
      pnlPct: ((runningEq / initCap) - 1) * 100,
    },
  ];
  for (const p of closed) {
    runningEq += Number(p.realized_pnl || 0);
    points.push({
      ts: Number(p.closed_at),
      eq: runningEq,
      pnlPct: ((runningEq / initCap) - 1) * 100,
    });
  }
  if (s.valuation_complete !== false && s.equity != null) {
    const eqNow = Number(s.equity);
    points.push({
      ts: Number(s.valuation_at || Date.now()),
      eq: eqNow,
      pnlPct: ((eqNow / initCap) - 1) * 100,
    });
  }

  const wrap = canvas.parentElement;
  const width = Math.max(280, wrap ? wrap.clientWidth : 640);
  const height = Math.max(170, wrap ? wrap.clientHeight : 230);
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = Math.floor(width * dpr);
  canvas.height = Math.floor(height * dpr);

  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);

  const colors = themeTokens();
  const padL = 52;
  const padR = 24;
  const padT = 22;
  const padB = 28;
  const plotW = Math.max(40, width - padL - padR);
  const plotH = Math.max(40, height - padT - padB);

  const pctVals = points.map((p) => p.pnlPct);
  let minY = Math.min(0, ...pctVals);
  let maxY = Math.max(0, ...pctVals);
  const spanY = Math.max(1, maxY - minY);
  minY -= spanY * 0.16;
  maxY += spanY * 0.22;

  const xAt = (idx) => padL + (points.length === 1 ? plotW / 2 : (idx / (points.length - 1)) * plotW);
  const yAt = (val) => padT + ((maxY - val) / Math.max(0.0001, maxY - minY)) * plotH;

  // Horizontal grid + Y labels
  ctx.font = "500 11px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  const ticks = 4;
  for (let i = 0; i <= ticks; i++) {
    const val = minY + ((maxY - minY) * i) / ticks;
    const y = yAt(val);
    ctx.strokeStyle = Math.abs(val) < 0.05 ? hexToRgba(colors.muted, 0.28) : hexToRgba(colors.line, 0.72);
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(width - padR, y);
    ctx.stroke();
    ctx.fillStyle = colors.muted;
    ctx.fillText(`${val >= 0 ? "+" : ""}${val.toFixed(1)}%`, padL - 8, y);
  }

  // Zero baseline
  const yZero = yAt(0);
  if (minY < 0 && maxY > 0) {
    ctx.strokeStyle = hexToRgba(colors.muted, 0.42);
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(padL, yZero);
    ctx.lineTo(width - padR, yZero);
    ctx.stroke();
    ctx.setLineDash([]);
  }

  const lastIdx = points.length - 1;
  const lastPt = points[lastIdx];
  const isLoss = lastPt.pnlPct < 0;
  const seriesColor = isLoss ? colors.loss : colors.profit;
  if (dotEl) dotEl.className = `tr-legend-dot ${isLoss ? "is-loss" : "is-pnl"}`;

  // Area fill anchored to 0% baseline (or chart bottom if all positive)
  const baseFillY = (minY < 0 && maxY > 0) ? yZero : height - padB;
  const grad = ctx.createLinearGradient(0, isLoss ? baseFillY : padT, 0, isLoss ? height - padB : baseFillY);
  grad.addColorStop(0, hexToRgba(seriesColor, isLoss ? 0.03 : 0.24));
  grad.addColorStop(1, hexToRgba(seriesColor, isLoss ? 0.24 : 0.02));
  ctx.fillStyle = grad;
  ctx.beginPath();
  ctx.moveTo(xAt(0), yAt(points[0].pnlPct));
  for (let i = 1; i < points.length; i++) {
    ctx.lineTo(xAt(i), yAt(points[i].pnlPct));
  }
  ctx.lineTo(xAt(lastIdx), baseFillY);
  ctx.lineTo(xAt(0), baseFillY);
  ctx.closePath();
  ctx.fill();

  // PnL curve colored truthfully by gain/loss polarity
  ctx.strokeStyle = seriesColor;
  ctx.lineWidth = 2.4;
  ctx.beginPath();
  points.forEach((pt, idx) => {
    const x = xAt(idx);
    const y = yAt(pt.pnlPct);
    if (idx === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();

  // Point markers
  for (let i = 0; i < points.length; i++) {
    const x = xAt(i);
    const y = yAt(points[i].pnlPct);
    ctx.fillStyle = i === lastIdx ? colors.text : (points[i].pnlPct < 0 ? colors.loss : colors.profit);
    ctx.beginPath();
    ctx.arc(x, y, i === lastIdx ? 4 : 2.5, 0, Math.PI * 2);
    ctx.fill();
  }

  // Last value pill (includes real equity USDT)
  const lx = xAt(lastIdx);
  const ly = yAt(lastPt.pnlPct);
  const pillText = `${lastPt.pnlPct >= 0 ? "+" : ""}${lastPt.pnlPct.toFixed(2)}% · ${dec(lastPt.eq, 2)} USDT`;
  ctx.font = "700 11px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif";
  const pillW = ctx.measureText(pillText).width + 14;
  const pillX = Math.min(width - padR - pillW, Math.max(padL, lx - pillW / 2));
  const pillY = isLoss
    ? Math.min(height - padB - 20, ly + 8)
    : Math.max(padT + 2, ly - 24);
  ctx.fillStyle = isLoss ? colors.dangerSolid : colors.profit;
  ctx.beginPath();
  if (typeof ctx.roundRect === "function") ctx.roundRect(pillX, pillY, pillW, 18, 6);
  else ctx.rect(pillX, pillY, pillW, 18);
  ctx.fill();
  ctx.fillStyle = isLoss ? "#ffffff" : "#061512";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(pillText, pillX + pillW / 2, pillY + 9.5);

  // X-axis date labels (start, mid, end)
  ctx.fillStyle = colors.muted;
  ctx.font = "500 11px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif";
  ctx.textBaseline = "top";
  const labelIndices = points.length <= 2 ? [0, lastIdx] : [0, Math.floor(lastIdx / 2), lastIdx];
  const usedIdx = new Set();
  for (const idx of labelIndices) {
    if (usedIdx.has(idx)) continue;
    usedIdx.add(idx);
    const d = new Date(points[idx].ts);
    const txt = `${String(d.getDate()).padStart(2, "0")}/${String(d.getMonth() + 1).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
    ctx.textAlign = idx === 0 ? "left" : idx === lastIdx ? "right" : "center";
    ctx.fillText(txt, xAt(idx), height - padB + 7);
  }
}

function buildPositionDetailGrid(p, liveMark) {
  const grid = el("div", null, "tr-pos-detail-grid");
  const isBreakeven = p.tp1_hit && Math.abs(Number(p.stop) - Number(p.entry)) <= 1e-6;
  const tp1Text = p.tp1 == null
    ? "Không cấu hình"
    : p.tp1_hit
      ? `TP1 Hit (${price(p.tp1)})${isBreakeven ? " · SL đã dời về hòa vốn" : ""}`
      : `Chưa chạm (${price(p.tp1)})`;
  const items = [
    ["Position ID", p.id || "—"],
    ["Analysis ID", p.analysis_id ? recordLink(p.analysis_id.slice(0, 12) + "…", p.analysis_id) : "—"],
    ["Symbol / Direction", `${p.symbol} · ${formatDirectionLabel(p.direction)}`],
    ["Entry / Mark", `${price(p.entry)} / ${liveMark == null ? "Thiếu Mark Price" : price(liveMark)}`],
    ["Initial SL / Current SL", `${p.initial_stop != null ? price(p.initial_stop) : "—"} / ${price(p.stop)}`],
    ["TP1", p.tp1 != null ? price(p.tp1) : "—"],
    ["Target (TP)", price(p.target)],
    ["Quantity / Initial Qty", `${dec(p.quantity, 4)} / ${p.initial_quantity != null ? dec(p.initial_quantity, 4) : "—"}`],
    ["Margin", `${dec(p.margin, 2)} USDT`],
    ["Risk Amount", p.risk_amount != null ? `${dec(p.risk_amount, 2)} USDT` : "—"],
    ["Risk Percentage", p.risk_pct != null ? `${dec(p.risk_pct, 2)}%` : "—"],
    ["Leverage", `${dec(p.leverage, 1)}x`],
    ["Funding Net", `${signedDec(p.funding_net || 0, 2)} USDT`],
    ["Opened At", time(p.opened_at)],
    ["TP1 Hit State", tp1Text],
    ["Execution Mode", String(p.execution_mode || "paper").toUpperCase()],
  ];
  for (const [label, val] of items) {
    const cell = el("div", null, "tr-pos-detail-item");
    const strongEl = el("strong");
    if (val instanceof Node) strongEl.append(val);
    else strongEl.textContent = val;
    cell.append(el("span", label), strongEl);
    grid.append(cell);
  }
  return grid;
}

async function handleClosePositionClick(p) {
  if (closingPositionIds.has(p.id)) return;
  const pnlText = p.unrealized_pnl == null
    ? "Chưa đủ dữ liệu (thiếu Mark Price)"
    : `${signedDec(p.unrealized_pnl, 2)} USDT (${signedDec(p.roe_pct, 2, "%")})`;
  const ok = await showTraderConfirmDialog({
    title: `Xác nhận đóng vị thế ${p.symbol}`,
    lines: [
      `Bạn đang yêu cầu đóng thủ công vị thế ${p.symbol} (${formatDirectionLabel(p.direction)}).`,
    ],
    bullets: [
      `Entry: ${price(p.entry)}`,
      `SL / TP: ${price(p.stop)} / ${price(p.target)}`,
      `PnL tạm tính: ${pnlText}`,
    ],
    note: "Vị thế chỉ được cập nhật sau khi backend xác nhận đóng thành công.",
    confirmLabel: "Xác nhận đóng lệnh",
    confirmCls: "danger",
  });
  if (!ok) return;

  closingPositionIds.add(p.id);
  renderOpenPositions(lastRenderedTraderData || {open_positions: [], live_prices: {}});
  try {
    const res = await api("trader/close/" + encodeURIComponent(p.id), "POST");
    closingPositionIds.delete(p.id);
    expandedPositionIds.delete(p.id);
    renderTrader(res.state || res);
    status("trader-status", `Đã đóng thủ công lệnh ${p.symbol} (${p.direction}).`);
  } catch (err) {
    closingPositionIds.delete(p.id);
    renderOpenPositions(lastRenderedTraderData || {open_positions: [], live_prices: {}});
    status("trader-status", `Đóng lệnh ${p.symbol} thất bại: ${err.message}`, true);
  }
}

let lastRenderedTraderData = null;

function renderOpenPositions(data) {
  const host = $("trader-open");
  const countBadge = $("trader-open-count");
  if (!host) return;
  const list = data?.open_positions || [];
  const liveMap = data?.live_prices || {};
  if (countBadge) countBadge.textContent = String(list.length);

  if (!list.length) {
    const empty = el("div", null, "empty-state");
    empty.append(
      el("strong", "Chưa có vị thế nào đang mở."),
      el("p", "Bot vẫn có thể tiếp tục theo dõi thị trường theo cấu hình hiện tại."),
    );
    host.replaceChildren(empty);
    return;
  }

  const tableWrap = el("div", null, "table-scroll tr-pos-table-wrap");
  const grid = el("table");
  const header = grid.createTHead().insertRow();
  const cols = [
    {label: "Symbol", cls: ""},
    {label: "Hướng", cls: ""},
    {label: "KL · Ký quỹ", cls: "num"},
    {label: "Entry / Mark", cls: "num"},
    {label: "SL / TP", cls: "num"},
    {label: "PnL tạm tính", cls: "num"},
    {label: "Thao tác", cls: "col-actions"},
  ];
  for (const col of cols) {
    const th = el("th", col.label, col.cls);
    th.scope = "col";
    header.append(th);
  }

  const tbody = grid.createTBody();
  const mobileCards = el("div", null, "tr-pos-cards");

  for (const p of list) {
    const liveMark = p.mark_price ?? liveMap[p.symbol] ?? liveQuotes.get(p.symbol)?.mark_price;
    const isClosing = closingPositionIds.has(p.id);
    const isExpanded = expandedPositionIds.has(p.id);
    const isBreakeven = p.tp1_hit && Math.abs(Number(p.stop) - Number(p.entry)) <= 1e-6;

    const symNode = el("div", null, "tr-pos-sym");
    symNode.append(trCoinAvatar(p.symbol), recordLink(p.symbol, p.analysis_id));
    if (p.sleeve && sleeveShortLabels[p.sleeve]) {
      symNode.append(el("span", sleeveShortLabels[p.sleeve], "badge"));
    }

    const dirBadge = el("span", formatDirectionLabel(p.direction), `badge tr-dir-badge ${dirBadgeCls(p.direction)}`);

    const entryMarkNode = el("div", null, "tr-sltp-cell");
    entryMarkNode.append(
      el("span", price(p.entry)),
      liveMark == null ? el("span", "— (Thiếu giá)", "muted") : el("strong", price(liveMark)),
    );

    const sltpNode = el("div", null, "tr-sltp-cell");
    sltpNode.append(el("span", price(p.stop)), el("span", price(p.target), "muted"));
    if (p.tp1_hit) {
      const tp1Wrap = el("span", null, "tr-tp1-meta");
      tp1Wrap.append(el("span", "TP1 Hit", "badge done"));
      if (isBreakeven) tp1Wrap.append(el("span", "SL → Hòa vốn", "badge agent"));
      sltpNode.append(tp1Wrap);
    }

    const riskText = p.risk_pct != null
      ? `${dec(p.risk_pct, 2)}% · ${dec(p.leverage, 1)}x`
      : `${dec(p.leverage, 1)}x`;
    const qtyCell = el("div", null, "tr-sltp-cell");
    qtyCell.append(
      el("span", `${dec(p.quantity, 4)} (${dec(p.margin, 2)})`),
      el("span", `Rủi ro ${riskText}`, "muted"),
    );

    const pnlNode = p.unrealized_pnl == null
      ? el("span", "— · Thiếu Mark Price", "muted")
      : (() => {
        const box = el("div", null, "tr-sltp-cell");
        const cls = signedCls(p.unrealized_pnl);
        box.append(
          el("strong", `${signedDec(p.unrealized_pnl, 2)} USDT`, cls),
          el("span", signedDec(p.roe_pct, 2, "%"), cls),
        );
        return box;
      })();

    const detailBtn = button(isExpanded ? "Thu gọn" : "Chi tiết", () => {
      if (expandedPositionIds.has(p.id)) expandedPositionIds.delete(p.id);
      else expandedPositionIds.add(p.id);
      renderOpenPositions(lastRenderedTraderData || data);
    }, "secondary btn-xs");
    detailBtn.setAttribute("aria-expanded", String(isExpanded));

    const closeBtn = button(isClosing ? "Đang đóng…" : "Đóng", () => handleClosePositionClick(p), "danger btn-xs");
    closeBtn.disabled = isClosing;
    closeBtn.setAttribute("aria-label", `Đóng vị thế ${p.symbol}`);

    const actWrap = el("div", null, "tr-pos-actions");
    actWrap.append(closeBtn, detailBtn);

    const tr = tbody.insertRow();
    const cells = [
      symNode,
      dirBadge,
      qtyCell,
      entryMarkNode,
      sltpNode,
      pnlNode,
      actWrap,
    ];
    cells.forEach((val, idx) => {
      const td = tr.insertCell();
      if (cols[idx].cls) td.className = cols[idx].cls;
      if (val instanceof Node) td.append(val);
      else td.textContent = val ?? "—";
    });

    if (isExpanded) {
      const detailTr = tbody.insertRow();
      detailTr.className = "tr-pos-detail-row";
      const detailTd = detailTr.insertCell();
      detailTd.colSpan = cols.length;
      detailTd.append(buildPositionDetailGrid(p, liveMark));
    }

    // Mobile Card
    const cardEl = el("div", null, "tr-pos-card");
    const cHead = el("div", null, "tr-pos-card-head");
    const cSym = el("div", null, "tr-pos-sym");
    cSym.append(trCoinAvatar(p.symbol), recordLink(p.symbol, p.analysis_id), el("span", formatDirectionLabel(p.direction), `badge tr-dir-badge ${dirBadgeCls(p.direction)}`));
    if (p.tp1_hit) cSym.append(el("span", "TP1 Hit", "badge done"));
    cHead.append(cSym, p.unrealized_pnl == null
      ? el("span", "—", "muted")
      : el("strong", `${signedDec(p.unrealized_pnl, 2)} USDT`, signedCls(p.unrealized_pnl)));

    const cGrid = el("div", null, "tr-pos-card-grid");
    for (const [k, v] of [
      ["Entry / Mark", `${price(p.entry)} / ${liveMark == null ? "Thiếu giá" : price(liveMark)}`],
      ["SL / TP", `${price(p.stop)} / ${price(p.target)}`],
      ["Ký quỹ · KL", `${dec(p.margin, 2)} USDT (${dec(p.quantity, 4)})`],
      ["Rủi ro · Đòn bẩy", riskText],
    ]) {
      const kv = el("div", null, "tr-pos-detail-item");
      kv.append(el("span", k), el("strong", v));
      cGrid.append(kv);
    }

    const cAct = el("div", null, "tr-pos-card-actions");
    const mDetailBtn = button(isExpanded ? "Ẩn chi tiết" : "Chi tiết", () => {
      if (expandedPositionIds.has(p.id)) expandedPositionIds.delete(p.id);
      else expandedPositionIds.add(p.id);
      renderOpenPositions(lastRenderedTraderData || data);
    }, "secondary");
    const mCloseBtn = button(isClosing ? "Đang đóng…" : "Đóng lệnh", () => handleClosePositionClick(p), "danger");
    mCloseBtn.disabled = isClosing;
    cAct.append(mDetailBtn, mCloseBtn);

    cardEl.append(cHead, cGrid);
    if (isExpanded) cardEl.append(buildPositionDetailGrid(p, liveMark));
    cardEl.append(cAct);
    mobileCards.append(cardEl);
  }

  tableWrap.append(grid);
  host.replaceChildren(tableWrap, mobileCards);
}

function renderBotControlCard(data) {
  const a = data?.account || {};
  const orb = $("trader-status-orb");
  const stateEl = $("trader-control-state");
  const toggleChk = $("trader-auto-toggle");
  const toggleBtn = $("trader-toggle-btn");

  const ks = Boolean(data?.kill_switch ?? a.kill_switch);
  const autoOn = Boolean(a.auto_trade);

  if (orb) {
    orb.className = `tr-status-orb ${ks ? "is-kill" : autoOn ? "is-on" : "is-off"}`;
    orb.replaceChildren(trSvgIcon(ks ? "stop" : autoOn ? "play" : "pause"));
  }
  if (stateEl) {
    stateEl.className = `tr-control-state ${ks ? "is-kill" : autoOn ? "is-on" : "is-off"}`;
    stateEl.textContent = ks ? "Kill Switch Active" : autoOn ? "Đang bật Auto Trade" : "Đang tạm dừng mở lệnh";
  }
  if (toggleChk) {
    toggleChk.checked = !ks && autoOn;
    toggleChk.disabled = ks;
  }
  if (toggleBtn) {
    toggleBtn.disabled = ks;
    toggleBtn.textContent = autoOn ? "Tạm dừng" : "Bật Auto";
    toggleBtn.className = autoOn ? "secondary" : "tr-btn-primary";
  }
}

function renderRiskControl(data) {
  const cb = data?.circuit_breaker || {};
  const state = cb.state || "ACTIVE";
  const label = circuitBreakerLabels[state] || state;
  const badge = $("trader-cb-badge");
  const riskCard = $("trader-risk-card");
  const guardBanner = $("trader-risk-guard");
  const host = $("trader-risk-body");

  const badgeCls = state === "ACTIVE" ? "done"
    : (state === "KILL_SWITCH" || state === "EMERGENCY_PAUSED") ? "error" : "blocked";
  if (badge) {
    badge.textContent = label;
    badge.className = `badge ${badgeCls}`;
  }
  if (riskCard) {
    riskCard.classList.toggle("is-blocked", state === "KILL_SWITCH" || state === "EMERGENCY_PAUSED");
    riskCard.classList.toggle("is-paused", state === "PAUSED");
  }

  if (guardBanner) {
    if (state !== "ACTIVE") {
      guardBanner.hidden = false;
      guardBanner.className = `tr-banner tr-banner-risk${state === "PAUSED" ? " is-paused" : ""}`;
      const left = el("div");
      const head = el("div", null, "tr-banner-head");
      head.append(
        el("span", label, `badge ${badgeCls}`),
        el("span", cb.allowed === false ? "Hệ thống đang chặn mở lệnh mới theo Risk Engine." : state),
      );
      left.append(head);
      if (Array.isArray(cb.reasons) && cb.reasons.length) {
        const ul = el("ul", null, "tr-banner-reasons");
        for (const r of cb.reasons) ul.append(el("li", r));
        left.append(ul);
      }
      const right = el("div", null, "tr-banner-meta");
      right.textContent = lastTraderDataAt ? `Cập nhật ${new Date(lastTraderDataAt).toLocaleTimeString("vi-VN")}` : "";
      guardBanner.replaceChildren(left, right);
    } else {
      guardBanner.hidden = true;
      guardBanner.replaceChildren();
    }
  }

  if (!host) return;
  const nodes = [];

  if (cb.allowed === false || (Array.isArray(cb.reasons) && cb.reasons.length)) {
    const verdictCls = state === "PAUSED" ? "is-paused" : "is-blocked";
    const verdictBox = el("div", null, `tr-risk-verdict ${verdictCls}`);
    verdictBox.append(el("strong", "Risk Engine đang chặn mở lệnh mới."));
    if (Array.isArray(cb.reasons) && cb.reasons.length) {
      const ul = el("ul");
      for (const r of cb.reasons) ul.append(el("li", r));
      verdictBox.append(ul);
    }
    nodes.push(verdictBox);
  }

  const meterRows = [
    {
      label: "Rủi ro đang mở",
      val: cb.open_risk_pct,
      limit: cb.max_open_risk_pct,
      unit: "%",
    },
    {
      label: "Daily Loss",
      val: cb.daily_loss_pct,
      limit: cb.daily_loss_limit_pct,
      unit: "%",
    },
    {
      label: "Vị thế đang mở",
      val: cb.open_count,
      limit: cb.max_open_positions,
      unit: " lệnh",
      digits: 0,
    },
  ];

  const list = el("div", null, "tr-risk-list");
  for (const row of meterRows) {
    const rowEl = el("div", null, "tr-risk-meter-row");
    const hasVal = row.val != null && Number.isFinite(Number(row.val));
    const hasLimit = row.limit != null && Number.isFinite(Number(row.limit)) && Number(row.limit) > 0;
    const digits = row.digits ?? 2;
    const ratio = (hasVal && hasLimit) ? Math.max(0, Math.min(100, (Number(row.val) / Number(row.limit)) * 100)) : 0;
    const valCls = !hasVal ? "muted" : ratio >= 90 ? "negative" : ratio >= 65 ? "warn" : "positive";

    const valNode = el("strong", hasVal ? `${dec(row.val, digits)}${row.unit}` : "Thiếu dữ liệu", `tr-risk-meter-val ${valCls}`);
    const meter = el("div", null, "tr-risk-meter");
    if (hasVal && hasLimit) {
      const fill = el("div", null, `tr-risk-meter-fill${ratio >= 90 ? " danger" : ratio >= 65 ? " warn" : ""}`);
      fill.style.width = `${ratio.toFixed(1)}%`;
      meter.append(fill);
    }
    const capNode = el("span", hasLimit ? `≤ ${dec(row.limit, digits)}${row.unit}` : "—", "tr-risk-meter-cap");

    rowEl.append(el("span", row.label, "tr-risk-meter-label"), valNode, meter, capNode);
    list.append(rowEl);
  }
  nodes.push(list);

  const kv = el("div", null, "tr-risk-kv");
  const dailyPnlBox = el("div", null, "tr-risk-kv-box");
  dailyPnlBox.append(
    el("span", "Daily PnL"),
    el("strong", cb.daily_pnl == null ? "Chưa đủ dữ liệu" : `${signedDec(cb.daily_pnl, 2)} USDT`, cb.daily_pnl == null ? "muted" : signedCls(cb.daily_pnl)),
  );
  const streakBox = el("div", null, "tr-risk-kv-box");
  const streakVal = cb.losing_streak == null ? "Chưa đủ dữ liệu" : `${cb.losing_streak} lệnh`;
  const streakCls = cb.losing_streak == null ? "muted" : cb.losing_streak >= 3 ? "negative" : cb.losing_streak >= 2 ? "warn" : "";
  streakBox.append(
    el("span", "Losing Streak"),
    el("strong", streakVal, streakCls),
  );
  kv.append(dailyPnlBox, streakBox);
  nodes.push(kv);

  host.replaceChildren(...nodes);
}

function renderConfigSummary(data) {
  const kvHost = $("trader-config-kv");
  const badge = $("trader-config-badge");
  const a = data?.account || {};
  const profile = a.risk_profile || "balanced";
  const maxRisk = a.max_risk_pct ?? 1.5;
  const maxLev = a.max_leverage ?? 3;
  const slipBps = a.slippage_bps ?? 2.0;

  if (badge) {
    badge.textContent = a.auto_trade ? "Đã áp dụng · Auto" : "Đã áp dụng · Tắt Auto";
    badge.className = `badge ${a.auto_trade ? "done" : "blocked"}`;
  }
  if (!kvHost) return;

  const syms = traderWatchlistDraft.length
    ? traderWatchlistDraft
    : Array.isArray(data?.watchlist) ? data.watchlist : [];
  const symsPreview = syms.length ? `${syms.slice(0, 3).join(", ")}${syms.length > 3 ? ` (+${syms.length - 3})` : ""}` : "—";

  const isExchange = (data?.mode || "paper") !== "paper";
  const walletLabel = isExchange
    ? (data.exchange_wallet?.wallet != null ? `${dec(data.exchange_wallet.wallet, 2)} USDT (Ví sàn Demo)` : "Chưa đồng bộ ví sàn")
    : `${dec(a.initial_capital, 2)} USDT`;
  const pairs = [
    ["Khẩu vị rủi ro", `${riskProfileLabels[profile] || profile} (≤${dec(maxRisk, 2)}% · ≤${dec(maxLev, 1)}x)`],
    [isExchange ? "Nguồn vốn" : "Vốn ban đầu", walletLabel],
    ["Symbol theo dõi", symsPreview],
    [isExchange ? "Xác nhận & Thực thi" : "Xác nhận & Slippage", isExchange ? "Nến 15m · Khớp lệnh thật trên sàn Demo" : `Nến 15m · ${dec(slipBps, 1)} bps`],
  ];
  const nodes = [];
  for (const [k, v] of pairs) {
    nodes.push(el("span", k), el("strong", v));
  }
  kvHost.replaceChildren(...nodes);
}

function renderExecutionWatch(data) {
  const host = $("trader-signals");
  if (!host) return;
  const openList = data.open_positions || [];
  const liveMap = data.live_prices || {};
  const openSymbols = new Set(openList.map((p) => p.symbol));
  const openDirections = new Map(openList.map((p) => [p.symbol, p.direction]));
  const openAnalyses = new Set(openList.map((p) => p.analysis_id));
  const nowTs = Date.now();

  const buildSignalRow = (sig) => {
    const expired = !sig.expires_at || nowTs >= sig.expires_at;
    const opened = openAnalyses.has(sig.id);
    const sameSymbolOpen = openSymbols.has(sig.symbol);
    const isOppositeToOpen = sameSymbolOpen && openDirections.get(sig.symbol) !== sig.direction;
    const stateLabel = executionLabel(sig.execution) || (opened ? "Đang mở lệnh"
      : expired ? "Hết hạn"
      : isOppositeToOpen ? (nowTs < sig.confirmation_at ? "Chờ xác nhận 15m để xử lý vị thế ngược chiều" : "Kiểm tra xác nhận 15m đóng lệnh cũ")
      : sameSymbolOpen ? "Đã có vị thế cùng mã"
      : nowTs < sig.confirmation_at ? "Chờ nến 15m đóng"
      : "Kiểm tra nến và giá khớp");
    const liveMark = sig.mark_price ?? liveMap[sig.symbol] ?? liveQuotes.get(sig.symbol)?.mark_price;
    const liveNode = liveMark == null ? "—" : el("strong", price(liveMark));
    const rrText = sig.live_rr != null && !openSymbols.has(sig.symbol) && !expired
      ? `${dec(sig.risk_reward, 2)} (live ${dec(sig.live_rr, 2)})`
      : dec(sig.risk_reward, 2);
    const sltpCell = el("div", null, "tr-sltp-cell");
    sltpCell.append(el("span", price(sig.stop)), el("span", price(sig.target), "muted"));
    const symCell = el("div", null, "tr-pos-sym");
    symCell.append(trCoinAvatar(sig.symbol), recordLink(sig.symbol, sig.id));
    return [
      shortTime(sig.created_at),
      symCell,
      el("span", formatDirectionLabel(sig.direction), `badge tr-dir-badge ${expired ? "" : dirBadgeCls(sig.direction)}`),
      price(sig.entry),
      liveNode,
      sltpCell,
      rrText,
      el("span", [stateLabel, formatEntryCondition(sig.entry_condition)].filter(Boolean).join(" · "), "execution-detail"),
    ];
  };

  const allSignals = data.recent_signals || [];
  const activeSignals = allSignals.filter((sig) => sig.expires_at && nowTs < sig.expires_at);
  const expiredSignals = allSignals.filter((sig) => !sig.expires_at || nowTs >= sig.expires_at);
  const primaryList = (activeSignals.length ? activeSignals : allSignals).slice(0, 5);
  const primaryIds = new Set(primaryList.map((s) => s.id));
  const extraSignals = allSignals.filter((s) => !primaryIds.has(s.id));
  const keepExtraOpen = host.querySelector("details")?.open;

  const signalHeaders = [
    "Thời gian", "Symbol", "Chiều",
    {label: "Entry", cls: "num"},
    {label: "Mark Price", cls: "num"},
    {label: "SL / TP", cls: "num"},
    {label: "R/R", cls: "num"},
    "Trạng thái thực thi",
  ];
  const nodes = [
    table(
      signalHeaders,
      primaryList.map(buildSignalRow),
      "Hiện chưa có tín hiệu LONG/SHORT nào gần đây.",
    ),
  ];
  if (extraSignals.length) {
    const det = el("details");
    det.open = Boolean(keepExtraOpen);
    const label = activeSignals.length
      ? `Xem thêm ${extraSignals.length} tín hiệu khác / hết hạn (${expiredSignals.length} hết hạn)`
      : `Xem thêm ${extraSignals.length} tín hiệu cũ hơn`;
    det.append(el("summary", label), table(signalHeaders, extraSignals.map(buildSignalRow)));
    nodes.push(det);
  }
  host.replaceChildren(...nodes);
}

function renderClosedPositions(data) {
  const host = $("trader-closed");
  if (!host) return;
  const closedList = data.closed_positions || [];
  const keepExtraOpen = host.querySelector("details")?.open;

  const cols = [
    "Đóng lúc",
    "Symbol",
    "Chiều",
    {label: "Entry", cls: "num"},
    {label: "Exit", cls: "num"},
    "Lý do",
    {label: "Lãi/Lỗ ròng", cls: "num"},
  ];

  const mapRow = (p) => {
    const reasonCls = p.close_reason === "TP" ? "done"
      : (p.close_reason === "SL" || p.close_reason === "REGIME_DISLOCATED" || p.close_reason === "KILL_SWITCH") ? "error" : "blocked";
    const reasonBadge = el("span", closeReasonLabel(p.close_reason), `badge ${reasonCls}`);
    const noteParts = [
      p.close_note,
      `Phí: ${dec((p.entry_fee || 0) + (p.exit_fee || 0), 2)} USDT`,
      `Funding ròng: ${signedDec(p.funding_net || 0, 2)} USDT`,
    ].filter(Boolean);
    reasonBadge.title = noteParts.join(" · ");

    const pnl = p.realized_pnl == null
      ? el("span", "—", "muted")
      : el("strong", `${signedDec(p.realized_pnl, 2)} USDT`, signedCls(p.realized_pnl));

    const symCell = el("div", null, "tr-pos-sym");
    symCell.append(trCoinAvatar(p.symbol), recordLink(p.symbol, p.analysis_id));

    return [
      shortTime(p.closed_at),
      symCell,
      el("span", formatDirectionLabel(p.direction), `badge tr-dir-badge ${dirBadgeCls(p.direction)}`),
      price(p.entry),
      price(p.exit_price),
      reasonBadge,
      pnl,
    ];
  };

  const topRows = closedList.slice(0, 5);
  const restRows = closedList.slice(5);
  const nodes = [
    table(cols, topRows.map(mapRow), "Chưa có giao dịch nào đã đóng."),
  ];
  if (restRows.length) {
    const det = el("details");
    det.open = Boolean(keepExtraOpen);
    det.append(el("summary", `Xem thêm ${restRows.length} giao dịch đã đóng gần đây`), table(cols, restRows.map(mapRow)));
    nodes.push(det);
  }
  host.replaceChildren(...nodes);
}

function renderTrader(data) {
  if (!data || !data.account || !data.summary) return;
  lastRenderedTraderData = data;
  traderInitialLoaded = true;
  lastTraderDataAt = Date.now();
  updateAsideAccount(data);

  const a = data.account;
  const mode = (data.mode || "paper").toUpperCase();
  currentTraderMode = mode;
  currentKillSwitch = Boolean(data.kill_switch ?? a.kill_switch);
  currentOpenSymbols = new Set((data.open_positions || []).map((p) => p.symbol));

  const modeBadge = $("trader-mode-badge");
  if (modeBadge) {
    modeBadge.textContent = mode;
    modeBadge.className = `badge tr-mode-badge ${mode === "LIVE" ? "tr-mode-live" : mode === "TESTNET" ? "tr-mode-testnet" : "tr-mode-paper"}`;
  }
  const reconcileBtn = $("trader-reconcile");
  if (reconcileBtn) reconcileBtn.hidden = mode === "PAPER";

  const demoBanner = $("trader-demo-banner");
  if (demoBanner) {
    if (mode === "TESTNET" && !data.credentials_configured) {
      demoBanner.hidden = false;
      const link = el("a", "Mở Cài đặt Binance Demo →", "btn-link compact");
      link.href = "#settings";
      demoBanner.replaceChildren(
        el("div", "Chưa kết nối API Key Binance Demo — hệ thống không dùng ví giả. Vui lòng nhập API Key Demo trong mục Cài đặt để lấy số dư ví thật và giao dịch."),
        link,
      );
    } else if (mode === "TESTNET" && !data.entries_enabled) {
      demoBanner.hidden = false;
      const link = el("a", "Bật đặt lệnh Demo →", "btn-link compact");
      link.href = "#settings";
      demoBanner.replaceChildren(
        el("div", "Tài khoản Binance Demo đang ở chế độ chỉ đọc (tắt mở lệnh mới). Bật tùy chọn Cho phép Bot mở lệnh mới trong Cài đặt để giao dịch."),
        link,
      );
    } else {
      demoBanner.hidden = true;
      demoBanner.replaceChildren();
    }
  }

  const formEl = $("trader-form");
  const isPaperMode = mode === "PAPER";
  if (formEl) {
    const capWrap = formEl.elements.initial_capital?.closest("label");
    const slipWrap = formEl.elements.slippage_bps?.closest("label");
    if (capWrap) capWrap.hidden = !isPaperMode;
    if (slipWrap) slipWrap.hidden = !isPaperMode;
  }
  const dangerZone = $("trader-reset")?.closest(".tr-danger-zone");
  if (dangerZone) dangerZone.hidden = !isPaperMode;

  const ksBtn = $("trader-kill-switch");
  if (ksBtn) {
    ksBtn.textContent = currentKillSwitch ? "Tắt Kill Switch" : "Kill Switch khẩn cấp";
    ksBtn.className = `tr-ks-btn ${currentKillSwitch ? "secondary" : "danger"}`;
  }

  if (currentKillSwitch) {
    setTraderBadge("kill", "KILL SWITCH ACTIVE");
  } else if (a.auto_trade) {
    setTraderBadge("on", "AUTO TRADING: ON");
  } else {
    setTraderBadge("off", "AUTO TRADING: OFF");
  }

  renderBotControlCard(data);
  updateTraderConnectionStrip(data);
  updateRestoreAvailability(mode);

  const profile = a.risk_profile || "balanced";
  const maxRisk = a.max_risk_pct ?? 1.5;
  const maxLev = a.max_leverage ?? 3;
  const slipBps = a.slippage_bps ?? 2.0;
  if (formEl && !$("trader-capital-details")?.open) {
    const form = formEl.elements;
    form.auto_trade.checked = Boolean(a.auto_trade);
    form.initial_capital.value = a.initial_capital;
    form.risk_profile.value = profile;
    form.max_risk_pct.value = maxRisk;
    form.max_leverage.value = maxLev;
    if (form.slippage_bps) form.slippage_bps.value = slipBps;
  }
  const capSummary = $("trader-capital-summary");
  if (capSummary) {
    capSummary.textContent = "Chỉnh sửa cấu hình chi tiết";
  }

  renderAccountOverview(data);
  renderPerformanceChart(data);
  renderRiskControl(data);
  if (Array.isArray(data.watchlist)) syncTraderWatchlistFromServer(data.watchlist);
  else renderTraderWatchlist();
  renderConfigSummary(data);
  renderQuantAndPortfolioRisk(data.quant_metrics, data.portfolio_risk);
  renderOpenPositions(data);
  renderExecutionWatch(data);
  renderClosedPositions(data);
}

async function loadTrader() {
  const reqEpoch = ++traderDataEpoch;
  if (!traderInitialLoaded) renderTraderSkeleton();
  try {
    const data = await api("trader");
    if (reqEpoch !== traderDataEpoch) {
      if (Array.isArray(data?.watchlist)) syncTraderWatchlistFromServer(data.watchlist);
      return;
    }
    renderTrader(data);
    status("trader-status", data.closed_now?.length
      ? `Hệ thống vừa tự động đóng ${data.closed_now.length} lệnh.`
      : "");
  } catch (error) {
    if (!traderInitialLoaded) {
      $("trader-stats")?.replaceChildren(el("div", "Không tải được tổng quan tài khoản.", "empty-state"));
      $("trader-open")?.replaceChildren(el("p", "Không tải được dữ liệu vị thế.", "panel-note"));
      $("trader-signals")?.replaceChildren(el("p", "Không tải được trạng thái vào lệnh.", "panel-note"));
      $("trader-risk-body")?.replaceChildren(el("p", "Không tải được trạng thái Risk Guard.", "panel-note"));
    } else {
      updateTraderConnectionStrip(lastRenderedTraderData);
    }
    const stalePrefix = traderInitialLoaded ? "Lỗi tải dữ liệu mới (đang giữ dữ liệu cũ): " : "";
    status("trader-status", stalePrefix + error.message, true, loadTrader);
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
    traderSocket.onopen = null;
    traderSocket.onclose = null;
    traderSocket.onerror = null;
    traderSocket.onmessage = null;
    try { traderSocket.close(); } catch (_) {}
    traderSocket = null;
  }
  traderWsConnected = false;
}

function connectTraderSocket() {
  closeTraderSocket();
  const h = location.hash || "#trader";
  if (h !== "#trader") return;
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/api/trader/ws`);
  traderSocket = ws;
  ws.onopen = () => {
    if (traderSocket !== ws) return;
    traderWsConnected = true;
    const shouldRefreshFull = traderWsHadDisconnect;
    traderWsHadDisconnect = false;
    updateTraderConnectionStrip(lastRenderedTraderData);
    if (shouldRefreshFull) loadTrader();
  };
  ws.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data);
      traderDataEpoch += 1;
      traderWsConnected = true;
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
    traderWsConnected = false;
    traderWsHadDisconnect = true;
    if ((location.hash || "#trader") === "#trader") {
      updateTraderConnectionStrip(lastRenderedTraderData);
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

async function loadLogs({fromTimer = false} = {}) {
  if (fromTimer && document.hidden) return;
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

function normalizeCoinInput(raw) {
  let token = String(raw || "").trim().toUpperCase().replace(/[^A-Z0-9]/g, "");
  if (!token) return "";
  if (!token.endsWith("USDT")) {
    const withUsdt = `${token}USDT`;
    if (!traderAvailableSymbols.length || traderAvailableSymbols.includes(withUsdt)) {
      token = withUsdt;
    } else if (traderAvailableSymbols.includes(`1000${withUsdt}`)) {
      token = `1000${withUsdt}`;
    } else {
      token = withUsdt;
    }
  }
  return token;
}

function syncTraderWatchlistFromServer(symbols) {
  if (traderWatchlistDirty) return;
  traderWatchlistDraft = Array.from(new Set((symbols || []).map((s) => String(s).toUpperCase()).filter(Boolean)));
  renderTraderWatchlist();
}

function renderTraderWatchlist() {
  const chipsHost = $("trader-watchlist-chips");
  const badgeEl = $("trader-watchlist-badge");
  const saveBtn = $("trader-watchlist-save");
  if (!chipsHost) return;

  const count = traderWatchlistDraft.length;
  if (badgeEl) {
    badgeEl.textContent = `${count}/12 mã${traderWatchlistDirty ? " · Chưa lưu" : ""}`;
    badgeEl.className = `badge ${traderWatchlistDirty ? "blocked" : count > 0 ? "done" : "error"}`;
  }
  if (saveBtn) saveBtn.disabled = count === 0;

  if (!count) {
    chipsHost.replaceChildren(el("span", "Chưa có coin nào trong danh mục. Hãy thêm ít nhất một symbol USDT Perpetual.", "watchlist-empty"));
    return;
  }
  chipsHost.replaceChildren(...traderWatchlistDraft.map((sym) => {
    const chip = el("span", null, "coin-chip");
    const label = el("span", sym, "coin-chip-name");
    const hasOpenPos = currentOpenSymbols.has(sym);
    const removeBtn = button("×", () => {
      if (hasOpenPos) {
        status("trader-watchlist-status", `${sym} đang có vị thế mở. Không nên xóa khỏi danh mục khi lệnh chưa đóng.`, true);
        return;
      }
      traderWatchlistDraft = traderWatchlistDraft.filter((s) => s !== sym);
      traderWatchlistDirty = true;
      renderTraderWatchlist();
      status("trader-watchlist-status", `Đã gỡ ${sym} khỏi bản nháp (chưa lưu).`);
    }, "coin-chip-remove");
    removeBtn.title = hasOpenPos ? `${sym} đang có vị thế mở` : `Gỡ ${sym}`;
    removeBtn.setAttribute("aria-label", `Gỡ ${sym}`);
    chip.append(label);
    if (hasOpenPos) chip.append(el("span", "•", "warn"));
    chip.append(removeBtn);
    return chip;
  }));
}

async function loadTraderSymbolCatalog() {
  if (traderSymbolsLoaded) return;
  traderSymbolsLoaded = true;
  try {
    const res = await api("market/symbols");
    traderAvailableSymbols = Array.isArray(res?.symbols) ? res.symbols : [];
    const datalist = $("trader-coin-datalist");
    if (datalist && traderAvailableSymbols.length) {
      datalist.replaceChildren(...traderAvailableSymbols.map((sym) => {
        const opt = document.createElement("option");
        opt.value = sym;
        return opt;
      }));
    }
  } catch {
    traderSymbolsLoaded = false;
  }
}

function addCoinsToDraft(rawTokens) {
  const list = Array.isArray(rawTokens) ? rawTokens : String(rawTokens || "").split(/[,\s]+/);
  let added = 0;
  for (const raw of list) {
    const sym = normalizeCoinInput(raw);
    if (!sym) continue;
    if (traderAvailableSymbols.length && !traderAvailableSymbols.includes(sym)) {
      status("trader-watchlist-status", `Mã ${sym} không có trong danh sách Binance USDT Perpetual đang giao dịch.`, true);
      continue;
    }
    if (traderWatchlistDraft.includes(sym)) continue;
    if (traderWatchlistDraft.length >= 12) {
      status("trader-watchlist-status", "Danh mục hỗ trợ tối đa 12 mã coin cùng lúc.", true);
      break;
    }
    traderWatchlistDraft.push(sym);
    added += 1;
  }
  if (added > 0) {
    traderWatchlistDirty = true;
    status("trader-watchlist-status", `Đã thêm ${added} mã vào bản nháp (bấm "Lưu danh mục & Áp dụng" để kích hoạt).`);
    renderTraderWatchlist();
  }
}

function bindTraderWatchlistPicker() {
  const card = $("trader-watchlist-card");
  if (!card || card.dataset.bound) return;
  card.dataset.bound = "1";
  loadTraderSymbolCatalog();

  const input = $("trader-coin-input");
  const addBtn = $("trader-coin-add");
  const saveBtn = $("trader-watchlist-save");
  const presets = $("trader-watchlist-presets");

  const handleAdd = () => {
    if (!input) return;
    const val = input.value.trim();
    if (!val) return;
    addCoinsToDraft(val);
    input.value = "";
    input.focus();
  };

  if (addBtn) addBtn.addEventListener("click", handleAdd);
  if (input) {
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        handleAdd();
      }
    });
  }

  if (presets) {
    const undoBtn = $("trader-watchlist-undo");
    if (undoBtn && !undoBtn.dataset.bound) {
      undoBtn.dataset.bound = "1";
      undoBtn.addEventListener("click", () => {
        if (!Array.isArray(traderWatchlistBackupDraft)) return;
        traderWatchlistDraft = [...traderWatchlistBackupDraft];
        traderWatchlistBackupDraft = null;
        traderWatchlistDirty = true;
        undoBtn.hidden = true;
        renderTraderWatchlist();
        status("trader-watchlist-status", "Đã khôi phục danh mục nháp trước khi xóa.");
      });
    }
    presets.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-preset]");
      if (!btn) return;
      const key = btn.dataset.preset;
      if (key === "clear") {
        traderWatchlistBackupDraft = [...traderWatchlistDraft];
        const keptOpen = traderWatchlistDraft.filter((sym) => currentOpenSymbols.has(sym));
        traderWatchlistDraft = keptOpen;
        traderWatchlistDirty = true;
        if (undoBtn) undoBtn.hidden = false;
        renderTraderWatchlist();
        status(
          "trader-watchlist-status",
          keptOpen.length
            ? `Đã xóa các mã chưa mở lệnh; giữ lại ${keptOpen.join(", ")} đang có vị thế mở.`
            : "Đã xóa danh mục tạm — hãy chọn ít nhất 1 mã rồi bấm Lưu (hoặc bấm Hoàn tác).",
        );
        return;
      }
      if (undoBtn) undoBtn.hidden = true;
      if (key === "default10") {
        traderWatchlistDraft = [...WATCHLIST_PRESETS.default10];
        traderWatchlistDirty = true;
        renderTraderWatchlist();
        status("trader-watchlist-status", "Đã nạp 10 mã mặc định vào bản nháp (bấm \"Lưu danh mục & Áp dụng\" để kích hoạt).");
        return;
      }
      const presetSyms = WATCHLIST_PRESETS[key] || [];
      addCoinsToDraft(presetSyms);
    });
  }

  if (saveBtn) {
    saveBtn.addEventListener("click", async () => {
      if (!traderWatchlistDraft.length) {
        status("trader-watchlist-status", "Vui lòng chọn ít nhất 1 mã coin để theo dõi và trade.", true);
        return;
      }
      const okSave = await showTraderConfirmDialog({
        title: "Áp dụng danh mục theo dõi mới?",
        lines: [
          `Danh mục sẽ cập nhật thành ${traderWatchlistDraft.length} mã (${traderWatchlistDraft.join(", ")}).`,
        ],
        bullets: [
          "Bot chỉ quét và mở lệnh mới trên các mã trong danh mục này.",
          "Nếu trước đó có cấu hình phân bổ Sleeve tùy chỉnh, hệ thống sẽ đặt lại về mặc định theo danh mục mới.",
        ],
        confirmLabel: "Lưu & Áp dụng",
        confirmCls: "primary",
      });
      if (!okSave) return;

      saveBtn.disabled = true;
      const prevLabel = saveBtn.textContent;
      saveBtn.textContent = "Đang lưu…";
      status("trader-watchlist-status", "Đang lưu danh mục và áp dụng cấu hình…");
      try {
        const watchlistStr = traderWatchlistDraft.join(",");
        const updated = await api("settings", "PUT", {watchlist_symbols: watchlistStr});
        try {
          await api("sleeves", "DELETE");
        } catch {
          // Ignore if already cleared
        }
        traderWatchlistDirty = false;
        traderWatchlistBackupDraft = null;
        if ($("trader-watchlist-undo")) $("trader-watchlist-undo").hidden = true;
        const savedSyms = String(updated?.watchlist_symbols || watchlistStr).split(",").filter(Boolean);
        traderWatchlistDraft = savedSyms;
        renderTraderWatchlist();
        if (lastRenderedTraderData) renderConfigSummary(lastRenderedTraderData);
        status("trader-watchlist-status", `Đã lưu và áp dụng ${savedSyms.length} mã coin (${savedSyms.join(", ")}).`);
        if (typeof loadSettings === "function") loadSettings();
        if (typeof loadMarketOverview === "function") loadMarketOverview();
      } catch (err) {
        status("trader-watchlist-status", err.message, true);
      } finally {
        saveBtn.textContent = prevLabel;
        saveBtn.disabled = traderWatchlistDraft.length === 0;
      }
    });
  }
}

document.addEventListener("DOMContentLoaded", bindTraderWatchlistPicker);

function renderQuantAndPortfolioRisk(quant, prisk) {
  const host = $("trader-quant-metrics");
  const badgeEl = $("trader-turbulence-badge");
  const summaryEl = $("trader-quant-summary");
  const alertEl = $("trader-turbulence-alert");
  const corrEl = $("trader-corr-note");
  if (!host) return;

  const turb = prisk?.turbulence || {};
  const state = turb.state || "ELEVATED";
  const hasTurb = turb.status === "ok";
  if (badgeEl) {
    if (hasTurb) {
      const cls = state === "EXTREME" ? "error" : state === "ELEVATED" ? "blocked" : "done";
      const valParts = [
        turb.value != null ? dec(turb.value, 2) : null,
        turb.percentile != null ? `P${dec(turb.percentile, 0)}` : null,
      ].filter(Boolean).join(" · ");
      badgeEl.textContent = valParts ? `Turbulence: ${state} (${valParts})` : `Turbulence: ${state}`;
      badgeEl.className = `badge ${cls}`;
    } else {
      badgeEl.textContent = "Chưa đủ dữ liệu";
      badgeEl.className = "badge";
    }
  }

  const q = quant || {};
  if (summaryEl) {
    if (hasTurb) {
      const symsUsed = Array.isArray(turb.symbols_used) ? turb.symbols_used.length : 0;
      const mult = prisk?.risk_multiplier != null ? `${dec(prisk.risk_multiplier, 2)}x` : "—";
      summaryEl.textContent = `Turbulence ${state} (${symsUsed} mã · ${turb.samples ?? 0} nến 1H) · Hệ số điều chỉnh rủi ro: ${mult}.`;
    } else {
      summaryEl.textContent = "Đang tích lũy dữ liệu nến 1H để đánh giá độ nhiễu loạn và tương quan danh mục.";
    }
  }

  if (alertEl) {
    if (prisk?.block_speculative) {
      alertEl.hidden = false;
      alertEl.textContent = "Turbulence EXTREME: Risk Engine đang chặn mở mới các lệnh thuộc nhóm đầu cơ chịu tác động.";
    } else {
      alertEl.hidden = true;
      alertEl.textContent = "";
    }
  }

  const hasAnyQuant = [q.sharpe_ratio, q.sortino_ratio, q.max_drawdown_pct, q.profit_factor, q.expectancy_usdt, q.alpha_vs_btc_pct]
    .some((v) => v != null);

  if (!hasAnyQuant && !hasTurb) {
    host.replaceChildren(el("div", "Đang tích lũy dữ liệu lịch sử để tính các chỉ số Quant và Portfolio Risk.", "empty-state tr-span-all"));
  } else {
    const cards = [
      [
        "Sharpe / Sortino",
        `${q.sharpe_ratio == null ? "—" : dec(q.sharpe_ratio, 2)} / ${q.sortino_ratio == null ? "—" : dec(q.sortino_ratio, 2)}`,
        "",
      ],
      [
        "Max Drawdown",
        q.max_drawdown_pct == null
          ? "—"
          : `${dec(q.max_drawdown_pct, 2)}%${q.max_drawdown_usdt != null ? ` (-${dec(q.max_drawdown_usdt, 2)} USDT)` : ""}`,
        q.max_drawdown_pct != null && q.max_drawdown_pct > 0 ? "negative" : "",
      ],
      [
        "Profit Factor / Expectancy",
        `${q.profit_factor == null ? "—" : dec(q.profit_factor, 2)} · ${q.expectancy_usdt == null ? "—" : signedDec(q.expectancy_usdt, 2) + " USDT"}`,
        q.expectancy_usdt == null ? "" : signedCls(q.expectancy_usdt),
      ],
      [
        "Alpha vs BTC (Buy&Hold)",
        q.alpha_vs_btc_pct == null
          ? "—"
          : `${signedDec(q.alpha_vs_btc_pct, 2, "%")}${q.btc_baseline_return_pct != null ? ` (BTC ${signedDec(q.btc_baseline_return_pct, 2, "%")})` : ""}`,
        q.alpha_vs_btc_pct == null ? "" : signedCls(q.alpha_vs_btc_pct),
      ],
    ];
    host.replaceChildren(...cards.map(([label, val, cls]) => {
      const box = el("div", null, "tr-quant-box");
      box.append(el("span", label), el("strong", val, cls || ""));
      return box;
    }));
  }

  if (corrEl) {
    const pairs = prisk?.top_correlated_pairs || [];
    if (pairs.length) {
      const title = el("div", "Tương quan cặp đáng chú ý:");
      const chips = el("div", null, "tr-corr-chips");
      for (const p of pairs) {
        chips.append(el("span", `${p.a} ↔ ${p.b}: ${dec(p.correlation, 2)}`, "tr-corr-chip"));
      }
      corrEl.replaceChildren(title, chips);
    } else {
      corrEl.replaceChildren();
    }
  }
}

function syncLogTimer(active) {
  if (logTimer) {
    clearInterval(logTimer);
    logTimer = null;
  }
  if (active && $("log-auto").checked) {
    logTimer = setInterval(() => loadLogs({fromTimer: true}), 5000);
  }
}
