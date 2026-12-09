"use strict";
// Market movers leaderboard, live mark quotes, multi-timeframe view and canvas chart.

let moversData = null;
let moversTab = "watchlist_items";
let moversQuery = "";
let moversLoading = false;

const MOVERS_TABS = [
  ["watchlist_items", "Theo dõi"],
  ["trending", "Đang Trend"],
  ["gainers", "Top Tăng"],
  ["losers", "Top Giảm"],
  ["volume", "Top Volume"],
  ["funding", "Funding"],
];

function fmtCompactUsd(value) {
  if (value == null || Number.isNaN(Number(value))) return "—";
  const n = Number(value);
  const a = Math.abs(n);
  if (a >= 1e9) return "$" + dec(n / 1e9, 2) + "B";
  if (a >= 1e6) return "$" + dec(n / 1e6, 2) + "M";
  if (a >= 1e3) return "$" + dec(n / 1e3, 1) + "K";
  return "$" + dec(n, 0);
}

function selectMarketSymbol(symbol) {
  const select = $("market-symbol");
  if (select) {
    const exists = [...select.options].some((opt) => opt.value === symbol);
    if (!exists) {
      const opt = document.createElement("option");
      opt.value = symbol;
      opt.textContent = symbol;
      select.append(opt);
    }
    select.value = symbol;
  }
  syncActiveQuote();
  renderLiveQuotes();
  loadMarket(symbol);
  $("market-chart-panel")?.scrollIntoView({behavior: "smooth", block: "start"});
}

async function toggleWatchlistSymbol(symbol) {
  const exists = appWatchlist.includes(symbol);
  if (exists && appWatchlist.length <= 1) {
    status("movers-status", "Danh sách theo dõi cần ít nhất 1 hợp đồng.", true);
    return;
  }
  if (!exists && appWatchlist.length >= 12) {
    status("movers-status", "Danh sách theo dõi hỗ trợ tối đa 12 hợp đồng.", true);
    return;
  }
  const next = exists ? appWatchlist.filter((s) => s !== symbol) : [...appWatchlist, symbol];
  status("movers-status", `Đang cập nhật Watchlist cho ${symbol}…`);
  try {
    const saved = await api("settings", "PUT", {watchlist_symbols: next.join(",")});
    const updatedList = Array.isArray(saved?.watchlist) ? saved.watchlist : next;
    syncWatchlistSelectors(updatedList);
    if (moversData) {
      moversData.watchlist = updatedList;
      const watchSet = new Set(updatedList);
      for (const key of ["watchlist_items", "trending", "gainers", "losers", "volume", "funding"]) {
        for (const item of moversData[key] || []) {
          item.in_watchlist = watchSet.has(item.symbol);
        }
      }
      if (exists) {
        moversData.watchlist_items = (moversData.watchlist_items || []).filter((item) => item.symbol !== symbol);
      }
      renderMovers();
      if (!exists && typeof loadMovers === "function") loadMovers(true);
    }
    overview();
    refreshLiveQuotes();
    status("movers-status", exists ? `Đã bỏ ${symbol} khỏi Watchlist.` : `Đã thêm ${symbol} vào Watchlist.`);
  } catch (error) {
    status("movers-status", error.message, true);
  }
}

function renderMoversTabs() {
  const host = $("movers-tabs");
  if (!host) return;
  const watchCount = (moversData?.watchlist_items || moversData?.watchlist || appWatchlist || []).length;
  host.replaceChildren(...MOVERS_TABS.map(([key, label]) => {
    const text = key === "watchlist_items" && watchCount ? `${label} (${watchCount})` : label;
    const tab = button(text, () => {
      moversTab = key;
      renderMoversTabs();
      renderMovers();
    });
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-selected", String(key === moversTab));
    tab.setAttribute("aria-pressed", String(key === moversTab));
    return tab;
  }));
}

const SLEEVE_LABELS_VI = {
  long_term: "Coin Top",
  trend: "Coin Trend",
  alt_meme: "Meme",
  high_risk: "Mạo hiểm",
};

function renderRotationBar(rot) {
  const bar = $("market-rotation-bar");
  if (!bar) return;
  if (!rot || !rot.phase) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  bar.hidden = false;
  const phaseBadgeCls = {
    BTC_LEAD: "skill",
    ALT_ROTATION: "done",
    EUPHORIA: "blocked",
    RISK_OFF: "error",
    NEUTRAL: "",
  }[rot.phase] || "";

  const head = el("div", null, "rotation-head");
  const titleWrap = el("div", null, "rotation-title");
  titleWrap.append(
    el("span", "Dòng tiền luân chuyển", "rotation-kicker"),
    el("span", `${rot.phase} · ${rot.label || ""}`, `badge ${phaseBadgeCls}`),
  );
  const favored = (rot.favored_sleeves || []).map((k) => SLEEVE_LABELS_VI[k] || k).join(" · ");
  const favoredEl = el("span", favored ? `Ưu tiên: ${favored}` : "", "rotation-favored");
  head.append(titleWrap, favoredEl);

  const metrics = el("div", null, "rotation-metrics");
  const parts = [];
  if (rot.btc_change_pct != null) parts.push(`BTC 24h: ${signedDec(rot.btc_change_pct, 2, "%")}`);
  if (rot.eth_vs_btc_pct != null) parts.push(`ETH/BTC 24h: ${signedDec(rot.eth_vs_btc_pct, 2, "%")}`);
  if (rot.gainers_ratio != null) parts.push(`Độ rộng tăng: ${dec(rot.gainers_ratio * 100, 1)}%`);
  if (rot.avg_funding_rate != null) parts.push(`Funding TB: ${signedDec(rot.avg_funding_rate * 100, 4, "%")}`);
  metrics.textContent = parts.join(" · ");

  const guide = el("div", rot.guidance || "", "rotation-guidance");
  bar.replaceChildren(head, metrics, guide);
}

function renderMovers() {
  renderMoversTabs();
  const host = $("movers-table");
  const breadthEl = $("movers-breadth");
  if (!host) return;
  if (!moversData) {
    renderRotationBar(null);
    if (moversLoading) {
      host.replaceChildren(skeletonBlock(5));
    } else {
      host.replaceChildren(el("p", "Chưa có dữ liệu xếp hạng."));
    }
    return;
  }
  const b = moversData.market_breadth || {};
  if (breadthEl) {
    breadthEl.textContent = `Thị trường USDT Perp: ${num(b.total_active)} cặp · Tăng ${num(b.gainers_count)} / Giảm ${num(b.losers_count)} · TB 24h ${signedDec(b.avg_change_pct, 2, "%")} · Tổng Vol 24h ${fmtCompactUsd(b.total_quote_volume)}`;
  }
  renderRotationBar(moversData.rotation);
  const q = moversQuery.trim().toUpperCase();
  const list = (moversData[moversTab] || []).filter((item) => !q || item.symbol.includes(q));
  host.replaceChildren(table(
    [
      {label: "#", cls: "num"},
      "Token",
      {label: "Giá (USDT)", cls: "num"},
      {label: "24h %", cls: "num"},
      {label: "Biên độ 24h", cls: "num"},
      {label: "Volume 24h", cls: "num"},
      {label: "Funding", cls: "num"},
      "Thao tác",
    ],
    list.map((row, idx) => {
      const tokenCell = el("div", null, "movers-token-cell");
      const symBtn = button(row.symbol, () => selectMarketSymbol(row.symbol), "movers-sym-btn");
      tokenCell.append(symBtn);
      if (row.in_watchlist) tokenCell.append(el("span", "Watchlist", "tag-pill tag-watch"));
      if (row.trend_tag) tokenCell.append(el("span", row.trend_tag, `tag-pill tag-${row.trend_tone || "neutral"}`));

      const rangeCell = el("div", null, "movers-range-wrap");
      const bar = el("span", null, "movers-range-bar");
      const dot = el("span", null, "movers-range-dot");
      dot.style.left = `${Math.round((row.pos_in_range ?? 0.5) * 100)}%`;
      bar.title = `Low ${price(row.low_24h)} → High ${price(row.high_24h)}`;
      bar.append(dot);
      rangeCell.append(bar, el("span", `${dec(row.range_pct, 1)}%`, "movers-range-pct"));

      const actions = el("div", null, "movers-actions");
      const chartBtn = button("Biểu đồ", () => selectMarketSymbol(row.symbol), "secondary btn-xs");
      const analyzeBtn = button("Phân tích", () => {
        if ($("analysis-symbol")) $("analysis-symbol").value = row.symbol;
        const details = $("analysis-form")?.closest("details");
        if (details) details.open = true;
        location.hash = "analysis";
      }, "secondary btn-xs");
      const watchBtn = button(
        row.in_watchlist ? "✓ Watchlist" : "+ Watchlist",
        () => toggleWatchlistSymbol(row.symbol),
        row.in_watchlist ? "secondary btn-xs is-watched" : "secondary btn-xs",
      );
      actions.append(chartBtn, analyzeBtn, watchBtn);

      return [
        idx + 1,
        tokenCell,
        price(row.mark_price ?? row.last_price),
        el("span", signedDec(row.change_pct, 2, "%"), signedCls(row.change_pct)),
        rangeCell,
        fmtCompactUsd(row.quote_volume),
        row.funding_rate == null
          ? "—"
          : el("span", signedDec(row.funding_rate * 100, 4, "%", 1e-6), signedCls(row.funding_rate, 1e-6)),
        actions,
      ];
    }),
    q ? `Không có mã nào khớp "${q}".` : "Chưa có dữ liệu phù hợp.",
  ));
}

async function loadMovers() {
  if (moversLoading) return;
  moversLoading = true;
  if (!moversData) renderMovers();
  try {
    moversData = await api("market/movers?limit=15");
    status("movers-status", "");
  } catch (error) {
    status("movers-status", error.message, true, loadMovers);
  } finally {
    moversLoading = false;
    renderMovers();
  }
}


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
    const box = el("p", null, "status error");
    box.append(el("span", error.message), button("Thử lại", overview, "secondary status-retry"));
    $("quotes").replaceChildren(box);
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

async function refreshLiveQuotes({fromTimer = false} = {}) {
  if (fromTimer && document.hidden) return;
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
  liveTimer = active ? setInterval(() => refreshLiveQuotes({fromTimer: true}), 1000) : null;
  if (active) refreshLiveQuotes();
}

async function loadMarket(symbol, {refresh = false} = {}) {
  const request = ++marketRequest;
  marketLoading = true;
  if (!refresh) {
    snapshot = null;
    chartHoverIndex = -1;
    renderFrame();
    status("frame-status", `Đang tải ${symbol.toUpperCase()}…`);
  }
  try {
    const result = await api("market/" + encodeURIComponent(symbol.trim()));
    if (request !== marketRequest) return;
    snapshot = result;
    marketLoading = false;
    syncActiveQuote();
    renderFrame();
    renderLiveQuotes();
  } catch (error) {
    if (request !== marketRequest) return;
    marketLoading = false;
    renderFrame();
    status("frame-status", error.message, true, () => loadMarket(symbol));
  }
}

function computeEmaSeries(candles, period) {
  const out = new Array(candles.length).fill(null);
  if (candles.length < period) return out;
  let sum = 0;
  for (let i = 0; i < period; i++) sum += Number(candles[i].close);
  let ema = sum / period;
  out[period - 1] = ema;
  const k = 2 / (period + 1);
  for (let i = period; i < candles.length; i++) {
    ema = Number(candles[i].close) * k + ema * (1 - k);
    out[i] = ema;
  }
  return out;
}

function niceStep(range, count = 4) {
  const rough = range / count;
  if (!Number.isFinite(rough) || rough <= 0) return 1;
  const pow = Math.pow(10, Math.floor(Math.log10(rough)));
  const frac = rough / pow;
  const mult = frac <= 1.5 ? 1 : frac <= 3 ? 2 : frac <= 7 ? 5 : 10;
  return mult * pow;
}

function renderFrame() {
  $("frames").replaceChildren(...["15m", "1h", "4h", "1d"].map((tf) => {
    const tab = button(tf.toUpperCase(), () => {
      timeframe = tf;
      chartHoverIndex = -1;
      renderFrame();
      $("frames").querySelector("[aria-pressed=true]")?.focus();
    });
    tab.setAttribute("aria-pressed", String(tf === timeframe));
    tab.disabled = !snapshot;
    return tab;
  }));
  const frame = snapshot?.timeframes[timeframe];
  if (!frame) {
    if (marketLoading) {
      $("indicators").replaceChildren();
      $("structure").replaceChildren(skeletonBlock(3));
      $("futures").replaceChildren(skeletonBlock(4));
      $("chart-empty").textContent = "Đang tải biểu đồ nến & chỉ báo…";
    } else {
      $("indicators").replaceChildren();
      $("structure").replaceChildren(el("p", "Chưa có dữ liệu."));
      $("futures").replaceChildren(el("p", "Chưa có dữ liệu."));
      $("chart-empty").textContent = "Chưa có dữ liệu biểu đồ";
    }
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
  const histCls = signedCls(i.macd_histogram);
  const indicatorGroups = [
    {
      title: "Xu hướng",
      items: [
        ["Giá đóng", price(i.close), "", "Giá đóng cửa cây nến gần nhất đã khép"],
        ["Xu hướng", trend(i.trend), trendCls(i.trend), "Định hướng tổng hợp từ EMA 20/50/200"],
        ["EMA 20", price(i.ema20)],
        ["EMA 50", price(i.ema50)],
        ["EMA 200", price(i.ema200)],
      ],
    },
    {
      title: "Động lượng",
      items: [
        ["RSI 14", dec(i.rsi14, 2), rsiCls, "Relative Strength Index (14 nến): ≥70 quá mua, ≤30 quá bán"],
        ["MACD", dec(i.macd, 2)],
        ["Signal", dec(i.macd_signal, 2)],
        ["Histogram", dec(i.macd_histogram, 2), histCls],
      ],
    },
    {
      title: "Biến động & Khối lượng",
      items: [
        ["ATR 14", price(i.atr14), "", "Average True Range — biên độ biến động trung bình 14 nến"],
        ["Biến động (ATR%)", pct(atrPct, 2), "", "Tỷ lệ ATR14 trên giá đóng cửa"],
        ["Volume", dec(i.volume, 2)],
        ["Volume SMA 20", dec(i.volume_sma20, 2)],
        ["Tỷ lệ volume", `${dec(i.volume_ratio, 2)}x`],
      ],
    },
    {
      title: "Ngưỡng giá",
      items: [
        ["Hỗ trợ", price(i.support), "", "Vùng hỗ trợ kỹ thuật gần nhất trên khung đang xem"],
        ["Kháng cự", price(i.resistance), "", "Vùng kháng cự kỹ thuật gần nhất trên khung đang xem"],
      ],
    },
  ];
  $("indicators").replaceChildren(...indicatorGroups.map((group) => {
    const grpEl = el("div", null, "indicator-group");
    grpEl.append(el("div", group.title, "indicator-group-title"));
    const grid = el("div", null, "indicator-group-grid");
    for (const [name, value, cls, hint] of group.items) {
      const node = el("div", null, "metric");
      const label = el("span", name);
      if (hint) label.title = hint;
      node.append(label, el("strong", value, cls || ""));
      grid.append(node);
    }
    grpEl.append(grid);
    return grpEl;
  }));

  const s = frame.structure;
  const biasLine = el("p");
  biasLine.append(el("span", "Thiên hướng: "), el("strong", trend(s.bias), trendCls(s.bias)));
  const eventHints = {
    SWEEP: "SWEEP: Quét thanh khoản qua đỉnh/đáy cũ rồi rút chân",
    BOS: "BOS: Break of Structure — phá vỡ cấu trúc thuận xu hướng",
    CHOCH: "CHOCH: Change of Character — tín hiệu đảo chiều cấu trúc",
  };
  $("structure").replaceChildren(
    biasLine,
    table(
      ["Sự kiện", {label: "Mức giá", cls: "num"}, "Thời điểm"],
      [...s.events].reverse().map((e) => {
        const kindNode = el("span", e.sweep_number ? `SWEEP · lần ${e.sweep_number}` : e.kind);
        if (eventHints[e.kind]) kindNode.title = eventHints[e.kind];
        return [kindNode, price(e.price), time(e.time)];
      }),
      "Chưa ghi nhận sự kiện cấu trúc.",
    ),
    detail("Swing đã xác nhận và tạm thời", {highs: s.swing_highs, lows: s.swing_lows, provisional: s.provisional}),
  );

  const f = snapshot.futures;
  $("futures").replaceChildren(
    definitions([
      ["Mark price", price(f.funding?.mark_price)],
      ["Funding", pct(f.funding?.rate, 4)],
      ["Open Interest (OI)", dec(f.open_interest?.quantity, 2)],
      ["Thay đổi OI (kỳ trước)", pct(f.oi_context?.oi_change, 2)],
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

function draw(canvas, points, options = {}) {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const ratio = devicePixelRatio || 1;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  if (!points.length) {
    if (canvas.id === "chart") chartMeta = null;
    return;
  }

  const colors = themeTokens();
  const candleChart = "high" in points[0];
  const rawHigh = Math.max(...points.map((c) => candleChart ? c.high : c.equity));
  const rawLow = Math.min(...points.map((c) => candleChart ? c.low : c.equity));
  const rawSpread = rawHigh - rawLow || rawHigh * 0.01 || 1;
  const paddedLow = rawLow - rawSpread * 0.08;
  const paddedHigh = rawHigh + rawSpread * 0.08;
  const tickStep = niceStep(paddedHigh - paddedLow, 4);
  const low = Math.floor(paddedLow / tickStep) * tickStep;
  const high = Math.ceil(paddedHigh / tickStep) * tickStep;
  const spread = high - low || 1;

  const pad = 14;
  const bottom = height - 28;
  const right = Math.max(pad + 20, width - 88);
  const y = (value) => bottom - (value - low) * (bottom - pad) / spread;
  const step = (right - pad) / points.length;
  const x = (index) => pad + (index + 0.5) * step;

  ctx.font = "11px -apple-system, system-ui, sans-serif";
  const tickCount = Math.max(2, Math.min(6, Math.round((high - low) / tickStep)));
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
    ctx.fillText(candleChart ? price(level) : num(level), right + 6, cy + 4);
  }

  if (!candleChart) {
    ctx.strokeStyle = colors.accent;
    ctx.lineWidth = 1.75;
    ctx.beginPath();
    points.forEach((c, i) => i ? ctx.lineTo(x(i), y(c.equity)) : ctx.moveTo(x(i), y(c.equity)));
    ctx.stroke();
  } else {
    // Optional Support / Resistance dashed overlays
    if (options.showSR && options.indicators) {
      const drawLevel = (val, color, label) => {
        if (val == null || val < low || val > high) return;
        const ly = y(val);
        ctx.save();
        ctx.strokeStyle = color;
        ctx.globalAlpha = 0.55;
        ctx.setLineDash([4, 4]);
        ctx.beginPath();
        ctx.moveTo(pad, ly);
        ctx.lineTo(right, ly);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.globalAlpha = 1;
        const lblText = `${label} ${price(val)}`;
        const lblW = ctx.measureText(lblText).width + 10;
        const lblX = Math.max(pad + 4, right - lblW - 4);
        const lblY = Math.min(bottom - 18, Math.max(pad + 2, ly - 9));
        ctx.fillStyle = colors.surface;
        ctx.fillRect(lblX, lblY, lblW, 16);
        ctx.strokeStyle = color;
        ctx.lineWidth = 1;
        ctx.strokeRect(lblX, lblY, lblW, 16);
        ctx.fillStyle = color;
        ctx.fillText(lblText, lblX + 5, lblY + 11.5);
        ctx.restore();
      };
      drawLevel(options.indicators.support, colors.green, "HT");
      drawLevel(options.indicators.resistance, colors.red, "KC");
    }

    // Candlesticks
    points.forEach((c, i) => {
      ctx.fillStyle = ctx.strokeStyle = c.close >= c.open ? colors.green : colors.red;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x(i), y(c.high));
      ctx.lineTo(x(i), y(c.low));
      ctx.stroke();
      const body = Math.max(1.5, Math.min(8, step * 0.68));
      ctx.fillRect(x(i) - body / 2, y(Math.max(c.open, c.close)), body, Math.max(1.5, Math.abs(y(c.open) - y(c.close))));
    });

    // Optional EMA 20 & EMA 50 overlays
    if (options.showEma && options.allCandles?.length) {
      const sliceOffset = Math.max(0, options.allCandles.length - points.length);
      const drawEma = (series, color) => {
        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.3;
        ctx.beginPath();
        let started = false;
        for (let i = 0; i < points.length; i++) {
          const val = series[sliceOffset + i];
          if (val == null) continue;
          const px = x(i), py = y(val);
          if (!started) {
            ctx.moveTo(px, py);
            started = true;
          } else {
            ctx.lineTo(px, py);
          }
        }
        ctx.stroke();
        ctx.restore();
      };
      drawEma(computeEmaSeries(options.allCandles, 20), colors.accent);
      drawEma(computeEmaSeries(options.allCandles, 50), colors.blue);
    }
  }

  // Evenly distributed X-axis timestamps (3 on narrow, 5 on desktop)
  ctx.fillStyle = colors.muted;
  const xMarks = width > 560 ? 5 : 3;
  for (let m = 0; m < xMarks; m++) {
    const idx = Math.min(points.length - 1, Math.round((points.length - 1) * m / (xMarks - 1)));
    const label = shortTime(points[idx].start ?? points[idx].at);
    const labelW = ctx.measureText(label).width;
    let tx = x(idx) - labelW / 2;
    if (m === 0) tx = pad;
    if (m === xMarks - 1) tx = right - labelW;
    ctx.fillText(label, tx, height - 8);
  }

  // Hover crosshair on #chart
  if (candleChart && canvas.id === "chart") {
    chartMeta = {points, pad, right, bottom, step, x, y};
    if (chartHoverIndex >= 0 && chartHoverIndex < points.length) {
      const c = points[chartHoverIndex];
      const cx = x(chartHoverIndex);
      const cy = y(c.close);
      ctx.save();
      ctx.strokeStyle = colors.muted;
      ctx.globalAlpha = 0.45;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(cx, pad);
      ctx.lineTo(cx, bottom);
      ctx.moveTo(pad, cy);
      ctx.lineTo(right, cy);
      ctx.stroke();
      ctx.restore();
    }
  }
}

function chart() {
  const frame = snapshot?.timeframes[timeframe];
  const allCandles = frame?.candles || [];
  const visible = allCandles.slice(-90);
  draw($("chart"), visible, {
    allCandles,
    indicators: frame?.indicators,
    showEma: $("toggle-ema")?.checked ?? true,
    showSR: $("toggle-sr")?.checked ?? true,
  });
}

function updateChartHoverReadout(idx) {
  const out = $("chart-hover");
  if (!out || !chartMeta || idx < 0 || idx >= chartMeta.points.length) {
    if (out) out.textContent = "Di chuột vào biểu đồ để xem OHLCV chi tiết";
    return;
  }
  const c = chartMeta.points[idx];
  out.textContent = `${time(c.start)} · O ${price(c.open)} · H ${price(c.high)} · L ${price(c.low)} · C ${price(c.close)} · Vol ${dec(c.volume, 2)}`;
}

