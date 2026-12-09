"use strict";
// AI Agent UI backed by the integrated Desktop ChatGPT tab (per-symbol isolated sessions, no Playwright).

const agentState = {
  mode: "signal",
  signalBridgeId: "",
  desktopTabActive: false,
  desktopTabLoggedIn: false,
  desktopThreads: {},
  isDefaultAiProvider: false,
  autoJobId: "",
  autoJobActive: false,
  autoPollInFlightJobId: "",
  autoPollGen: 0,
  autoPollFailures: 0,
  autoTimer: null,
};

const QA_PRESETS = [
  "Đánh giá rủi ro vào lệnh ngay lúc này theo 4 khung thời gian và dữ liệu Futures?",
  "Rà soát các vị thế đang mở: điểm SL/TP1 hiện tại có hợp lý với Regime không?",
  "Những ngưỡng hỗ trợ/kháng cự và kịch bản đảo chiều cần theo dõi trong 4–12 giờ tới?",
  "Đề xuất mức rủi ro tối đa cho lệnh kế tiếp dựa trên Risk Guard và trạng thái ví hiện tại?",
];

const AUTO_TERMINAL_STATES = new Set(["completed", "failed", "cancelled", "needs_manual_fix"]);
const AUTO_BADGE_MAP = {
  running: ["Đang chạy", "running"],
  waiting_reply: ["Đang chờ Tab ChatGPT", "running"],
  verifying: ["Đang kiểm chứng", "running"],
  completed: ["Hoàn tất", "done"],
  needs_manual_fix: ["Cần sửa JSON", "blocked"],
  failed: ["Thất bại", "error"],
  cancelled: ["Đã hủy", "blocked"],
};
const MAX_AUTO_POLL_RETRIES = 5;

function hasDesktopChatGPTTab() {
  return Boolean(window.pywebview?.api && typeof window.pywebview.api.focus_chatgpt === "function");
}

function setAgentMode(mode, {focus = false} = {}) {
  agentState.mode = mode === "qa" ? "qa" : "signal";
  const isSignal = agentState.mode === "signal";
  const tabSig = $("agent-tab-signal");
  const tabQa = $("agent-tab-qa");
  if (tabSig) {
    tabSig.setAttribute("aria-selected", String(isSignal));
    tabSig.tabIndex = isSignal ? 0 : -1;
  }
  if (tabQa) {
    tabQa.setAttribute("aria-selected", String(!isSignal));
    tabQa.tabIndex = isSignal ? -1 : 0;
  }
  if ($("agent-panel-signal")) $("agent-panel-signal").hidden = !isSignal;
  if ($("agent-panel-qa")) $("agent-panel-qa").hidden = isSignal;
  if (focus) (isSignal ? tabSig : tabQa)?.focus();
}

function setAutoButtonsDisabled(busy) {
  const canRun = agentState.desktopTabActive;
  if ($("agent-signal-auto-btn")) $("agent-signal-auto-btn").disabled = busy || !canRun;
  if ($("agent-qa-auto-btn")) $("agent-qa-auto-btn").disabled = busy || !canRun;
}

function renderDesktopStatus(info) {
  const desk = info?.desktop_tab || null;
  agentState.desktopTabActive = Boolean(desk?.available);
  agentState.desktopTabLoggedIn = Boolean(desk?.logged_in);
  agentState.desktopThreads = info?.threads || desk?.threads || {};
  agentState.desktopCurrentUrl = desk?.url || "";

  const badge = $("agent-desktop-badge");
  if (badge) {
    if (!agentState.desktopTabActive) {
      badge.className = "badge blocked";
      badge.textContent = "Chưa mở Desktop App (Tab ChatGPT)";
    } else if (agentState.desktopTabLoggedIn) {
      const n = Object.keys(agentState.desktopThreads).length;
      badge.className = "badge done";
      badge.textContent = `Tab ChatGPT đã đăng nhập ✓ (${n} mã có session riêng)`;
    } else {
      badge.className = "badge blocked";
      badge.textContent = "Tab ChatGPT đang mở · Hãy đăng nhập 1 lần";
    }
  }
  if ($("agent-focus-tab-btn")) {
    $("agent-focus-tab-btn").textContent = hasDesktopChatGPTTab() ? "Chuyển sang Tab ChatGPT" : "Mở Tab ChatGPT";
  }
  setAutoButtonsDisabled(agentState.autoJobActive);
  renderSymbolThreads(agentState.desktopThreads);
}

function renderSymbolThreads(threads) {
  const host = $("agent-threads-list");
  if (!host) return;
  const entries = Object.entries(threads || {});
  if (!entries.length) {
    host.replaceChildren(
      el(
        "p",
        "Chưa có Project/Session nào trong DB. Khi chạy phân tích hoặc hỏi đáp cho một mã, hệ thống sẽ tự lưu session riêng trong SQLite (bạn cũng có thể gắn URL Project ChatGPT riêng cho từng mã).",
        "panel-note",
      ),
    );
    return;
  }
  host.replaceChildren(
    table(
      ["Mã", "Project ChatGPT", "Session hiện tại", "Lượt (phiên / tổng)", "Xoay vòng", "Thao tác"],
      entries.map(([sym, item]) => {
        const hasProject = Boolean(item.project_url);
        const projBadge = hasProject
          ? el("span", `${item.project_name || sym} ✓`, "badge done")
          : el("span", "Chưa gắn Project", "badge");
        const sessTxt = item.active_session_url
          ? `Session #${item.session_index || 1} (đang dùng)`
          : `Chờ tạo Session #${item.session_index || 1}`;
        const turnsTxt = `${item.turns_in_session || 0} / ${item.total_turns || 0}`;
        const rotTxt = item.rotated_count ? `${item.rotated_count} lần` : "0";
        const actions = el("div", null, "controls");
        actions.append(
          button("Gắn Project", async () => {
            const suggested = (agentState.desktopCurrentUrl || "").includes("/g/g-p-")
              ? agentState.desktopCurrentUrl
              : (item.project_url || "");
            const url = prompt(
              `Dán URL Project ChatGPT cho ${sym} (VD: https://chatgpt.com/g/g-p-.../project).\nMẹo: mở Project của ${sym} trên Tab 2 rồi bấm lại nút này để tự điền sẵn:`,
              suggested,
            );
            if (url === null) return;
            try {
              await api(`chatgpt-web/threads/${encodeURIComponent(sym)}/project`, "PUT", {
                project_url: url.trim() || null,
                project_name: `LCA - ${sym}`,
              });
              status("agent-status", `Đã lưu Project ChatGPT cho ${sym} vào SQLite DB.`);
              await loadAgentBridge();
            } catch (err) {
              status("agent-status", err.message, true);
            }
          }, "secondary btn-xs"),
          button("Reset session", async () => {
            if (!confirm(`Đóng session hiện tại của ${sym} và tạo session mới trong cùng Project ở lượt chạy tiếp theo?`)) return;
            try {
              await api(`chatgpt-web/threads/${encodeURIComponent(sym)}?keep_project=true`, "DELETE");
              status("agent-status", `Đã reset session của ${sym} (giữ nguyên Project).`);
              await loadAgentBridge();
            } catch (err) {
              status("agent-status", err.message, true);
            }
          }, "secondary btn-xs"),
        );
        return [el("strong", sym), projBadge, sessTxt, turnsTxt, rotTxt, actions];
      }),
    ),
  );
}

function renderSignalPrepareSummary(prep) {
  const host = $("agent-signal-prep-meta");
  if (!host || !prep) return;
  const plans = Object.entries(prep.eligible_plans || {});
  const nodes = [
    definitions([
      ["Mã phân tích", prep.symbol],
      ["Regime hiện tại", `${prep.regime?.regime || "—"} (Tradable: ${prep.regime?.tradable ? "Có" : "Không"})`],
      ["Kịch bản đạt lọc", plans.length ? `${plans.length} kịch bản` : "0 (Deterministic chặn / đứng ngoài)"],
      ["Hạn hiệu lực", prep.expires_at ? time(prep.expires_at) : "—"],
    ]),
  ];
  if (plans.length) {
    nodes.push(
      table(
        ["Kịch bản", "Chiều", "Entry", "SL", "TP1", "TP", "R/R"],
        plans.map(([pid, p]) => [
          pid,
          el("span", p.direction, `badge ${dirBadgeCls(p.direction)}`),
          price(p.entry),
          price(p.stop),
          p.tp1 != null ? price(p.tp1) : "—",
          price(p.target),
          dec(p.risk_reward, 2),
        ]),
      ),
    );
  } else if (prep.deterministic_blocks?.length) {
    nodes.push(el("div", `Lưu ý lọc Deterministic: ${prep.deterministic_blocks.join(" · ")}`, "notice-strip"));
  }
  host.replaceChildren(...nodes);
}

function renderAgentSignalResult(result) {
  const host = $("agent-signal-result");
  if (!host) return;
  const nodes = [];
  const d = result.decision || {};
  const expired = d.direction !== "NO TRADE" && d.expires_at != null && Date.now() >= d.expires_at;
  if (d.direction === "LONG" || d.direction === "SHORT") {
    const bar = el("div", null, "agent-action-bar");
    const info = el(
      "span",
      expired
        ? "Tín hiệu đã hết hạn — không thể mở lệnh mới."
        : `Tín hiệu ${result.symbol} (${d.direction}) đã được khóa giá từ dữ liệu Python thật.`,
    );
    const openBtn = button(
      "Mở vị thế trên Bot Trader",
      async () => {
        openBtn.disabled = true;
        status("agent-signal-status", "Đang kiểm tra & mở vị thế trên Bot Trader…");
        try {
          await api("trader/open/" + encodeURIComponent(result.id), "POST");
          status("agent-signal-status", `Đã mở vị thế ${result.symbol} (${d.direction}) trên Bot Trader.`);
        } catch (err) {
          status("agent-signal-status", err.message, true);
        } finally {
          openBtn.disabled = false;
        }
      },
      "",
    );
    if (expired) openBtn.disabled = true;
    bar.append(info, openBtn);
    nodes.push(bar);
  }
  nodes.push(...analysisResult(result));
  host.replaceChildren(...nodes);
}

function stopAutoPolling() {
  if (agentState.autoTimer) {
    clearTimeout(agentState.autoTimer);
    agentState.autoTimer = null;
  }
}

function renderAutoJob(job) {
  const box = $("agent-auto-box");
  if (!box || !job) return;
  box.hidden = false;
  const [badgeLabel, badgeCls] = AUTO_BADGE_MAP[job.status] || [job.status, ""];
  const badge = $("agent-auto-badge");
  if (badge) {
    badge.textContent = badgeLabel;
    badge.className = `badge ${badgeCls}`;
  }
  if ($("agent-auto-title")) {
    $("agent-auto-title").textContent =
      job.mode === "qa" ? `Hỏi đáp tự động (${job.symbol})` : `Phân tích tín hiệu tự động (${job.symbol})`;
  }
  if ($("agent-auto-msg")) {
    $("agent-auto-msg").textContent = job.message || "";
  }
  const terminal = AUTO_TERMINAL_STATES.has(job.status);
  if ($("agent-auto-cancel-btn")) $("agent-auto-cancel-btn").hidden = terminal;
  setAutoButtonsDisabled(!terminal);
  if (job.mode === "signal" && job.prep) {
    agentState.signalBridgeId = job.prep.bridge_id || "";
    renderSignalPrepareSummary(job.prep);
  }
}

async function handleAutoJobDone(job) {
  stopAutoPolling();
  setAutoButtonsDisabled(false);
  if (job.mode === "signal") {
    if (job.status === "completed" && job.result) {
      agentState.signalBridgeId = "";
      if ($("agent-json-fix-box")) $("agent-json-fix-box").hidden = true;
      renderAgentSignalResult(job.result);
      const notiMsg = notification(job.result.notification);
      status(
        "agent-signal-status",
        `Đã tự động nhận phản hồi từ Tab ChatGPT, chốt ${job.result.decision?.direction || "NO TRADE"} và lưu vào Lịch sử.${notiMsg ? " " + notiMsg : ""}`,
      );
      await loadAgentBridge();
    } else if (job.status === "needs_manual_fix") {
      if ($("agent-json-fix-box")) $("agent-json-fix-box").hidden = false;
      if ($("agent-signal-response")) $("agent-signal-response").value = job.raw_response || "";
      if ($("agent-signal-apply-btn")) $("agent-signal-apply-btn").disabled = !agentState.signalBridgeId;
      status(
        "agent-signal-apply-status",
        `${job.error || "JSON chưa hợp lệ"} — Bạn có thể chỉnh trực tiếp JSON bên trên rồi bấm "Kiểm chứng JSON & Chốt tín hiệu".`,
        true,
      );
    } else if (job.status === "failed") {
      status("agent-signal-status", job.error || job.message || "Phiên tự động thất bại", true);
    }
    return;
  }

  if (job.mode === "qa") {
    if (job.status === "completed") {
      status("agent-qa-status", "Đã nhận câu trả lời từ Tab ChatGPT và tự động lưu vào Nhật ký AI Agent.");
      await loadAgentBridge();
    } else if (job.status === "failed") {
      status("agent-qa-status", job.error || job.message || "Phiên hỏi đáp tự động thất bại", true);
    }
  }
}

async function pollAutoJob(jobId) {
  stopAutoPolling();
  if (
    !jobId
    || agentState.autoJobId !== jobId
    || !agentState.autoJobActive
    || agentState.autoPollInFlightJobId === jobId
  ) {
    return;
  }
  const myGen = ++agentState.autoPollGen;
  agentState.autoPollInFlightJobId = jobId;
  try {
    const job = await api("chatgpt-web/auto/" + encodeURIComponent(jobId));
    if (agentState.autoJobId !== jobId || !agentState.autoJobActive || agentState.autoPollGen !== myGen) {
      return;
    }
    agentState.autoPollFailures = 0;
    renderAutoJob(job);
    if (AUTO_TERMINAL_STATES.has(job.status)) {
      agentState.autoJobActive = false;
      await handleAutoJobDone(job);
      return;
    }
    agentState.autoTimer = setTimeout(() => pollAutoJob(jobId), 1000);
  } catch (err) {
    if (agentState.autoJobId !== jobId || !agentState.autoJobActive || agentState.autoPollGen !== myGen) {
      return;
    }
    stopAutoPolling();
    const isMissing = /404|Không tìm thấy/i.test(String(err?.message || ""));
    if (isMissing) {
      agentState.autoJobActive = false;
      agentState.autoJobId = "";
      setAutoButtonsDisabled(false);
      status("agent-status", err.message, true);
      return;
    }
    agentState.autoPollFailures += 1;
    if (agentState.autoPollFailures <= MAX_AUTO_POLL_RETRIES) {
      const delayMs = Math.min(5000, 1000 * agentState.autoPollFailures);
      status("agent-status", `Tạm mất kết nối (${agentState.autoPollFailures}/${MAX_AUTO_POLL_RETRIES}) — đang nối lại…`, true);
      agentState.autoTimer = setTimeout(() => pollAutoJob(jobId), delayMs);
      return;
    }
    setAutoButtonsDisabled(true);
    status("agent-status", `Mất kết nối khi theo dõi phiên: ${err.message}`, true, () => {
      if (agentState.autoJobId === jobId && agentState.autoJobActive) {
        agentState.autoPollFailures = 0;
        pollAutoJob(jobId);
      }
    });
  } finally {
    if (agentState.autoPollGen === myGen) {
      agentState.autoPollInFlightJobId = "";
    }
  }
}

async function startAutoSignal(event) {
  if (event) event.preventDefault();
  const sym = ($("agent-signal-symbol")?.value || "BTCUSDT").trim().toUpperCase();
  const notify = Boolean($("agent-signal-auto-notify")?.checked);
  if ($("agent-signal-notify")) $("agent-signal-notify").checked = notify;
  if ($("agent-json-fix-box")) $("agent-json-fix-box").hidden = true;
  $("agent-signal-result")?.replaceChildren();
  status("agent-signal-apply-status", "");
  status("agent-signal-status", `Đang lấy dữ liệu thật ${sym} & gửi sang session riêng trên Tab ChatGPT…`);
  setAutoButtonsDisabled(true);
  try {
    const job = await api("chatgpt-web/auto/signal", "POST", {symbol: sym, notify});
    agentState.autoJobId = job.id;
    agentState.autoJobActive = true;
    agentState.autoPollFailures = 0;
    renderAutoJob(job);
    pollAutoJob(job.id);
  } catch (err) {
    agentState.autoJobActive = false;
    setAutoButtonsDisabled(false);
    status("agent-signal-status", err.message, true);
  }
}

async function startAutoQa(event) {
  if (event) event.preventDefault();
  const sym = ($("agent-qa-symbol")?.value || "BTCUSDT").trim().toUpperCase();
  const question = ($("agent-qa-question")?.value || "").trim();
  if (!question) {
    status("agent-qa-status", "Vui lòng nhập câu hỏi hoặc chọn 1 gợi ý nhanh.", true);
    return;
  }
  status("agent-qa-status", `Đang tổng hợp ngữ cảnh thật ${sym} & gửi sang session riêng trên Tab ChatGPT…`);
  setAutoButtonsDisabled(true);
  try {
    const job = await api("chatgpt-web/auto/qa", "POST", {
      symbol: sym,
      question,
      include_market: Boolean($("agent-qa-ctx-market")?.checked),
      include_trader: Boolean($("agent-qa-ctx-trader")?.checked),
      include_risk: Boolean($("agent-qa-ctx-risk")?.checked),
    });
    agentState.autoJobId = job.id;
    agentState.autoJobActive = true;
    agentState.autoPollFailures = 0;
    renderAutoJob(job);
    pollAutoJob(job.id);
  } catch (err) {
    agentState.autoJobActive = false;
    setAutoButtonsDisabled(false);
    status("agent-qa-status", err.message, true);
  }
}

async function cancelAutoJob() {
  const jobId = agentState.autoJobId;
  if (!jobId) return;
  const btn = $("agent-auto-cancel-btn");
  if (btn) btn.disabled = true;
  try {
    const job = await api(`chatgpt-web/auto/${encodeURIComponent(jobId)}/cancel`, "POST");
    if (agentState.autoJobId !== jobId) return;
    stopAutoPolling();
    agentState.autoJobActive = false;
    setAutoButtonsDisabled(false);
    renderAutoJob(job);
    if (job.status !== "cancelled" && AUTO_TERMINAL_STATES.has(job.status)) {
      await handleAutoJobDone(job);
    }
  } catch (err) {
    status("agent-status", err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function applyFixedSignal(event) {
  if (event) event.preventDefault();
  if (!agentState.signalBridgeId) return;
  const rawResponse = ($("agent-signal-response")?.value || "").trim();
  if (!rawResponse) return;
  const btn = $("agent-signal-apply-btn");
  if (btn) btn.disabled = true;
  status("agent-signal-apply-status", "Đang kiểm chứng JSON & khóa mức giá Python…");
  try {
    const res = await api("chatgpt-web/signal/apply", "POST", {
      bridge_id: agentState.signalBridgeId,
      raw_response: rawResponse,
      notify: Boolean($("agent-signal-notify")?.checked),
    });
    agentState.signalBridgeId = "";
    if ($("agent-json-fix-box")) $("agent-json-fix-box").hidden = true;
    renderAgentSignalResult(res);
    const notiMsg = notification(res.notification);
    status("agent-signal-status", `Đã chốt quyết định ${res.decision?.direction || "NO TRADE"}.${notiMsg ? " " + notiMsg : ""}`);
  } catch (err) {
    status("agent-signal-apply-status", err.message, true);
  } finally {
    if (btn) btn.disabled = !agentState.signalBridgeId;
  }
}

function renderQaPresets() {
  const host = $("agent-qa-presets");
  if (!host || host.childElementCount) return;
  host.replaceChildren(
    ...QA_PRESETS.map((text) =>
      button(text, () => {
        if ($("agent-qa-question")) $("agent-qa-question").value = text;
      }, "secondary agent-preset-chip"),
    ),
  );
}

async function loadAgentQaHistory() {
  const host = $("agent-qa-history");
  if (!host) return;
  try {
    const items = await api("chatgpt-web/qa/history?limit=15");
    if (!items.length) {
      host.replaceChildren(el("div", "Chưa có bản ghi hỏi đáp AI Agent nào.", "empty-state"));
      return;
    }
    const list = el("div", null, "agent-qa-list");
    for (const item of items) {
      const cardItem = el("div", null, "agent-qa-item");
      const head = el("div", null, "agent-qa-item-head");
      const titleWrap = el("div", null, "decision-title");
      titleWrap.append(el("strong", item.symbol), el("span", time(item.created_at), "step-meta"));
      const delBtn = button("Xóa", async () => {
        if (!confirm("Xóa bản ghi hỏi đáp này?")) return;
        delBtn.disabled = true;
        try {
          await api("chatgpt-web/qa/" + encodeURIComponent(item.id), "DELETE");
          await loadAgentQaHistory();
        } catch (err) {
          status("agent-qa-status", err.message, true);
          delBtn.disabled = false;
        }
      }, "danger btn-xs");
      head.append(titleWrap, delBtn);
      cardItem.append(head, el("p", `Hỏi: ${item.question}`, "agent-qa-q"), el("pre", item.answer, "agent-qa-a"));
      if (item.prompt) cardItem.append(detail("Xem Prompt ngữ cảnh đã gửi", item.prompt));
      list.append(cardItem);
    }
    host.replaceChildren(list);
  } catch (err) {
    host.replaceChildren(el("p", err.message, "status error"));
  }
}

function syncDefaultAiButton(activeProvider) {
  agentState.isDefaultAiProvider = activeProvider === "chatgpt_web";
  const btn = $("agent-set-default-btn");
  if (!btn) return;
  if (agentState.isDefaultAiProvider) {
    btn.textContent = "Đang dùng làm AI mặc định ✓ (Bấm để tắt)";
    btn.className = "";
  } else {
    btn.textContent = "Dùng làm AI mặc định cho Tín hiệu";
    btn.className = "secondary";
  }
}

function renderAgentAutomationStatus(sysSettings, autoData, turns) {
  const summaryEl = $("agent-automation-summary");
  const scopeEl = $("agent-auto-scope");
  const turnsEl = $("agent-recent-turns");
  if (scopeEl && sysSettings?.ai_periodic_scope) scopeEl.value = sysSettings.ai_periodic_scope;
  if (summaryEl) {
    const providerLabel = sysSettings?.active_ai_model || autoData?.active_ai_model || "Deterministic Core";
    const isAutoOn = (sysSettings?.ai_provider || autoData?.ai_provider) === "chatgpt_web";
    const interval = autoData?.interval_seconds || sysSettings?.monitor_interval_seconds || 600;
    const nextTxt = autoData?.next_cycle_at ? ` · Lần quét kế tiếp: ${time(autoData.next_cycle_at)}` : "";
    summaryEl.textContent =
      `AI mặc định: ${providerLabel}${isAutoOn ? " (Đang bật)" : " (Chưa bật chatgpt_web)"} · Chu kỳ quét: ${Math.round(interval / 60)} phút (${interval}s)${nextTxt}`;
  }
  if (turnsEl) {
    const list = Array.isArray(turns) ? turns : [];
    if (!list.length) {
      turnsEl.replaceChildren(el("p", "Chưa có lượt gọi AI Agent nào được ghi nhận.", "panel-note"));
    } else {
      turnsEl.replaceChildren(
        table(
          ["Mã", "Provider", "Vai trò", "Nguồn", "Thời gian", "Kết quả"],
          list.map((t) => [
            t.symbol,
            t.provider,
            t.role,
            t.source,
            time(t.started_at),
            el("span", t.success ? "Thành công" : "Lỗi", `badge ${t.success ? "done" : "error"}`),
          ]),
        ),
      );
    }
  }
}

async function loadAgentBridge() {
  renderQaPresets();
  setAgentMode(agentState.mode);
  try {
    const [webStatus, sysSettings, autoData, turns] = await Promise.all([
      api("chatgpt-web/status"),
      api("settings").catch(() => null),
      api("automation").catch(() => null),
      api("agent/turns?limit=12").catch(() => []),
    ]);
    renderDesktopStatus(webStatus);
    if (sysSettings) syncDefaultAiButton(sysSettings.ai_provider);
    renderAgentAutomationStatus(sysSettings, autoData, turns);
  } catch (err) {
    status("agent-status", err.message, true);
  }
  await loadAgentQaHistory();
  if (
    agentState.autoJobId
    && agentState.autoJobActive
    && !agentState.autoTimer
    && agentState.autoPollInFlightJobId !== agentState.autoJobId
  ) {
    agentState.autoPollFailures = 0;
    pollAutoJob(agentState.autoJobId);
  }
}

$("agent-tab-signal")?.addEventListener("click", () => setAgentMode("signal"));
$("agent-tab-qa")?.addEventListener("click", () => setAgentMode("qa"));
for (const tabId of ["agent-tab-signal", "agent-tab-qa"]) {
  $(tabId)?.addEventListener("keydown", (event) => {
    if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      event.preventDefault();
      setAgentMode(agentState.mode === "signal" ? "qa" : "signal", {focus: true});
    } else if (event.key === "Home") {
      event.preventDefault();
      setAgentMode("signal", {focus: true});
    } else if (event.key === "End") {
      event.preventDefault();
      setAgentMode("qa", {focus: true});
    }
  });
}

$("agent-focus-tab-btn")?.addEventListener("click", async () => {
  if (hasDesktopChatGPTTab()) {
    await window.pywebview.api.focus_chatgpt();
    return;
  }
  status("agent-status", "Hãy mở ứng dụng Desktop (`.venv/bin/python -m lca.cockpit_desktop`) để dùng Tab ChatGPT tích hợp.", true);
});

$("agent-threads-refresh-btn")?.addEventListener("click", () => loadAgentBridge());

$("agent-threads-clear-all")?.addEventListener("click", async () => {
  if (!confirm("Reset toàn bộ session ChatGPT riêng của tất cả các mã?")) return;
  try {
    await api("chatgpt-web/threads", "DELETE");
    status("agent-status", "Đã reset toàn bộ session ChatGPT theo mã.");
    await loadAgentBridge();
  } catch (err) {
    status("agent-status", err.message, true);
  }
});

$("agent-set-default-btn")?.addEventListener("click", async () => {
  const btn = $("agent-set-default-btn");
  if (btn) btn.disabled = true;
  const nextProvider = agentState.isDefaultAiProvider ? "off" : "chatgpt_web";
  status("agent-status", nextProvider === "chatgpt_web" ? "Đang bật Tab ChatGPT cho luồng phân tích chính…" : "Đang tắt AI Agent mặc định…");
  try {
    const updated = await api("settings", "PUT", {ai_provider: nextProvider});
    syncDefaultAiButton(updated.ai_provider);
    if (typeof connection === "function") connection();
    const scopeLabels = {
      eligible: "chỉ khi đạt lọc Deterministic",
      candidates: "các mã có kịch bản đạt R/R sau lọc Regime & phong cách",
      all: "toàn bộ danh sách theo dõi",
    };
    const scopeTxt = scopeLabels[updated.ai_periodic_scope] || updated.ai_periodic_scope || "theo phạm vi đã lưu";
    status(
      "agent-status",
      updated.ai_provider === "chatgpt_web"
        ? `Đã chọn Tab ChatGPT tích hợp làm AI provider mặc định. Vòng quét tự động sẽ gọi AI theo phạm vi đã lưu (${scopeTxt}).`
        : "Đã chuyển AI Agent mặc định về chế độ tắt (Deterministic Core).",
    );
    await loadAgentBridge();
  } catch (err) {
    status("agent-status", err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
});

$("agent-auto-scope")?.addEventListener("change", async (event) => {
  const sel = event.target;
  sel.disabled = true;
  status("agent-status", "Đang cập nhật phạm vi gọi AI trong vòng quét tự động…");
  try {
    await api("settings", "PUT", {ai_periodic_scope: sel.value});
    if (typeof connection === "function") connection();
    await loadAgentBridge();
    status("agent-status", "Đã lưu phạm vi gọi AI tự động.");
  } catch (err) {
    status("agent-status", err.message, true);
  } finally {
    sel.disabled = false;
  }
});

$("agent-trigger-cycle-btn")?.addEventListener("click", async () => {
  const btn = $("agent-trigger-cycle-btn");
  if (btn) btn.disabled = true;
  status("agent-status", "Đang kích hoạt vòng quét tự động ngay…");
  try {
    const res = await api("automation/run-now", "POST");
    status("agent-status", `${res.detail}. Theo dõi kết quả chi tiết ở tab Tín hiệu.`);
    await loadAgentBridge();
  } catch (err) {
    status("agent-status", err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
});

$("agent-signal-form")?.addEventListener("submit", startAutoSignal);
$("agent-qa-form")?.addEventListener("submit", startAutoQa);
$("agent-auto-cancel-btn")?.addEventListener("click", cancelAutoJob);
$("agent-signal-apply-form")?.addEventListener("submit", applyFixedSignal);
window.addEventListener("pywebviewready", () => loadAgentBridge());
