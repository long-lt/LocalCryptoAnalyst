"use strict";
// AI Agent UI backed by the integrated Desktop ChatGPT tab (per-symbol isolated sessions, no Playwright).

const agentState = {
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

function setAutoButtonsDisabled(busy) {
  const canRun = agentState.desktopTabActive;
  if ($("agent-qa-auto-btn")) $("agent-qa-auto-btn").disabled = busy || !canRun;
  if ($("agent-sync-projects-btn")) $("agent-sync-projects-btn").disabled = busy || !canRun;
}

function renderDesktopStatus(info) {
  const desk = info?.desktop_tab || null;
  agentState.desktopTabActive = Boolean(desk?.available);
  agentState.desktopTabLoggedIn = Boolean(desk?.logged_in);
  agentState.desktopThreads = info?.threads || desk?.threads || {};
  agentState.desktopWatchlist = Array.isArray(info?.watchlist) ? info.watchlist : [];
  agentState.desktopCurrentUrl = desk?.url || "";

  const badge = $("agent-desktop-badge");
  if (badge) {
    if (!agentState.desktopTabActive) {
      badge.className = "badge blocked";
      badge.textContent = "Chưa mở Desktop App (Tab ChatGPT)";
    } else if (agentState.desktopTabLoggedIn) {
      const projCount = Object.values(agentState.desktopThreads).filter((t) => Boolean(t?.project_url)).length;
      const n = Object.keys(agentState.desktopThreads).length;
      badge.className = "badge done";
      badge.textContent = `Tab ChatGPT đã đăng nhập ✓ (${projCount} Project · ${n} mã có session)`;
    } else {
      badge.className = "badge blocked";
      badge.textContent = "Tab ChatGPT đang mở · Hãy đăng nhập 1 lần";
    }
  }
  if ($("agent-focus-tab-btn")) {
    $("agent-focus-tab-btn").textContent = hasDesktopChatGPTTab() ? "Chuyển sang Tab ChatGPT" : "Mở Tab ChatGPT";
  }
  setAutoButtonsDisabled(agentState.autoJobActive);
  renderSymbolThreads(agentState.desktopThreads, agentState.desktopWatchlist);
}

function renderSymbolThreads(threads, watchlist = []) {
  const host = $("agent-threads-list");
  if (!host) return;
  const merged = new Map();
  for (const sym of watchlist || []) {
    const k = String(sym || "").trim().toUpperCase();
    if (k) merged.set(k, (threads && threads[k]) || { symbol: k, project_name: `LCA - ${k}`, project_url: null, active_session_url: null, session_index: 1, turns_in_session: 0, total_turns: 0, rotated_count: 0 });
  }
  for (const [sym, item] of Object.entries(threads || {})) {
    merged.set(sym, item);
  }
  const entries = Array.from(merged.entries());
  if (!entries.length) {
    host.replaceChildren(
      el(
        "p",
        "Chưa có Project/Session nào trong DB. Khi chạy phân tích hoặc hỏi đáp cho một mã, hệ thống sẽ tự tạo Project ChatGPT riêng và lưu session trong SQLite.",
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
          : el("span", "Chưa có Project", "badge blocked");
        const sessTxt = item.active_session_url
          ? `Session #${item.session_index || 1} (đang dùng)`
          : `Chờ tạo Session #${item.session_index || 1}`;
        const turnsTxt = `${item.turns_in_session || 0} / ${item.total_turns || 0}`;
        const rotTxt = item.rotated_count ? `${item.rotated_count} lần` : "0";
        const actions = el("div", null, "controls");
        if (!hasProject) {
          actions.append(
            button("Tạo Project", async () => {
              status("agent-status", `Đang tự động tạo Project 'LCA - ${sym}' trên Tab ChatGPT…`);
              try {
                const res = await api(`chatgpt-web/threads/${encodeURIComponent(sym)}/project/auto`, "POST");
                const created = res?.result?.created;
                status(
                  "agent-status",
                  created
                    ? `Đã tạo mới Project 'LCA - ${sym}' trên ChatGPT và lưu vào SQLite DB.`
                    : `Đã liên kết Project sẵn có 'LCA - ${sym}' từ ChatGPT vào SQLite DB.`,
                );
                await loadAgentBridge();
              } catch (err) {
                status("agent-status", err.message, true);
              }
            }, "primary btn-xs"),
          );
        }
        actions.append(
          button(hasProject ? "Đổi URL" : "Gắn URL", async () => {
            const suggested = (agentState.desktopCurrentUrl || "").includes("/g/g-p-")
              ? agentState.desktopCurrentUrl
              : (item.project_url || "");
            const url = await showPromptDialog({
              title: `URL Project ChatGPT cho ${sym}`,
              lines: [
                `Dán URL Project ChatGPT cho ${sym} (VD: https://chatgpt.com/g/g-p-.../project).`,
                `Mẹo: mở Project của ${sym} trên Tab 2 rồi bấm lại nút này để tự điền sẵn.`,
              ],
              defaultValue: suggested,
              placeholder: "https://chatgpt.com/g/g-p-.../project",
              confirmLabel: "Lưu URL",
            });
            if (url === null) return;
            try {
              await api(`chatgpt-web/threads/${encodeURIComponent(sym)}/project`, "PUT", {
                project_url: url.trim() || null,
                project_name: `LCA - ${sym}`,
              });
              status("agent-status", `Đã lưu Project ChatGPT cho ${sym}.`);
              await loadAgentBridge();
            } catch (err) {
              status("agent-status", err.message, true);
            }
          }, "secondary btn-xs"),
          button("Reset session", async () => {
            const ok = await showTraderConfirmDialog({
              title: `Reset session ${sym}?`,
              lines: [`Đóng session hiện tại của ${sym} và tạo session mới trong cùng Project ở lượt chạy tiếp theo.`],
              confirmLabel: "Reset session",
              confirmCls: "danger",
            });
            if (!ok) return;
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
    $("agent-auto-title").textContent = `Hỏi đáp tự động (${job.symbol})`;
  }
  if ($("agent-auto-msg")) {
    $("agent-auto-msg").textContent = job.message || "";
  }
  const terminal = AUTO_TERMINAL_STATES.has(job.status);
  if ($("agent-auto-cancel-btn")) $("agent-auto-cancel-btn").hidden = terminal;
  setAutoButtonsDisabled(!terminal);
}

async function handleAutoJobDone(job) {
  stopAutoPolling();
  setAutoButtonsDisabled(false);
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

function normalizeAgentAnswer(raw) {
  const text = String(raw || "").replace(/\r\n?/g, "\n").trim();
  if (!text) return "";
  const lines = text.split("\n");
  const out = [];
  let shortBurst = [];
  const flushBurst = () => {
    if (!shortBurst.length) return;
    if (shortBurst.length >= 3) {
      out.push(shortBurst.join(" "));
    } else {
      out.push(...shortBurst);
    }
    shortBurst = [];
  };
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) {
      flushBurst();
      if (out.length && out[out.length - 1] !== "") out.push("");
      continue;
    }
    const isStructural = /^([-*•#\d>|]|```)/.test(line) || line.length > 26;
    if (isStructural) {
      flushBurst();
      out.push(line);
    } else {
      shortBurst.push(line);
    }
  }
  flushBurst();
  return out.join("\n").replace(/\n{3,}/g, "\n\n").trim();
}

let agentQaVisibleCount = 5;

async function loadAgentQaHistory() {
  const host = $("agent-qa-history");
  const countBadge = $("agent-qa-count");
  if (!host) return;
  try {
    const items = await api("chatgpt-web/qa/history?limit=15");
    if (countBadge) {
      countBadge.hidden = !items.length;
      countBadge.textContent = `${items.length} bản ghi`;
    }
    if (!items.length) {
      host.replaceChildren(el("div", "Chưa có bản ghi hỏi đáp AI Agent nào.", "empty-state"));
      return;
    }
    const visibleItems = items.slice(0, agentQaVisibleCount);
    const list = el("div", null, "agent-qa-list");
    for (const item of visibleItems) {
      const cardItem = el("div", null, "agent-qa-item");
      const head = el("div", null, "agent-qa-item-head");
      const titleWrap = el("div", null, "decision-title");
      titleWrap.append(el("strong", item.symbol), el("span", time(item.created_at), "step-meta"));
      const delBtn = button("Xóa", async () => {
        const ok = await showTraderConfirmDialog({
          title: "Xóa bản ghi hỏi đáp?",
          lines: [`Bản ghi hỏi đáp cho ${item.symbol} sẽ bị xóa vĩnh viễn.`],
          confirmLabel: "Xóa bản ghi",
          confirmCls: "danger",
        });
        if (!ok) return;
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

      const normalizedAnswer = normalizeAgentAnswer(item.answer);
      const ansEl = el("div", normalizedAnswer, "agent-qa-a");
      const isLong = normalizedAnswer.length > 600 || normalizedAnswer.split("\n").length > 10;
      const bodyNodes = [head, el("p", `Hỏi: ${item.question}`, "agent-qa-q"), ansEl];
      if (isLong) {
        const expandBtn = button("Mở rộng toàn bộ", () => {
          const expanded = ansEl.classList.toggle("is-expanded");
          expandBtn.textContent = expanded ? "Thu gọn" : "Mở rộng toàn bộ";
        }, "secondary btn-xs agent-qa-expand");
        bodyNodes.push(expandBtn);
      }
      if (item.prompt) bodyNodes.push(detail("Xem Prompt ngữ cảnh đã gửi", item.prompt));
      cardItem.append(...bodyNodes);
      list.append(cardItem);
    }
    const wrapperNodes = [list];
    if (items.length > visibleItems.length) {
      const moreWrap = el("div", null, "agent-qa-more");
      moreWrap.append(button(`Xem thêm ${items.length - visibleItems.length} bản ghi cũ hơn`, () => {
        agentQaVisibleCount += 5;
        loadAgentQaHistory();
      }, "secondary"));
      wrapperNodes.push(moreWrap);
    }
    host.replaceChildren(...wrapperNodes);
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
    btn.className = "secondary is-active-state";
  } else {
    btn.textContent = "Dùng làm AI mặc định cho Tín hiệu";
    btn.className = "secondary";
  }
}

async function loadAgentBridge() {
  renderQaPresets();
  try {
    const [webStatus, sysSettings] = await Promise.all([
      api("chatgpt-web/status"),
      api("settings").catch(() => null),
    ]);
    renderDesktopStatus(webStatus);
    if (sysSettings) syncDefaultAiButton(sysSettings.ai_provider);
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

$("agent-focus-tab-btn")?.addEventListener("click", async () => {
  if (hasDesktopChatGPTTab()) {
    await window.pywebview.api.focus_chatgpt();
    return;
  }
  status("agent-status", "Tính năng này cần mở ứng dụng Desktop LocalCryptoAnalyst để dùng Tab ChatGPT tích hợp.", true);
});

$("agent-sync-projects-btn")?.addEventListener("click", async () => {
  const btn = $("agent-sync-projects-btn");
  if (btn) btn.disabled = true;
  status("agent-status", "Đang tự động tạo Project ChatGPT cho toàn bộ danh mục theo dõi (có thể mất 10–30 giây)…");
  try {
    const res = await api("chatgpt-web/projects/sync", "POST");
    status(
      "agent-status",
      `Hoàn tất đồng bộ Project: tạo mới ${res.created_count}, liên kết sẵn ${res.reused_count}, lỗi ${res.failed_count}.`,
      res.failed_count > 0,
    );
    await loadAgentBridge();
  } catch (err) {
    status("agent-status", err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
});

$("agent-threads-refresh-btn")?.addEventListener("click", () => loadAgentBridge());

$("agent-threads-clear-all")?.addEventListener("click", async () => {
  const ok = await showTraderConfirmDialog({
    title: "Reset toàn bộ session ChatGPT?",
    lines: ["Tất cả các mã sẽ đóng session hiện tại và tạo session mới ở lượt chạy tiếp theo (giữ nguyên Project)."],
    confirmLabel: "Reset toàn bộ",
    confirmCls: "danger",
  });
  if (!ok) return;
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

$("agent-qa-form")?.addEventListener("submit", startAutoQa);
$("agent-auto-cancel-btn")?.addEventListener("click", cancelAutoJob);
window.addEventListener("pywebviewready", () => loadAgentBridge());
