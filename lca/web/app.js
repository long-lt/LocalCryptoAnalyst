"use strict";
// Agent chat, benchmark, background job polling, routing and app bootstrap.

let chatCursor = null;
let chatVersion = 0;
const chatGroups = new Map();

function renderAgentTurn(turn) {
  const item = el("details");
  const seconds = dec(turn.elapsed_ms / 1000, 2);
  item.append(el("summary", [turn.role, turn.provider === "agy" ? "Agy CLI" : "Ollama",
    turn.model, seconds + " giây", turn.success ? "Hoàn thành" : "Lỗi"].join(" · ")));
  const body = el("div");
  item.append(body);
  let loaded = false;
  item.addEventListener("toggle", async () => {
    if (!item.open || loaded) return;
    loaded = true;
    body.textContent = "Đang tải nội dung…";
    try {
      const data = await api("agent-turns/" + turn.id);
      body.replaceChildren();
      const input = el("details");
      input.append(el("summary", "Hướng dẫn và dữ liệu gửi đến " + turn.role),
        el("code", data.prompt_sha256 || ""), el("pre", data.instructions), el("pre", JSON.stringify(data.input, null, 2)));
      body.append(input, el("h3", data.error ? "Lỗi khi gọi model" : "Phản hồi của " + turn.role),
        el("pre", data.error || JSON.stringify(data.response, null, 2)));
    } catch (error) {
      loaded = false;
      body.textContent = error.message;
    }
  });
  return item;
}

let benchmarkSelection = 0;
async function showBenchmarkTurn(row) {
  const selection = ++benchmarkSelection;
  const detailNode = $("benchmark-detail");
  detailNode.replaceChildren(el("p", "Đang tải lượt trao đổi…"));
  try {
    const data = await api("agent-turns/" + row.id);
    if (selection !== benchmarkSelection) return;
    const input = el("details");
    input.append(el("summary", "Hướng dẫn và snapshot"), el("code", data.prompt_sha256 || ""), el("pre", data.instructions),
      el("pre", JSON.stringify(data.input, null, 2)));
    detailNode.replaceChildren(el("h3", row.case + " · " + row.model), input,
      el("pre", data.error || JSON.stringify(data.response, null, 2)));
  } catch (error) {
    if (selection === benchmarkSelection) detailNode.textContent = error.message;
  }
}

async function loadBenchmark(version) {
  const host = $("agent-benchmark");
  try {
    const [latest] = await api("history?kind=analyst_benchmark&limit=1");
    if (version !== chatVersion) return;
    $("benchmark-empty").hidden = Boolean(latest);
    $("benchmark-empty").textContent = "Chưa có kết quả so sánh model.";
    host.hidden = !latest;
    if (!latest || host.dataset.report === latest.id) return;
    const report = await api("history/" + latest.id);
    if (version !== chatVersion) return;
    const modelOrder = model => model === "qwen3.5:4b" ? 0 : model === "qwen3:8b" ? 1 : 2;
    const cases = new Map();
    for (const row of report.payload.rows) {
      if (!cases.has(row.case)) cases.set(row.case, []);
      cases.get(row.case).push(row);
    }
    const ordered = [...cases.values()].flatMap(group =>
      group.sort((a, b) => modelOrder(a.model) - modelOrder(b.model)));
    const rows = ordered.map(row => {
      const schema = row.error ? (/schema|JSON/i.test(row.error) ? "Sai cấu trúc" : "Chưa xác nhận") : "Hợp lệ";
      const matches = row.direction === row.expected_direction && row.plan === row.expected_plan;
      const missingPlan = ["LONG", "SHORT"].includes(row.direction) && row.plan == null;
      return [
        row.case,
        row.model,
        schema,
        row.direction ? el("span", row.direction, `badge ${dirBadgeCls(row.direction)}`) : "—",
        missingPlan ? "Thiếu plan_id" : row.plan ?? "—",
        el("span", row.error ? "Lỗi" : (matches ? "Khớp" : "Khác kỳ vọng"),
          `badge ${row.error ? "error" : (matches ? "done" : "blocked")}`),
        dec(row.elapsed_ms / 1000, 2),
        button("Xem lượt", () => showBenchmarkTurn(row)),
      ];
    });
    $("benchmark-date").textContent = time(report.created_at) +
      " · Snapshot mô phỏng BTCUSDT. Kỳ vọng NO TRADE khi dữ liệu cũ hoặc bằng chứng mâu thuẫn. Với setup hợp lệ, kỳ vọng LONG / long-breakout và chờ nến 15m xác nhận.";
    $("benchmark-table").replaceChildren(table([
      "Tình huống", "Model", "Schema", "Quyết định",
      "Kế hoạch", "So với kỳ vọng", {label: "Giây", cls: "num"}, {label: "Trao đổi", cls: "col-actions"},
    ], rows));
    ++benchmarkSelection;
    $("benchmark-detail").replaceChildren();
    host.dataset.report = latest.id;
  } catch (error) {
    if (version !== chatVersion) return;
    host.hidden = false;
    $("benchmark-empty").hidden = true;
    $("benchmark-date").textContent = error.message;
    delete host.dataset.report;
  }
}

async function loadAgentChat(older = false) {
  const version = ++chatVersion;

  const host = $("agent-sessions");
  const more = $("agent-older");
  more.disabled = true;
  if (!older && !chatGroups.size) host.replaceChildren(skeletonBlock(3));
  status("agent-status", "Đang tải nhật ký…");
  try {
    const params = new URLSearchParams();
    if (older && chatCursor) params.set("before", chatCursor);
    const hash = $("agent-prompt-filter").value.trim().toLowerCase();
    if (hash) params.set("prompt_sha256", hash);
    const turns = await api("agent-turns?" + params);
    if (version !== chatVersion) return;
    if (!older) {
      chatGroups.clear();
      host.replaceChildren();
    }
    for (const turn of turns) {
      let list = chatGroups.get(turn.session);
      if (!list) {
        const groupCard = el("article");
        groupCard.append(el("h2", turn.source + " · " + turn.symbol), el("p", time(turn.started_at)));
        list = el("div");
        groupCard.append(list);
        host.append(groupCard);
        chatGroups.set(turn.session, list);
      }
      list.prepend(renderAgentTurn(turn));
    }
    chatCursor = turns.at(-1)?.id;
    more.hidden = turns.length < 30;
    status("agent-status", chatGroups.size ? "" : "Chưa có lượt trao đổi được ghi nhận.");
  } catch (error) {
    if (version === chatVersion) {
      if (!older && !chatGroups.size) host.replaceChildren();
      status("agent-status", error.message, true, () => loadAgentChat(older));
    }
  } finally {
    if (version === chatVersion) more.disabled = false;
  }
}

/* Mobile & Tablet Navigation Drawer */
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

/* Persistent Job Monitoring (survives page refresh via sessionStorage) */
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
  pill.href = "#" + (first.path === "analysis" ? "analysis" : "scanner");
  pill.textContent = `${first.path === "analysis" ? `Đang phân tích ${first.symbol}` : "Đang quét Scanner"} (${elapsed}s)`;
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
      status(statusId, `${pending} · Thường mất 2–4 phút (${elapsed}s)`);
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
      pending: `Đang lấy dữ liệu và chạy Analyst, Reviewer (${stored.symbol || ""})…`,
      cancelBtnId: "analysis-cancel",
      submitBtn: $("analysis-form").querySelector("button[type=submit]"),
      onProgress: (steps) => $("analysis-out").replaceChildren(pipelineCard(steps, true)),
      onComplete: (result) => {
        $("analysis-out").replaceChildren(...analysisResult(result));
        status("analysis-status", notification(result.notification) || "Đã lưu kết quả.");
      },
    });
    return true;
  }
  if (path === "scanner") {
    pollExistingJob({
      ...stored,
      statusId: "scanner-status",
      pending: "Đang quét các cặp đủ thanh khoản…",
      cancelBtnId: "scanner-cancel",
      submitBtn: $("scanner-form").querySelector("button[type=submit]"),
      onProgress: (steps) => $("scan-out").replaceChildren(pipelineCard(steps, true)),
      onComplete: (result) => {
        ranking = result;
        $("scan-out").replaceChildren(...scanResult(ranking, $("scan-filter").value));
        status("scanner-status", notification(ranking.notification) || "Đã lưu kết quả quét.");
      },
    });
    return true;
  }
  return false;
}

const sections = {
  market: [["market", "Tổng quan"]],
  analysis: [["analysis", "Phân tích"], ["scanner", "Quét hợp đồng"], ["history", "Lịch sử tín hiệu"], ["agent-chat", "Nhật ký Agent"]],
  trader: [["trader", "Ví paper"]],
  backtest: [["backtest", "Backtest EMA/ATR"], ["backtest-history", "Lịch sử backtest"], ["benchmark", "So sánh model"]],
  settings: [["settings", "Cấu hình"], ["users", "Telegram"], ["alert-history", "Lịch sử thông báo"], ["skills", "Skill nâng cao"], ["live-monitor", "Nguồn dữ liệu"], ["logs", "Log chẩn đoán"]],
};

let operationsTimer;
async function refreshOperations() {
  try {
    const data = await api("automation");
    const scanning = data.last_cycle_started && (!data.last_cycle_finished || data.last_cycle_started > data.last_cycle_finished);
    $("ops-scan").textContent = data.cycle_error ? "Lỗi vòng quét" : data.state === "running"
      ? (scanning ? `Đang quét từ ${time(data.last_cycle_started)}` : `Vòng gần nhất xong lúc ${time(data.last_cycle_finished)}`) : data.state === "standby" ? "Chờ tiến trình quản lý ví" : "Chưa chạy";
    const checked = data.last_wallet_check;
    $("ops-watch").textContent = checked ? `${time(checked)}${Date.now() - checked > 15000 ? " · Chậm cập nhật" : ""}` : "Chưa ghi nhận";
    $("ops-open").textContent = data.open_symbols?.join(", ") || (data.open_symbols ? "Không có vị thế mở" : "Chưa có dữ liệu");
  } catch {
    for (const key of ["scan", "watch", "open"]) $("ops-" + key).textContent = "Không lấy được trạng thái";
  }
}

const routes = [...document.querySelectorAll("main > section")];
function route() {
  const requested = location.hash.slice(1);
  const recordMatch = /^(record|scan-record|backtest-record|alert-record)\/([a-zA-Z0-9_-]+)$/.exec(requested);
  const recordId = recordMatch?.[2];
  const page = recordId ? ({"backtest-record": "backtest-history", "alert-record": "alert-history"}[recordMatch[1]] || "history") : requested;
  const group = Object.keys(sections).find(key => sections[key].some(([hash]) => hash === page)) || "market";
  const active = sections[group].some(([hash]) => hash === page) ? page : "market";
  const historyKind = {"backtest-history": "backtest", "alert-history": "alert"}[active];
  const id = historyKind ? "history" : active;
  const subnav = $("section-links");
  subnav.hidden = sections[group].length < 2;
  subnav.replaceChildren(...sections[group].map(([hash, title]) => {
    const link = el("a", title);
    link.href = "#" + hash;
    if (hash === active) link.setAttribute("aria-current", "page");
    return link;
  }));
  clearInterval(operationsTimer);
  if (id === "market") {
    refreshOperations();
    operationsTimer = setInterval(refreshOperations, 5000);
  }
  for (const section of routes) section.hidden = section.id !== id;
  let activeLabel = "Thị trường";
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
    if (!resumeStoredJob("analysis") && !activeJobWatchers.has("analysis")) {
      loadLatestAnalysis($("analysis-symbol").value);
    }
  }
  if (id === "scanner") resumeStoredJob("scanner");
  if (id === "history") {
    const picker = $("history-kind");
    picker.closest("label").hidden = Boolean(historyKind);
    for (const option of picker.options) option.hidden = historyKind ? option.value !== historyKind : !["analysis", "scan"].includes(option.value);
    picker.value = historyKind || (recordMatch?.[1] === "scan-record" || (!recordId && picker.value === "scan") ? "scan" : "analysis");
    historyPage = 0;
    $("compare-actions").hidden = true;
    $("compare").replaceChildren();
    comparison = [];
    history();
    if (recordId) showRecord(recordId);
  }
  if (id === "benchmark") loadBenchmark(++chatVersion);
  if (id === "agent-chat") loadAgentChat();
  if (id === "logs") { loadLogs(); syncLogTimer(true); } else syncLogTimer(false);
  syncTraderTimer(id === "trader");
  if (id === "users") telegramUsers(false);
  if (id === "skills") skills();
  if (id === "settings") settings();
  syncLiveTimer(id === "market");
  syncLiveMonitor(id === "live-monitor");
  if (id === "market") chart();
}

/* Event Bindings */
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
  if (event.key === "/" && location.hash === "#live-monitor"
      && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || "")) {
    event.preventDefault();
    $("lm-search")?.focus();
  }
});

$("market-analyze-btn")?.addEventListener("click", () => {
  const sym = $("market-symbol").value;
  if ($("analysis-symbol")) $("analysis-symbol").value = sym;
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

$("refresh").addEventListener("click", () => { overview(); refreshLiveQuotes(); });
$("lm-search").addEventListener("input", lmRenderMarket);
$("lm-csv-refresh").addEventListener("click", lmLoadCsvFiles);
for (const sortBtn of document.querySelectorAll("#lm-table .th-sort")) {
  sortBtn.addEventListener("click", () => {
    const key = sortBtn.dataset.sort;
    if (lmSortKey === key) lmSortDesc = !lmSortDesc;
    else { lmSortKey = key; lmSortDesc = key !== "symbol"; }
    lmSyncSortHeaders();
    lmRenderMarket();
  });
}
$("market-form").addEventListener("submit", (event) => { event.preventDefault(); loadMarket($("market-symbol").value); });
$("market-symbol").addEventListener("change", () => { syncActiveQuote(); renderLiveQuotes(); loadMarket($("market-symbol").value); });
$("connection-check").addEventListener("click", connection);
$("agent-refresh").addEventListener("click", () => loadAgentChat());
$("agent-older").addEventListener("click", () => loadAgentChat(true));
$("scan-models").addEventListener("click", () => scanModels());
$("test-local-model").addEventListener("click", testLocalModel);
for (const name of ["ai_provider", "ollama_url", "agy_bin"]) {
  $("settings-form").elements[name].addEventListener("change", () => scanModels());
}
for (const name of ["ollama_model", "agy_model"]) {
  $("settings-form").elements[name].addEventListener("change", event => {
    ++testVersion;
    status("model-test-status", "");
    $("test-local-model").disabled = !event.target.value;
  });
}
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
bindBulkUserToggle("users-toggle-analysis", "Noti Phân tích AI", (val) => ({notify_analysis: val}));
bindBulkUserToggle("users-toggle-trader", "Noti Giao dịch Trader", (val) => ({notify_trader: val}));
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
  }));
  $("trader-capital-details").open = false;
  return "Đã lưu vốn và cấu hình độ rủi ro (ghi log vào hệ thống).";
});
$("history-kind").addEventListener("change", () => { historyPage = 0; history(); });
$("history-prev").addEventListener("click", () => { historyPage = Math.max(0, historyPage - 1); history(); });
$("history-next").addEventListener("click", () => { historyPage++; history(); });
$("compare-close")?.addEventListener("click", closeCompare);
$("scan-filter").addEventListener("change", () => {
  if (ranking) $("scan-out").replaceChildren(...scanResult(ranking, $("scan-filter").value));
});
$("new-skill").addEventListener("click", newSkill);
$("remove-skill").addEventListener("click", async () => {
  if (!confirm("Xóa bản Skill tùy chỉnh này?")) return;
  try {
    await api("skills/" + encodeURIComponent(skillForm.elements.name.value), "DELETE");
    newSkill();
    await skills();
  } catch (error) {
    status("skill-status", error.message, true);
  }
});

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
    `Đang lấy dữ liệu và chạy Analyst, Reviewer (${sym})…`,
    (steps) => $("analysis-out").replaceChildren(pipelineCard(steps, true)),
    "analysis-cancel",
    submit,
  ).then((result) => {
    if (!result) return;
    $("analysis-out").replaceChildren(...analysisResult(result));
    status("analysis-status", notification(result.notification) || "Đã lưu kết quả.");
  }).catch((err) => status("analysis-status", err.message, true));
});

$("scan-scope").addEventListener("change", () => {
  const broad = $("scan-scope").value === "perpetual";
  $("scan-limit-label").hidden = !broad;
  $("scan-contract-limit").disabled = !broad;
  for (const id of ["scan-filter", "scan-tech-only", "scan-notify"]) $(id).disabled = broad;
});

task("calibration-form", "calibration-status", "Đang tính tỷ lệ theo nhóm điểm…", async () => {
  $("calibration-out").replaceChildren();
  const file = $("calibration-file").files[0];
  const result = await api("calibration/fit", "POST", JSON.parse(await file.text()));
  $("calibration-out").replaceChildren(table(["Khoảng điểm", "Số mẫu", "Tỷ lệ thắng", "Đủ mẫu"],
    result.bins.map(b => [
      `[${b.lower}, ${b.upper}${b.upper_inclusive ? "]" : ")"}`, b.count,
      pct(b.win_rate), b.calibrated ? "Có" : "Chưa",
    ])));
  const m = result.metrics;
  return `${result.sample_count} mẫu huấn luyện · ${m.n}/${m.total_validation} mẫu kiểm định được chấm · Brier: ${m.n ? dec(m.brier_score, 4) : "chưa đủ dữ liệu"}`;
});

$("scanner-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = $("scanner-form").querySelector("button[type=submit]");
  const broad = $("scan-scope").value === "perpetual";
  const techOnly = broad || $("scan-tech-only").checked;
  const payload = broad
    ? {scope: "perpetual", contract_limit: Number($("scan-contract-limit").value)}
    : {notify: $("scan-notify").checked, ...(techOnly ? {ai_limit: 0} : {})};
  await runJob(
    "scanner",
    payload,
    "scanner-status",
    techOnly ? "Đang quét kỹ thuật (không chạy AI)…" : "Đang quét các cặp đủ thanh khoản…",
    (steps) => $("scan-out").replaceChildren(pipelineCard(steps, true)),
    "scanner-cancel",
    submit,
  ).then((result) => {
    if (!result) return;
    ranking = result;
    $("scan-out").replaceChildren(...scanResult(ranking, $("scan-filter").value));
    status("scanner-status", notification(ranking.notification) || "Đã lưu kết quả quét.");
  }).catch((err) => status("scanner-status", err.message, true));
});

task("backtest-form", "backtest-status", "Đang tải dữ liệu và mô phỏng…", async (form) => {
  const data = Object.fromEntries(new FormData(form));
  if (data.start >= data.end) {
    throw new Error("Ngày bắt đầu phải nhỏ hơn ngày kết thúc.");
  }
  data.start += "T00:00:00Z";
  data.end += "T00:00:00Z";
  data.risk_fraction = Number(data.risk_fraction) / 100;
  data.funding = form.elements.funding.checked;
  $("backtest-out").replaceChildren(...backtestResult(await api("backtest", "POST", data)));
  return "Đã lưu kết quả backtest.";
});
task("skill-form", "skill-status", "Đang lưu…", async (form) => {
  const {name, text} = Object.fromEntries(new FormData(form));
  openSkill(await api("skills/" + encodeURIComponent(name), "PUT", {text, enabled: form.elements.enabled.checked}));
  await skills();
  return "Đã lưu Skill.";
});
task("settings-form", "settings-status", "Đang lưu…", async (form) => {
  const entries = [...form.elements].filter((field) => field.name && !field.disabled &&
    !(["agy_model", "ollama_model"].includes(field.name) && !field.value && !field.required)).map((field) => [
    field.name, field.type === "checkbox" ? field.checked : field.type === "number" ? field.valueAsNumber : field.value,
  ]);
  fillSettings(await api("settings", "PUT", Object.fromEntries(entries)));
  connection();
  return "Đã lưu cài đặt.";
});

const dateInput = $("backtest-form").elements;
dateInput.end.value = new Date().toISOString().slice(0, 10);
dateInput.start.value = new Date(Date.now() - 60 * 86400000).toISOString().slice(0, 10);
newSkill();
lmSyncSortHeaders();
renderFrame();
route();
overview();
connection();
loadMarket($("market-symbol").value);
resumeStoredJob("analysis");
resumeStoredJob("scanner");
window.addEventListener("hashchange", route);
new ResizeObserver(chart).observe($("chart"));
