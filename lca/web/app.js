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
  if (opening) {
    const firstLink = aside.querySelector("#primary-nav a[aria-current='page'], #primary-nav a");
    firstLink?.focus();
  }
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
      onComplete: handleManualAnalysisComplete,
    });
    return true;
  }
  return false;
}

function handleManualAnalysisComplete(result) {
  if (!result) return;
  if (typeof siState !== "undefined") {
    siState.manualJob = null;
    if (result.id) {
      siState.recordCache.set(result.id, {id: result.id, symbol: result.symbol, payload: result, execution: result.execution});
      siState.symbolLatestId.set(result.symbol, result.id);
    }
    siState.renderedDetailKey = "";
    if (typeof selectSignalSymbol === "function") selectSignalSymbol(result.symbol, result.id);
  }
  $("analysis-out")?.replaceChildren();
  status("analysis-status", notification(result.notification) || `Đã phân tích xong ${result.symbol}: ${result.decision?.direction || "NO TRADE"}.`);
}

const sections = {
  trader: [["trader", "Bot Trader"]],
  market: [["market", "Thị trường"]],
  analysis: [["analysis", "Tín hiệu"], ["history", "Lịch sử tín hiệu"]],
  agent: [["agent", "Trợ lý AI"]],
  backtest: [["backtest", "Strategy Replay"], ["backtest-history", "Lịch sử Replay"]],
  settings: [["settings", "Cấu hình Bot"], ["users", "Telegram"], ["logs", "Nhật ký Bot"]],
};

let latestMethodCycle;
function renderCycle(data, scanning) {
  latestMethodCycle = data;
  const active = data.current;
  const state = data.state === "standby" ? "Tiến trình khác quản lý" : data.state !== "running" ? "Chưa chạy"
    : data.cycle_error ? "Lỗi vòng quét" : scanning ? "Đang quét" : "Chờ vòng kế tiếp";
  const running = data.state === "running" && !data.cycle_error && scanning;
  const botDot = $("aside-bot-dot");
  const botLbl = $("aside-bot-label");
  if (botDot && botLbl) {
    botDot.className = `dot ${data.cycle_error ? "err" : data.state === "running" ? "ok" : "warn"}`;
    botLbl.textContent = data.cycle_error
      ? "Bot: Error"
      : data.state === "running"
        ? "Bot: Running"
        : data.state === "standby"
          ? "Bot: Standby"
          : "Bot: Stopped";
  }
  if ($("cycle-state")) {
    $("cycle-state").dataset.state = running ? "running" : data.cycle_error ? "error" : "idle";
    $("cycle-state").textContent = state;
  }
  const runNowBtn = $("cycle-run-now");
  if (runNowBtn) {
    runNowBtn.disabled = running;
    runNowBtn.textContent = running ? "Đang quét…" : "Quét ngay";
  }
  if ($("cycle-ai-badge")) {
    const scopeMap = {eligible: "đạt lọc", candidates: "đạt R/R", all: "toàn bộ"};
    const aiText = data.ai_provider && data.ai_provider !== "off"
      ? `AI: ${data.active_ai_model || data.ai_provider} (${scopeMap[data.ai_periodic_scope] || "đạt lọc"})`
      : "Deterministic Core";
    $("cycle-ai-badge").textContent = aiText;
    $("cycle-ai-badge").className = `badge ${data.ai_provider && data.ai_provider !== "off" ? "done" : ""}`;
  }
  if ($("cycle-step")) {
    const stepKey = running && active ? [data.last_cycle_started, active.symbol, active.step].join("/") : "";
    if ($("cycle-step").dataset.step !== stepKey) {
      $("cycle-step").dataset.step = stepKey;
      if (stepKey && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
        $("cycle-step").animate([{opacity: .55, transform: "translateY(3px)"}, {opacity: 1, transform: "none"}], 240);
      }
    }
    $("cycle-step").textContent = active ? [active.symbol, active.step, active.output].filter(Boolean).join(" · ")
      : data.cycle_error || (data.next_cycle_at ? "Lần quét kế tiếp " + time(data.next_cycle_at) : state);
  }
  if (typeof renderSignalIntelligence === "function") {
    renderSignalIntelligence(data, running);
  }
}

let operationsTimer;
let operationsPending = false;
async function refreshOperations({fromTimer = false} = {}) {
  if (fromTimer && document.hidden) return;
  if (operationsPending) return;
  operationsPending = true;
  try {
    const data = await api("automation");
    const scanning = data.last_cycle_started && (!data.last_cycle_finished || data.last_cycle_started > data.last_cycle_finished);
    renderCycle(data, scanning);
  } catch {
    const botDot = $("aside-bot-dot");
    const botLbl = $("aside-bot-label");
    if (botDot && botLbl) {
      botDot.className = "dot err";
      botLbl.textContent = "Bot: Disconnected";
    }
    if ($("cycle-state")) {
      $("cycle-state").dataset.state = "error";
      $("cycle-state").textContent = "Mất kết nối";
    }
    if ($("cycle-step")) $("cycle-step").textContent = "Chưa lấy được trạng thái bộ quét.";
  } finally {
    operationsPending = false;
  }
}

const routes = [...document.querySelectorAll("main > section")];
function route() {
  const requested = location.hash.slice(1) || "trader";
  const recordMatch = /^(record|backtest-record)\/([a-zA-Z0-9_-]+)$/.exec(requested);
  const recordId = recordMatch?.[2];
  const page = recordId ? (recordMatch[1] === "backtest-record" ? "backtest-history" : "history") : requested;
  const group = Object.keys(sections).find(key => sections[key].some(([hash]) => hash === page)) || "trader";
  const active = sections[group].some(([hash]) => hash === page) ? page : "trader";
  const historyKind = active === "backtest-history" ? "backtest" : null;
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
  if (id === "analysis") {
    refreshOperations();
    operationsTimer = setInterval(() => refreshOperations({fromTimer: true}), 1500);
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

  if (typeof syncSiExpiryTimer === "function") syncSiExpiryTimer(id === "analysis");
  if (id === "analysis") {
    resumeStoredJob("analysis");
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
$("si-filter-dir")?.addEventListener("change", (event) => {
  if (typeof siState === "undefined") return;
  siState.filterDir = event.target.value;
  siState.page = 0;
  if (siState.latestCycle) renderSiSignalTable(siState.latestCycle);
});
$("si-sort-by")?.addEventListener("change", (event) => {
  if (typeof siState === "undefined") return;
  siState.sortBy = event.target.value;
  siState.page = 0;
  if (siState.latestCycle) renderSiSignalTable(siState.latestCycle);
});
$("si-page-prev")?.addEventListener("click", () => {
  if (typeof siState === "undefined") return;
  siState.page = Math.max(0, siState.page - 1);
  if (siState.latestCycle) renderSiSignalTable(siState.latestCycle);
});
$("si-page-next")?.addEventListener("click", () => {
  if (typeof siState === "undefined") return;
  siState.page += 1;
  if (siState.latestCycle) renderSiSignalTable(siState.latestCycle);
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
    const runningNow = Boolean(
      latestMethodCycle?.state === "running"
      && !latestMethodCycle?.cycle_error
      && latestMethodCycle?.last_cycle_started > (latestMethodCycle?.last_cycle_finished || 0),
    );
    if (btn && !runningNow) {
      btn.disabled = false;
      btn.textContent = "Quét ngay";
    }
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
  const aside = $("app-aside");
  if (!aside || !aside.classList.contains("nav-open")) return;
  if (event.key === "Escape") {
    closeMobileNav();
    $("nav-toggle")?.focus();
    return;
  }
  if (event.key === "Tab") {
    const focusables = [...aside.querySelectorAll("a[href], button:not([disabled])")]
      .filter((node) => node.offsetParent !== null);
    if (!focusables.length) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }
});

$("market-analyze-btn")?.addEventListener("click", () => {
  const sym = $("market-symbol").value;
  if ($("analysis-symbol")) $("analysis-symbol").value = sym;
  const det = $("analysis-form")?.closest("details");
  if (det) det.open = true;
  if (typeof selectSignalSymbol === "function") selectSignalSymbol(sym);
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
const clearChartHover = () => {
  if (chartHoverIndex !== -1) {
    chartHoverIndex = -1;
    chart();
    updateChartHoverReadout(-1);
  }
};
$("chart")?.addEventListener("pointerleave", clearChartHover);
$("chart")?.addEventListener("pointercancel", clearChartHover);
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
  const ok = await showTraderConfirmDialog({
    title: "Xóa toàn bộ nhật ký Bot?",
    lines: ["Thao tác này sẽ xóa toàn bộ log lịch sử trong hệ thống và không thể hoàn tác."],
    confirmLabel: "Xóa toàn bộ log",
    confirmCls: "danger",
  });
  if (!ok) return;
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

let killSwitchBusy = false;
$("trader-kill-switch")?.addEventListener("click", async () => {
  if (killSwitchBusy) return;
  const activating = !currentKillSwitch;
  const confirmed = await showTraderConfirmDialog(activating ? {
    title: "Xác nhận kích hoạt Kill Switch",
    lines: [
      "Bạn đang yêu cầu kích hoạt Kill Switch.",
      "Hệ thống sẽ:",
    ],
    bullets: [
      "Tắt tự động mở lệnh mới.",
      "Yêu cầu đóng khẩn cấp các vị thế đang mở.",
      "Thực hiện xử lý các lệnh đang chờ đối soát theo cơ chế hiện tại.",
    ],
    note: "Đây là hành động có thể ảnh hưởng trực tiếp đến tài khoản giao dịch. Bạn có chắc chắn muốn tiếp tục?",
    confirmLabel: "Xác nhận kích hoạt",
    confirmCls: "danger",
  } : {
    title: "Xác nhận tắt Kill Switch",
    lines: [
      "Bạn đang yêu cầu tắt Kill Switch.",
      "Lưu ý: Sau khi tắt, hệ thống vẫn kiểm tra đầy đủ các điều kiện của Risk Engine và trạng thái Auto Trade thực tế trước khi cho phép mở lệnh mới.",
    ],
    confirmLabel: "Xác nhận tắt Kill Switch",
    confirmCls: "primary",
  });
  if (!confirmed) return;

  const btn = $("trader-kill-switch");
  killSwitchBusy = true;
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Đang xử lý…";
  }
  status("trader-status", activating ? "Đang kích hoạt Kill Switch…" : "Đang tắt Kill Switch…");
  try {
    const res = await api("trader/kill-switch", "POST", {
      active: activating,
      close_positions: activating,
      reason: activating ? "Kích hoạt thủ công trên Dashboard" : "Tắt thủ công trên Dashboard",
    });
    renderTrader(res);
    const failures = res?.kill_switch_failures && typeof res.kill_switch_failures === "object"
      ? Object.entries(res.kill_switch_failures)
      : [];
    const remainingOpen = Array.isArray(res?.open_positions) ? res.open_positions : [];
    if (activating && (failures.length || remainingOpen.length)) {
      const failText = failures.map(([sym, err]) => `${sym}: ${err}`).join("; ");
      const openText = remainingOpen.length ? `Còn ${remainingOpen.length} vị thế chưa đóng (${remainingOpen.map((p) => p.symbol).join(", ")}).` : "";
      status("trader-status", `Kill Switch đã kích hoạt nhưng chưa đóng hết vị thế. ${[openText, failText].filter(Boolean).join(" ")}`, true);
    } else if (activating) {
      status("trader-status", "Kill Switch đã kích hoạt thành công.");
    } else {
      const autoOn = Boolean(res?.account?.auto_trade);
      status("trader-status", `Đã tắt Kill Switch. Trạng thái hiện tại: ${autoOn ? "AUTO TRADE ON" : "AUTO TRADE OFF"}.`);
    }
  } catch (err) {
    status("trader-status", err.message, true);
  } finally {
    killSwitchBusy = false;
    if (btn) {
      btn.disabled = false;
      btn.textContent = currentKillSwitch ? "Tắt Kill Switch" : "Kill Switch";
    }
  }
});

let autoToggleBusy = false;
async function toggleAutoTrade(nextEnabled) {
  if (autoToggleBusy) return;
  if (currentKillSwitch) {
    if ($("trader-auto-toggle")) $("trader-auto-toggle").checked = false;
    status("trader-status", "Kill Switch đang bật — hãy tắt Kill Switch trước khi bật Auto Trade.", true);
    return;
  }
  const acc = lastRenderedTraderData?.account;
  if (!acc) return;
  if (nextEnabled && currentTraderMode !== "PAPER") {
    const ok = await showTraderConfirmDialog({
      title: `Xác nhận bật Auto Trade (${currentTraderMode})`,
      lines: [
        `Bot đang chạy ở môi trường ${currentTraderMode}. Khi bật Auto Trade, hệ thống sẽ tự động đặt lệnh lên sàn Binance khi đạt đủ điều kiện.`,
      ],
      bullets: [
        `Mức rủi ro tối đa / lệnh: ${dec(acc.max_risk_pct ?? 1.5, 2)}% · Đòn bẩy tối đa: ${dec(acc.max_leverage ?? 3, 1)}x`,
        "Các lệnh mở mới chịu kiểm soát của Circuit Breaker và Kill Switch.",
      ],
      confirmLabel: `Bật Auto Trade (${currentTraderMode})`,
      confirmCls: currentTraderMode === "LIVE" ? "danger" : "primary",
    });
    if (!ok) {
      if ($("trader-auto-toggle")) $("trader-auto-toggle").checked = false;
      return;
    }
  }
  autoToggleBusy = true;
  const toggleChk = $("trader-auto-toggle");
  const toggleBtn = $("trader-toggle-btn");
  if (toggleChk) toggleChk.disabled = true;
  if (toggleBtn) toggleBtn.disabled = true;
  status("trader-status", nextEnabled ? "Đang bật Auto Trade…" : "Đang tạm dừng mở lệnh mới…");
  try {
    const res = await api("trader/config", "PUT", {
      initial_capital: Number(acc.initial_capital),
      auto_trade: Boolean(nextEnabled),
      reset_wallet: false,
      risk_profile: acc.risk_profile || "balanced",
      max_risk_pct: Number(acc.max_risk_pct ?? 1.5),
      max_leverage: Number(acc.max_leverage ?? 3),
      slippage_bps: Number(acc.slippage_bps ?? 2),
    });
    renderTrader(res);
    status("trader-status", nextEnabled
      ? "Đã bật Auto Trade (tự động mở lệnh mới khi đạt đủ điều kiện)."
      : "Đã tắt Auto Trade (ngừng tự động mở lệnh mới; các vị thế đang mở vẫn được giữ và bảo vệ).");
  } catch (err) {
    if (toggleChk) toggleChk.checked = Boolean(acc.auto_trade);
    status("trader-status", err.message, true);
  } finally {
    autoToggleBusy = false;
    if (toggleChk) toggleChk.disabled = currentKillSwitch;
    if (toggleBtn) toggleBtn.disabled = currentKillSwitch;
  }
}

$("trader-auto-toggle")?.addEventListener("change", (event) => {
  toggleAutoTrade(Boolean(event.target.checked));
});
$("trader-toggle-btn")?.addEventListener("click", () => {
  const cur = Boolean(lastRenderedTraderData?.account?.auto_trade);
  toggleAutoTrade(!cur);
});
$("trader-open-config")?.addEventListener("click", () => {
  const det = $("trader-capital-details");
  if (det) det.open = true;
  $("trader-config-card")?.scrollIntoView({behavior: "smooth", block: "nearest"});
});

$("trader-refresh")?.addEventListener("click", () => loadTrader());

$("trader-reconcile")?.addEventListener("click", async () => {
  const btn = $("trader-reconcile");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Đang đồng bộ…";
  }
  status("trader-status", "Đang đồng bộ vị thế với Binance…");
  try {
    const res = await api("trader/reconcile", "POST");
    await loadTrader();
    const blockedNote = res.entries_blocked ? " · Cổng vào lệnh vẫn đang bị chặn để kiểm tra thêm." : "";
    status("trader-status", `Đồng bộ sàn xong · Đóng đồng bộ: ${res.synced_closed || 0} lệnh${blockedNote}.`);
  } catch (err) {
    status("trader-status", err.message, true);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Đồng bộ sàn";
    }
  }
});

$("trader-restore")?.addEventListener("click", () => {
  if (currentTraderMode !== "PAPER") {
    status("trader-backup-status", `Không thể khôi phục ở chế độ ${currentTraderMode}. Chỉ cho phép khi ở chế độ PAPER.`, true);
    return;
  }
  $("trader-restore-file")?.click();
});
$("trader-restore-file")?.addEventListener("change", async (event) => {
  const input = event.target;
  const file = input.files[0];
  input.value = "";
  if (!file) return;
  if (currentTraderMode !== "PAPER") {
    status("trader-backup-status", `Không thể khôi phục ở chế độ ${currentTraderMode}. Chỉ cho phép khi ở chế độ PAPER.`, true);
    return;
  }
  const restore = $("trader-restore");
  if (restore) restore.disabled = true;
  status("trader-backup-status", "Đang kiểm tra tệp sao lưu…");
  try {
    const backup = await api("trader/restore?preview=true", "POST", file);
    const confirmed = await showTraderConfirmDialog({
      title: "Xác nhận khôi phục từ bản sao lưu",
      lines: [
        "Thông tin bản sao lưu đã kiểm tra:",
      ],
      bullets: [
        `Thời gian sao lưu: ${time(backup.exported_at)}`,
        `Vốn khả dụng (Cash): ${dec(backup.cash, 2)} USDT`,
        `Vị thế đang mở: ${backup.open_positions} · Lệnh đã đóng: ${backup.closed_positions}`,
      ],
      note: "Khôi phục sẽ ghi đè số dư và toàn bộ bản ghi vị thế Trader hiện có trên máy này.",
      confirmLabel: "Xác nhận khôi phục",
      confirmCls: "danger",
    });
    if (!confirmed) {
      status("trader-backup-status", "Đã hủy khôi phục.");
      return;
    }
    if (currentTraderMode !== "PAPER") {
      throw new Error(`Không thể khôi phục ở chế độ ${currentTraderMode}. Chỉ cho phép ở chế độ PAPER.`);
    }
    await api("trader/restore?preview=false", "POST", file);
    await loadTrader();
    status("trader-backup-status", "Đã khôi phục số dư, vị thế và lịch sử lệnh Trader.");
  } catch (error) {
    status("trader-backup-status", error.message, true);
  } finally {
    updateRestoreAvailability(currentTraderMode);
  }
});

function validateTraderConfigInputs(formElements) {
  const cap = formElements.initial_capital.valueAsNumber;
  const maxRisk = formElements.max_risk_pct.valueAsNumber;
  const maxLev = formElements.max_leverage.valueAsNumber;
  const slip = formElements.slippage_bps?.valueAsNumber ?? 2;
  if (!Number.isFinite(cap) || cap <= 0 || cap > 1e12) {
    throw new Error("Vốn ban đầu phải lớn hơn 0 và không vượt quá 1e12 USDT.");
  }
  if (!Number.isFinite(maxRisk) || maxRisk < 0.25 || maxRisk > 5) {
    throw new Error("Rủi ro tối đa / lệnh phải nằm trong khoảng 0.25% đến 5%.");
  }
  if (!Number.isFinite(maxLev) || maxLev < 1 || maxLev > 10) {
    throw new Error("Đòn bẩy tối đa phải nằm trong khoảng 1x đến 10x.");
  }
  if (!Number.isFinite(slip) || slip < 0 || slip > 50) {
    throw new Error("Paper Slippage phải nằm trong khoảng 0 đến 50 bps.");
  }
  return {
    initial_capital: cap,
    auto_trade: Boolean(formElements.auto_trade.checked),
    risk_profile: formElements.risk_profile.value,
    max_risk_pct: maxRisk,
    max_leverage: maxLev,
    slippage_bps: slip,
  };
}

$("trader-risk-profile")?.addEventListener("change", (event) => {
  const preset = riskProfilePresets[event.target.value];
  if (!preset) return;
  const f = $("trader-form").elements;
  f.max_risk_pct.value = preset.max_risk_pct;
  f.max_leverage.value = preset.max_leverage;
});

$("trader-reset")?.addEventListener("click", async () => {
  const resetBtn = $("trader-reset");
  let payload;
  try {
    payload = validateTraderConfigInputs($("trader-form").elements);
  } catch (err) {
    status("trader-status", err.message, true);
    return;
  }
  const confirmed = await showTraderConfirmDialog({
    title: "Xác nhận Reset Wallet",
    lines: [
      `Bạn đang yêu cầu Reset Wallet theo Initial Capital mới: ${dec(payload.initial_capital, 2)} USDT.`,
      "Reset sẽ:",
    ],
    bullets: [
      "Đặt vốn khả dụng theo giá trị Initial Capital mới.",
      "Xóa toàn bộ bản ghi vị thế Trader hiện có, gồm cả vị thế đang mở và lịch sử các lệnh đã đóng.",
      "Không phải chỉ đặt lại số dư hiển thị.",
    ],
    note: "Dữ liệu vị thế bị xóa sẽ không thể phục hồi nếu chưa có backup.",
    confirmLabel: "Xác nhận Reset Wallet",
    confirmCls: "danger",
  });
  if (!confirmed) return;

  if (resetBtn) resetBtn.disabled = true;
  status("trader-status", "Đang đặt lại ví…");
  try {
    renderTrader(await api("trader/config", "PUT", {
      ...payload,
      reset_wallet: true,
    }));
    $("trader-capital-details").open = false;
    status("trader-status", "Đã đặt lại ví và áp dụng cấu hình rủi ro.");
  } catch (err) {
    status("trader-status", err.message, true);
  } finally {
    if (resetBtn) resetBtn.disabled = false;
  }
});

task("trader-form", "trader-status", "Đang lưu cấu hình…", async (form) => {
  const payload = validateTraderConfigInputs(form.elements);
  renderTrader(await api("trader/config", "PUT", {
    ...payload,
    reset_wallet: false,
  }));
  $("trader-capital-details").open = false;
  return "Đã lưu cấu hình Bot Trader.";
});
$("history-kind").addEventListener("change", () => { historyPage = 0; history(); });
$("history-symbol")?.addEventListener("change", () => { historyPage = 0; history(); });
$("history-decision")?.addEventListener("change", () => { historyPage = 0; history(); });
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

$("analysis-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = $("analysis-form").querySelector("button[type=submit]");
  const sym = String($("analysis-symbol").value || "").trim().toUpperCase();
  if (!/^[A-Z0-9]{2,24}$/.test(sym)) {
    status("analysis-status", "Mã hợp đồng không hợp lệ (VD: BTCUSDT).", true);
    return;
  }
  $("analysis-symbol").value = sym;
  $("analysis-out").replaceChildren();
  if (typeof siState !== "undefined") {
    siState.selectedSymbol = sym;
    siState.manualJob = {symbol: sym, steps: []};
    if (typeof renderLiveSignalPipeline === "function") {
      renderLiveSignalPipeline(sym, buildSevenStepPipeline({aiProvider: siState.latestCycle?.ai_provider || "off"}), {isProcessing: true});
    }
  }
  await runJob(
    "analysis",
    {symbol: sym, notify: $("analysis-notify").checked},
    "analysis-status",
    `Đang thu thập dữ liệu & phân tích (${sym})…`,
    manualMethodProgress,
    "analysis-cancel",
    submit,
  ).then(handleManualAnalysisComplete).catch((err) => {
    if (typeof siState !== "undefined") siState.manualJob = null;
    status("analysis-status", err.message, true);
  });
});

let replayBusy = false;
let replayElapsedTimer = null;
let lastReplayValid = false;

function setReplayInlineError(message = "") {
  const box = $("backtest-form-error");
  if (!box) return;
  box.textContent = message;
  box.hidden = !message;
}

function validateReplayForm(form) {
  const els = form.elements;
  const symbol = String(els.symbol.value || "").trim().toUpperCase();
  const makeErr = (msg, field = null, advanced = false) => {
    const err = new Error(msg);
    err.field = field;
    err.advanced = advanced;
    return err;
  };
  if (!/^[A-Z0-9]{2,24}$/.test(symbol)) {
    throw makeErr("Mã hợp đồng không hợp lệ (VD: BTCUSDT).", els.symbol);
  }
  els.symbol.value = symbol;

  const interval = String(els.interval.value || "4h");
  if (interval !== "4h" && interval !== "1h") {
    throw makeErr("Khung đánh giá chỉ hỗ trợ 4H hoặc 1H.");
  }

  const start = String(els.start.value || "").trim();
  const end = String(els.end.value || "").trim();
  if (!start) throw makeErr("Vui lòng chọn ngày bắt đầu (UTC).", els.start);
  if (!end) throw makeErr("Vui lòng chọn ngày kết thúc (UTC).", els.end);
  if (start >= end) {
    throw makeErr("Ngày bắt đầu phải nhỏ hơn ngày kết thúc.", els.end);
  }

  const initialEquity = els.initial_equity.valueAsNumber;
  if (!Number.isFinite(initialEquity) || initialEquity <= 0 || initialEquity > 1e12) {
    throw makeErr("Vốn ban đầu phải lớn hơn 0 và không vượt quá 1e12 USDT.", els.initial_equity);
  }

  const riskPct = els.risk_fraction.valueAsNumber;
  if (!Number.isFinite(riskPct) || riskPct < 0.25 || riskPct > 5) {
    throw makeErr("Rủi ro / lệnh phải nằm trong khoảng 0.25% đến 5%.", els.risk_fraction, true);
  }
  const feeBps = els.fee_bps.valueAsNumber;
  if (!Number.isFinite(feeBps) || feeBps < 0 || feeBps > 100) {
    throw makeErr("Phí (bps) phải nằm trong khoảng 0 đến 100.", els.fee_bps, true);
  }
  const slipBps = els.slippage_bps.valueAsNumber;
  if (!Number.isFinite(slipBps) || slipBps < 0 || slipBps > 100) {
    throw makeErr("Trượt giá (bps) phải nằm trong khoảng 0 đến 100.", els.slippage_bps, true);
  }
  const minRr = els.min_rr.valueAsNumber;
  if (!Number.isFinite(minRr) || minRr < 1 || minRr > 10) {
    throw makeErr("R/R tối thiểu phải nằm trong khoảng 1 đến 10.", els.min_rr, true);
  }
  const maxHold = els.max_hold_hours.valueAsNumber;
  if (!Number.isFinite(maxHold) || !Number.isInteger(maxHold) || maxHold < 1 || maxHold > 72) {
    throw makeErr("Giữ tối đa phải là số nguyên từ 1 đến 72 giờ.", els.max_hold_hours, true);
  }

  return {
    symbol,
    interval,
    start: start + "T00:00:00Z",
    end: end + "T00:00:00Z",
    initial_equity: initialEquity,
    risk_fraction: riskPct / 100,
    fee_bps: feeBps,
    slippage_bps: slipBps,
    min_rr: minRr,
    max_hold_hours: maxHold,
    strict_mode: Boolean(els.strict_mode.checked),
    enable_tp1_be: Boolean(els.enable_tp1_be.checked),
    funding: Boolean(els.funding.checked),
  };
}

$("backtest-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (replayBusy) return;
  const form = event.currentTarget;
  const submit = $("backtest-submit") || form.querySelector("button[type=submit]");
  const out = $("backtest-out");

  let payload;
  try {
    payload = validateReplayForm(form);
  } catch (err) {
    setReplayInlineError(err.message);
    status("backtest-status", err.message, true);
    if (err.advanced && $("replay-advanced")) $("replay-advanced").open = true;
    err.field?.focus();
    return;
  }

  replayBusy = true;
  setReplayInlineError("");
  if (submit) {
    submit.disabled = true;
    submit.textContent = "Đang chạy Replay…";
  }
  if (lastReplayValid && out) out.classList.add("is-refreshing");

  const startedAt = Date.now();
  const tfLabel = payload.interval.toUpperCase();
  const updateRunningStatus = () => {
    const elapsed = Math.max(0, Math.floor((Date.now() - startedAt) / 1000));
    status(
      "backtest-status",
      `Đang tải dữ liệu lịch sử 4 khung & chạy Strategy Replay (${payload.symbol} · ${tfLabel})… (${elapsed}s)`,
    );
  };
  updateRunningStatus();
  clearInterval(replayElapsedTimer);
  replayElapsedTimer = setInterval(updateRunningStatus, 1000);

  try {
    const result = await api("backtest", "POST", payload);
    const elapsed = Math.max(1, Math.round((Date.now() - startedAt) / 1000));
    const methodChip = $("replay-method-chip");
    if (methodChip) {
      methodChip.textContent = result?.method || "";
      methodChip.hidden = !result?.method;
    }
    if (out) {
      out.classList.remove("is-refreshing");
      out.replaceChildren(...backtestResult(result, {
        source: "run",
        savedAt: Date.now(),
        recordId: result?.id,
      }));
      const oosCard = out.querySelector(".replay-oos-card");
      const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
      oosCard?.scrollIntoView({behavior: reduced ? "auto" : "smooth", block: "start"});
    }
    lastReplayValid = true;
    status("backtest-status", `Đã hoàn tất & lưu kết quả Strategy Replay (${result.symbol} · ${tfLabel}) trong ${elapsed}s.`);
  } catch (err) {
    const msg = err?.message || "Chạy Strategy Replay thất bại.";
    setReplayInlineError(msg);
    status("backtest-status", msg, true);
    if (out) {
      out.classList.remove("is-refreshing");
      if (lastReplayValid && !out.querySelector(".replay-stale-note")) {
        out.prepend(el("div", "Lần chạy mới thất bại — đang giữ nguyên báo cáo thành công trước đó.", "replay-stale-note"));
      }
    }
  } finally {
    clearInterval(replayElapsedTimer);
    replayElapsedTimer = null;
    replayBusy = false;
    if (submit) {
      submit.disabled = false;
      submit.textContent = "Chạy Strategy Replay";
    }
  }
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
  let sys = null;
  try {
    sys = await api("system");
    if (Array.isArray(sys?.watchlist)) syncWatchlistSelectors(sys.watchlist);
  } catch {}
  renderFrame();
  route();
  connection();
  refreshOperations();
  if (typeof initPreflightOnStartup === "function") {
    initPreflightOnStartup(sys);
  }
  api("trader").then((t) => { if (typeof updateAsideAccount === "function") updateAsideAccount(t); }).catch(() => {});
  setInterval(() => {
    if (document.visibilityState !== "visible") return;
    api("trader").then((t) => { if (typeof updateAsideAccount === "function") updateAsideAccount(t); }).catch(() => {});
    connection();
  }, 30_000);
  resumeStoredJob("analysis");
  window.addEventListener("hashchange", route);
  new ResizeObserver(chart).observe($("chart"));
}
bootstrap();
