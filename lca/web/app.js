"use strict";
// Background job polling, routing, event bindings and app bootstrap.

function closeMobileNav() {
  const aside = $("app-aside");
  const toggle = $("nav-toggle");
  const backdrop = $("nav-backdrop");
  if (!aside) return;
  aside.classList.remove("nav-open");
  if (toggle) {
    toggle.setAttribute("aria-expanded", "false");
    toggle.setAttribute("aria-label", "Mở menu điều hướng");
  }
  if (backdrop) backdrop.hidden = true;
}

function toggleMobileNav() {
  const aside = $("app-aside");
  const toggle = $("nav-toggle");
  const backdrop = $("nav-backdrop");
  if (!aside) return;
  const opening = !aside.classList.contains("nav-open");
  aside.classList.toggle("nav-open", opening);
  if (toggle) {
    toggle.setAttribute("aria-expanded", String(opening));
    toggle.setAttribute("aria-label", opening ? "Đóng menu điều hướng" : "Mở menu điều hướng");
  }
  if (backdrop) backdrop.hidden = !opening;
}

const JOB_STORAGE_PREFIX = "lca_active_job_";
function updateGlobalJobPill() {
  const pill = $("global-job-pill");
  if (!pill) return;
  const first = [...activeJobWatchers.values()][0];
  if (!first) {
    pill.hidden = true;
    return;
  }
  const elapsed = Math.max(1, Math.round((Date.now() - first.startedAt) / 1000));
  pill.href = "#analysis";
  pill.textContent = `Đang phân tích ${first.symbol} (${elapsed}s)`;
  pill.hidden = false;
}

async function pollExistingJob({id, path, symbol, startedAt, statusId, pending, onProgress, onComplete, cancelBtnId, submitBtn}) {
  if (activeJobWatchers.has(path)) return;
  const watcher = {id, path, symbol, startedAt: startedAt || Date.now(), cancelled: false};
  activeJobWatchers.set(path, watcher);
  const cancelBtn = $(cancelBtnId);
  if (cancelBtn) {
    cancelBtn.hidden = false;
    cancelBtn.onclick = () => {
      watcher.cancelled = true;
      sessionStorage.removeItem(JOB_STORAGE_PREFIX + path);
      activeJobWatchers.delete(path);
      cancelBtn.hidden = true;
      if (submitBtn) submitBtn.disabled = false;
      updateGlobalJobPill();
      status(statusId, "Đã ngừng theo dõi trên giao diện (tác vụ nền vẫn tự hoàn tất trong Lịch sử).");
    };
  }
  if (submitBtn) submitBtn.disabled = true;
  updateGlobalJobPill();
  try {
    while (!watcher.cancelled) {
      const elapsed = Math.max(1, Math.round((Date.now() - watcher.startedAt) / 1000));
      status(statusId, `${pending} (${elapsed}s)`);
      updateGlobalJobPill();
      const job = await api("jobs/" + encodeURIComponent(id));
      if (watcher.cancelled) return;
      if (onProgress && job.steps?.length) onProgress(job.steps);
      if (job.status === "completed") {
        sessionStorage.removeItem(JOB_STORAGE_PREFIX + path);
        activeJobWatchers.delete(path);
        if (cancelBtn) cancelBtn.hidden = true;
        if (submitBtn) submitBtn.disabled = false;
        updateGlobalJobPill();
        onComplete(job.result);
        return;
      }
      if (job.status === "failed") {
        throw new Error(job.error || "Tác vụ thất bại");
      }
      await new Promise((resolve) => setTimeout(resolve, 1500));
    }
  } catch (err) {
    sessionStorage.removeItem(JOB_STORAGE_PREFIX + path);
    activeJobWatchers.delete(path);
    if (cancelBtn) cancelBtn.hidden = true;
    if (submitBtn) submitBtn.disabled = false;
    updateGlobalJobPill();
    if (!watcher.cancelled) status(statusId, err.message, true);
  }
}

function resumeStoredJob(path) {
  if (activeJobWatchers.has(path)) return true;
  const raw = sessionStorage.getItem(JOB_STORAGE_PREFIX + path);
  if (!raw) return false;
  let stored;
  try {
    stored = JSON.parse(raw);
  } catch {
    sessionStorage.removeItem(JOB_STORAGE_PREFIX + path);
    return false;
  }
  if (!stored?.id) return false;
  if (path === "analysis") {
    if (stored.symbol && $("analysis-symbol")) $("analysis-symbol").value = stored.symbol;
    pollExistingJob({
      ...stored,
      statusId: "analysis-status",
      pending: `Đang lấy dữ liệu & tính tín hiệu (${stored.symbol || ""})…`,
      cancelBtnId: "analysis-cancel",
      submitBtn: $("analysis-form").querySelector("button[type=submit]"),
      onProgress: manualMethodProgress,
      onComplete: (result) => {
        $("analysis-out").replaceChildren(...analysisResult(result));
        status("analysis-status", notification(result.notification) || "Đã lưu kết quả.");
      },
    });
    return true;
  }
  return false;
}

const sections = {
  trader: [["trader", "Bot Trader"]],
  market: [["market", "Thị trường"]],
  analysis: [["analysis", "Tín hiệu"], ["history", "Lịch sử tín hiệu"]],
  agent: [["agent", "AI Agent (ChatGPT Ẩn danh)"]],
  backtest: [["backtest", "Strategy Replay"], ["backtest-history", "Lịch sử replay"]],
  settings: [["settings", "Cấu hình Bot"], ["users", "Telegram"], ["logs", "Nhật ký Bot"], ["alert-history", "Lịch sử thông báo"]],
};

function updateSymbolProgress(data, scanning) {
  const host = $("cycle-symbols");
  const labels = {running: "Đang xử lý", done: "Hoàn tất", error: "Lỗi", waiting: "Chờ quét", idle: "Đang nghỉ"};
  const symbols = data.symbols || [];
  if (host.dataset.symbols !== symbols.join(",")) {
    host.replaceChildren(...symbols.map(symbol => {
      const item = el("li");
      item.append(el("strong", symbol), el("span"));
      return item;
    }));
    host.dataset.symbols = symbols.join(",");
  }
  for (const [index, symbol] of symbols.entries()) {
    const item = host.children[index];
    const row = data.results?.find(result => result.symbol === symbol);
    const state = row?.error ? "error" : row?.id ? "done" : scanning && data.current?.symbol === symbol
      ? "running" : scanning ? "waiting" : "idle";
    if (item.dataset.state !== state) {
      item.dataset.state = state;
      item.lastChild.textContent = labels[state];
    }
  }
}

let latestMethodCycle;
function syncSelectedMethods() {
  const symbol = $("method-symbol").value;
  const data = latestMethodCycle;
  const row = data?.results?.find(item => item.symbol === symbol);
  const scanning = data?.state === "running" && !data.cycle_error && data.last_cycle_started > (data.last_cycle_finished || 0);
  if (!row?.id && (scanning || row?.error)) {
    ++methodRequest;
    pendingMethodKey = "";
    displayedMethodId = "";
    const current = data.current?.symbol === symbol ? data.current : null;
    liveMethods($("method-results"), current?.methods || {}, row?.error ? "error" : "waiting");
    $("method-record").textContent = symbol + " · " + (row?.error || (current ? "Đang phân tích" : "Chờ đến lượt quét"));
    return;
  }
  showMethods(symbol, row?.id || methodRecords.get(symbol));
}

function renderCycle(data, scanning) {
  for (const row of data.results || []) {
    if (row.id) methodRecords.set(row.symbol, row.id);
  }
  latestMethodCycle = data;
  if (location.hash === "#analysis") syncSelectedMethods();
  const active = data.current;
  const state = data.state === "standby" ? "Tiến trình khác quản lý" : data.state !== "running" ? "Chưa chạy"
    : data.cycle_error ? "Lỗi vòng quét" : scanning ? "Đang quét" : "Chờ vòng kế tiếp";
  const running = data.state === "running" && !data.cycle_error && scanning;
  $("cycle-state").dataset.state = running ? "running" : data.cycle_error ? "error" : "idle";
  updateSymbolProgress(data, running);
  const stepKey = running && active ? [data.last_cycle_started, active.symbol, active.step].join("/") : "";
  if ($("cycle-step").dataset.step !== stepKey) {
    $("cycle-step").dataset.step = stepKey;
    if (stepKey && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      $("cycle-step").animate([{opacity: .55, transform: "translateY(3px)"}, {opacity: 1, transform: "none"}], 240);
    }
  }
  $("cycle-state").textContent = state;
  if ($("cycle-ai-badge")) {
    const scopeMap = {eligible: "đạt lọc", candidates: "đạt R/R", all: "toàn bộ"};
    const aiText = data.ai_provider && data.ai_provider !== "off"
      ? `AI: ${data.active_ai_model || data.ai_provider} (${scopeMap[data.ai_periodic_scope] || "đạt lọc"})`
      : "Deterministic Core";
    $("cycle-ai-badge").textContent = aiText;
    $("cycle-ai-badge").className = `badge ${data.ai_provider && data.ai_provider !== "off" ? "done" : ""}`;
  }
  $("cycle-step").textContent = active ? [active.symbol, active.step, active.output].filter(Boolean).join(" · ")
    : data.cycle_error || (data.next_cycle_at ? "Lần quét kế tiếp " + time(data.next_cycle_at) : state);
  const cycle = data.last_cycle;
  $("cycle-summary").textContent = cycle ? `Vòng hoàn tất gần nhất · ${cycle.scanned} mã có dữ liệu · ${cycle.pending} tín hiệu LONG/SHORT · ${cycle.signals} kết quả đã gửi Telegram` : "";
  const rows = (data.results || []).map(row => {
    const paper = executionLabel(row.execution) || (row.error || row.direction === "NO TRADE" ? "Đứng ngoài"
      : !data.auto_trade ? "Tự mở lệnh đang tắt" : Date.now() >= row.expires_at ? "Hết hạn" : "Chờ xác nhận");
    const delivery = {pending: "Chờ gửi", sent: "Đã gửi", failed: "Gửi lỗi", filtered: "Đã lọc", disabled: "Chưa cấu hình"};
    const link = el("a", row.symbol);
    if (row.id) link.href = "#record/" + encodeURIComponent(row.id);
    const conclusion = el("div");
    const headRow = el("div", null, "decision-title");
    headRow.append(el("strong", row.direction || "Lỗi", "badge " + dirBadgeCls(row.direction)));
    if (row.decision_mode === "ai_agent") headRow.append(el("span", row.model || "AI Agent", "badge done"));
    else if (row.decision_mode === "deterministic_fallback") headRow.append(el("span", "Fallback", "badge blocked"));
    conclusion.append(headRow, el("div", row.summary || row.error || ""));
    return [link, conclusion, paper, delivery[row.telegram] || "—"];
  });
  $("cycle-results").replaceChildren(rows.length ? table(["Mã", "Kết luận", "Trader", "Telegram"], rows)
    : el("p", "Chưa có kết quả trong vòng quét này.", "panel-note"));
}

let operationsTimer;
let operationsPending = false;
async function refreshOperations() {
  if (operationsPending) return;
  operationsPending = true;
  try {
    const data = await api("automation");
    const scanning = data.last_cycle_started && (!data.last_cycle_finished || data.last_cycle_started > data.last_cycle_finished);
    renderCycle(data, scanning);
    $("ops-scan").textContent = data.cycle_error ? "Lỗi vòng quét" : data.state === "running"
      ? (scanning ? `Đang quét từ ${time(data.last_cycle_started)}` : `Vòng gần nhất xong lúc ${time(data.last_cycle_finished)}`) : data.state === "standby" ? "Chờ tiến trình quản lý ví" : "Chưa chạy";
    const checked = data.last_wallet_check;
    $("ops-watch").textContent = checked ? `${time(checked)}${Date.now() - checked > 15000 ? " · Chậm cập nhật" : ""}` : "Chưa ghi nhận";
    $("ops-open").textContent = data.open_symbols?.join(", ") || (data.open_symbols ? "Không có vị thế mở" : "Chưa có dữ liệu");
  } catch {
    $("cycle-state").dataset.state = "error";
    updateSymbolProgress({}, false);
    if ($("method-results").querySelector(".live-methods")) {
      liveMethods($("method-results"), {}, "offline");
      $("method-record").textContent = "Chưa cập nhật được tiến độ.";
    }
    $("cycle-state").textContent = "Mất kết nối";
    $("cycle-step").textContent = "Chưa lấy được trạng thái bộ quét.";
    for (const key of ["scan", "watch", "open"]) $("ops-" + key).textContent = "Không lấy được trạng thái";
  } finally {
    operationsPending = false;
  }
}

const routes = [...document.querySelectorAll("main > section")];
function route() {
  const requested = location.hash.slice(1) || "trader";
  const recordMatch = /^(record|backtest-record|alert-record)\/([a-zA-Z0-9_-]+)$/.exec(requested);
  const recordId = recordMatch?.[2];
  const page = recordId ? ({"backtest-record": "backtest-history", "alert-record": "alert-history"}[recordMatch[1]] || "history") : requested;
  const group = Object.keys(sections).find(key => sections[key].some(([hash]) => hash === page)) || "trader";
  const active = sections[group].some(([hash]) => hash === page) ? page : "trader";
  const historyKind = {"backtest-history": "backtest", "alert-history": "alert"}[active];
  const id = historyKind ? "history" : active;
  const subnav = $("section-links");
  const visible = sections[group];
  subnav.hidden = visible.length < 2;
  subnav.replaceChildren(...visible.map(([hash, title]) => {
    const link = el("a", title);
    link.href = "#" + hash;
    if (hash === active) link.setAttribute("aria-current", "page");
    return link;
  }));
  clearInterval(operationsTimer);
  if (id === "market" || id === "analysis") {
    refreshOperations();
    operationsTimer = setInterval(refreshOperations, id === "analysis" ? 1500 : 5000);
  }
  for (const section of routes) section.hidden = section.id !== id;
  let activeLabel = "Bot Trader";
  for (const link of document.querySelectorAll("#primary-nav a")) {
    if (link.hash === "#" + group) {
      link.setAttribute("aria-current", "page");
      activeLabel = link.textContent.trim();
    } else {
      link.removeAttribute("aria-current");
    }
  }
  if ($("mobile-route-label")) $("mobile-route-label").textContent = activeLabel;
  closeMobileNav();
  window.scrollTo(0, 0);

  if (id === "analysis") {
    syncSelectedMethods();
    if (!resumeStoredJob("analysis") && !activeJobWatchers.has("analysis")) {
      loadLatestAnalysis($("analysis-symbol").value);
    }
  }
  if (id === "agent") loadAgentBridge();
  if (id === "history") {
    const picker = $("history-kind");
    picker.closest("label").hidden = Boolean(historyKind);
    for (const option of picker.options) option.hidden = historyKind ? option.value !== historyKind : option.value !== "analysis";
    picker.value = historyKind || "analysis";
    historyPage = 0;
    $("compare-actions").hidden = true;
    $("compare").replaceChildren();
    comparison = [];
    history();
    if (recordId) showRecord(recordId);
  }
  if (id === "logs") { loadLogs(); syncLogTimer(true); } else syncLogTimer(false);
  syncTraderTimer(id === "trader");
  if (id === "users") telegramUsers(false);
  if (id === "settings") settings();
  syncLiveTimer(id === "market");
  if (id === "market") {
    overview();
    loadMovers();
    if (!snapshot && !marketLoading) loadMarket($("market-symbol").value);
    chart();
  }
}

/* Event Bindings */
$("method-symbol").addEventListener("change", event => {
  displayedMethodId = "";
  $("method-results").replaceChildren();
  const symbol = event.target.value;
  $("method-record").textContent = symbol + " · Đang tải kết quả…";
  syncSelectedMethods();
});
$("cycle-run-now")?.addEventListener("click", async () => {
  const btn = $("cycle-run-now");
  if (btn) btn.disabled = true;
  try {
    const res = await api("automation/run-now", "POST");
    $("cycle-step").textContent = res.detail || "Đã kích hoạt vòng quét tự động.";
    await refreshOperations();
  } catch (err) {
    $("cycle-step").textContent = err.message;
  } finally {
    if (btn) btn.disabled = false;
  }
});
$("nav-toggle")?.addEventListener("click", toggleMobileNav);
$("nav-backdrop")?.addEventListener("click", closeMobileNav);
$("primary-nav").addEventListener("click", event => {
  if (event.target.closest("a") && $("app-aside").classList.contains("nav-open")) {
    closeMobileNav();
    $("nav-toggle").focus();
  }
});
window.matchMedia("(max-width: 1024px)").addEventListener("change", closeMobileNav);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && $("app-aside").classList.contains("nav-open")) {
    closeMobileNav();
    $("nav-toggle").focus();
  }
});

$("market-analyze-btn")?.addEventListener("click", () => {
  const sym = $("market-symbol").value;
  if ($("analysis-symbol")) $("analysis-symbol").value = sym;
  $("analysis-form").closest("details").open = true;
  location.hash = "analysis";
});

$("chart")?.addEventListener("pointermove", (event) => {
  if (!chartMeta) return;
  const rect = event.currentTarget.getBoundingClientRect();
  const px = event.clientX - rect.left;
  if (px < chartMeta.pad || px > chartMeta.right) {
    if (chartHoverIndex !== -1) {
      chartHoverIndex = -1;
      chart();
      updateChartHoverReadout(-1);
    }
    return;
  }
  const idx = Math.max(0, Math.min(chartMeta.points.length - 1, Math.floor((px - chartMeta.pad) / chartMeta.step)));
  if (idx !== chartHoverIndex) {
    chartHoverIndex = idx;
    chart();
    updateChartHoverReadout(idx);
  }
});
$("chart")?.addEventListener("pointerleave", () => {
  if (chartHoverIndex !== -1) {
    chartHoverIndex = -1;
    chart();
    updateChartHoverReadout(-1);
  }
});
$("toggle-ema")?.addEventListener("change", chart);
$("toggle-sr")?.addEventListener("change", chart);

$("refresh").addEventListener("click", () => { overview(); loadMovers(); refreshLiveQuotes(); });
$("movers-refresh")?.addEventListener("click", loadMovers);
$("movers-search")?.addEventListener("input", (event) => {
  moversQuery = event.target.value || "";
  renderMovers();
});
$("market-form").addEventListener("submit", (event) => { event.preventDefault(); loadMarket($("market-symbol").value); });
$("market-symbol").addEventListener("change", () => { syncActiveQuote(); renderLiveQuotes(); loadMarket($("market-symbol").value); });
$("connection-check").addEventListener("click", connection);
$("log-symbol").addEventListener("change", () => { logLimit = 50; loadLogs(); });
$("log-refresh").addEventListener("click", loadLogs);
$("log-more")?.addEventListener("click", () => { logLimit = Math.min(200, logLimit + 50); loadLogs(); });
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
bindBulkUserToggle("users-toggle-analysis", "Noti Tín hiệu", (val) => ({notify_analysis: val}));
bindBulkUserToggle("users-toggle-trader", "Noti Giao dịch Bot", (val) => ({notify_trader: val}));

$("trader-kill-switch")?.addEventListener("click", async () => {
  const activating = !currentKillSwitch;
  const msg = activating
    ? "KÍCH HOẠT KILL SWITCH?\n\nBot sẽ tắt tự động mở lệnh và đóng khẩn cấp toàn bộ vị thế đang mở."
    : "Tắt Kill Switch để cho phép cấu hình mở lệnh trở lại?";
  if (!confirm(msg)) return;
  status("trader-status", activating ? "Đang kích hoạt Kill Switch…" : "Đang tắt Kill Switch…");
  try {
    renderTrader(await api("trader/kill-switch", "POST", {
      active: activating,
      close_positions: activating,
      reason: activating ? "Kích hoạt thủ công trên Dashboard" : "Tắt thủ công trên Dashboard",
    }));
    status("trader-status", activating ? "Kill Switch đã kích hoạt." : "Đã tắt Kill Switch.");
  } catch (err) {
    status("trader-status", err.message, true);
  }
});

$("trader-reconcile")?.addEventListener("click", async () => {
  status("trader-status", "Đang đồng bộ vị thế với Binance…");
  try {
    const res = await api("trader/reconcile", "POST");
    await loadTrader();
    status("trader-status", `Đồng bộ sàn xong · Đóng đồng bộ: ${res.synced_closed || 0} lệnh.`);
  } catch (err) {
    status("trader-status", err.message, true);
  }
});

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
      auto_trade: f.auto_trade.checked,
      reset_wallet: true,
      risk_profile: f.risk_profile.value,
      max_risk_pct: f.max_risk_pct.valueAsNumber,
      max_leverage: f.max_leverage.valueAsNumber,
      slippage_bps: f.slippage_bps?.valueAsNumber,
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
    auto_trade: f.auto_trade.checked,
    reset_wallet: false,
    risk_profile: f.risk_profile.value,
    max_risk_pct: f.max_risk_pct.valueAsNumber,
    max_leverage: f.max_leverage.valueAsNumber,
    slippage_bps: f.slippage_bps?.valueAsNumber,
  }));
  $("trader-capital-details").open = false;
  return "Đã lưu vốn và cấu hình độ rủi ro.";
});
$("history-kind").addEventListener("change", () => { historyPage = 0; history(); });
$("history-prev").addEventListener("click", () => { historyPage = Math.max(0, historyPage - 1); history(); });
$("history-next").addEventListener("click", () => { historyPage++; history(); });
$("compare-close")?.addEventListener("click", closeCompare);

async function runJob(path, data, statusId, pending, onProgress, cancelBtnId, submitBtn) {
  const started = await api("jobs/" + path, "POST", data);
  const begun = Date.now();
  const stored = {id: started.id, path, symbol: data.symbol || "", startedAt: begun};
  sessionStorage.setItem(JOB_STORAGE_PREFIX + path, JSON.stringify(stored));
  return new Promise((resolve, reject) => {
    pollExistingJob({
      ...stored,
      statusId,
      pending,
      cancelBtnId,
      submitBtn,
      onProgress,
      onComplete: resolve,
    }).catch(reject);
  });
}

$("analysis-symbol").addEventListener("change", () => {
  if (!activeJobWatchers.has("analysis")) loadLatestAnalysis($("analysis-symbol").value);
});
$("analysis-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = $("analysis-form").querySelector("button[type=submit]");
  const sym = $("analysis-symbol").value;
  $("analysis-out").replaceChildren();
  await runJob(
    "analysis",
    {symbol: sym, notify: $("analysis-notify").checked},
    "analysis-status",
    `Đang thu thập dữ liệu & phân tích (${sym})…`,
    manualMethodProgress,
    "analysis-cancel",
    submit,
  ).then((result) => {
    if (!result) return;
    $("analysis-out").replaceChildren(...analysisResult(result));
    status("analysis-status", notification(result.notification) || "Đã lưu kết quả.");
  }).catch((err) => status("analysis-status", err.message, true));
});

task("backtest-form", "backtest-status", "Đang tải nến 4 khung và chạy Strategy Replay…", async (form) => {
  const data = Object.fromEntries(new FormData(form));
  if (data.start >= data.end) {
    throw new Error("Ngày bắt đầu phải nhỏ hơn ngày kết thúc.");
  }
  data.start += "T00:00:00Z";
  data.end += "T00:00:00Z";
  data.risk_fraction = Number(data.risk_fraction) / 100;
  data.strict_mode = form.elements.strict_mode.checked;
  data.enable_tp1_be = form.elements.enable_tp1_be.checked;
  data.funding = form.elements.funding.checked;
  $("backtest-out").replaceChildren(...backtestResult(await api("backtest", "POST", data)));
  return "Đã lưu kết quả Strategy Replay.";
});

task("settings-form", "settings-status", "Đang lưu…", async (form) => {
  const entries = [...form.elements].filter((field) => field.name && !field.disabled).map((field) => [
    field.name,
    field.type === "checkbox" ? field.checked : field.type === "number" ? field.valueAsNumber : field.value,
  ]);
  fillSettings(await api("settings", "PUT", Object.fromEntries(entries)));
  connection();
  return "Đã lưu cài đặt.";
});

async function bootstrap() {
  const dateInput = $("backtest-form").elements;
  dateInput.end.value = new Date().toISOString().slice(0, 10);
  dateInput.start.value = new Date(Date.now() - 45 * 86400000).toISOString().slice(0, 10);
  try {
    const sys = await api("system");
    if (Array.isArray(sys?.watchlist)) syncWatchlistSelectors(sys.watchlist);
  } catch {}
  renderFrame();
  route();
  connection();
  resumeStoredJob("analysis");
  window.addEventListener("hashchange", route);
  new ResizeObserver(chart).observe($("chart"));
}
bootstrap();
