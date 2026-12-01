"use strict";
// Market overview, live mark quotes, multi-timeframe view and canvas chart.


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

async function refreshLiveQuotes() {
  if (liveRequest) return;
  liveRequest = true;
  try {
    const {quotes} = await api("market/live");
    liveQuotes = new Map(quotes.map((quote) => [quote.symbol, quote]));
    renderLiveQuotes();
    const current = quotes.filter(q => q.status === "live");
    $("ops-feed").textContent = current.length ? `${current.length}/${quotes.length} mã trực tiếp · ${time(Math.max(...current.map(q => q.event_at)))}` : "Chưa có giá mới";
    const selected = liveQuotes.get(snapshot?.symbol);
    const lastClose = snapshot?.timeframes["15m"]?.last_closed_at;
    if (liveTimer && !marketLoading && selected?.status === "live" && lastClose
        && selected.event_at >= lastClose + 903_000 && Date.now() - lastAutoRefresh >= 15_000) {
      lastAutoRefresh = Date.now();
      loadMarket(snapshot.symbol, {refresh: true});
      overview();
    }
  } catch {
    $("ops-feed").textContent = "Mất kết nối";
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
  const indicators = [
    ["Giá đóng", price(i.close), "", "Giá đóng cửa cây nến gần nhất đã khép"],
    ["Xu hướng", trend(i.trend), trendCls(i.trend), "Định hướng tổng hợp từ EMA 20/50/200"],
    ["EMA 20", price(i.ema20)],
    ["EMA 50", price(i.ema50)],
    ["EMA 200", price(i.ema200)],
    ["RSI 14", dec(i.rsi14, 2), rsiCls, "Relative Strength Index (14 nến): ≥70 quá mua, ≤30 quá bán"],
    ["MACD", dec(i.macd, 2)],
    ["Signal", dec(i.macd_signal, 2)],
    ["Histogram", dec(i.macd_histogram, 2), histCls],
    ["ATR 14", price(i.atr14), "", "Average True Range — biên độ biến động trung bình 14 nến"],
    ["Biến động (ATR%)", pct(atrPct, 2), "", "Tỷ lệ ATR14 trên giá đóng cửa"],
    ["Volume", dec(i.volume, 2)],
    ["Volume SMA 20", dec(i.volume_sma20, 2)],
    ["Tỷ lệ volume", `${dec(i.volume_ratio, 2)}x`],
    ["Hỗ trợ", price(i.support), "", "Vùng hỗ trợ kỹ thuật gần nhất trên khung đang xem"],
    ["Kháng cự", price(i.resistance), "", "Vùng kháng cự kỹ thuật gần nhất trên khung đang xem"],
  ];
  $("indicators").replaceChildren(...indicators.map(([name, value, cls, hint]) => {
    const node = el("div", null, "metric");
    const label = el("span", name);
    if (hint) label.title = hint;
    node.append(label, el("strong", value, cls || ""));
    return node;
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
        ctx.globalAlpha = 0.9;
        ctx.fillStyle = color;
        ctx.fillText(`${label} ${price(val)}`, pad + 6, Math.max(pad + 10, ly - 4));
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

