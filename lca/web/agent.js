"use strict";
// ChatGPT Web Incognito Bridge: Analyst+Critic Signal Council & Live-Context Q&A Assistant.

const agentBridgeState = {
  mode: "signal",
  signalBridgeId: "",
  signalSymbol: "BTCUSDT",
  signalPrompt: "",
  signalResult: null,
  qaSymbol: "BTCUSDT",
  qaQuestion: "",
  qaPrompt: "",
  qaPrepared: null,
  qaAutoSaved: false,
  chatgptUrl: "https://chatgpt.com/",
  playwrightAvailable: false,
  autoSupported: false,
  autoAnySupported: false,
  chromiumBrowsers: new Set(),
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

async function copyPromptToBrowserClipboard(text) {
  if (!text) return false;
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      return false;
    }
  }
  return false;
}

function setAgentMode(mode, {focus = false} = {}) {
  agentBridgeState.mode = mode === "qa" ? "qa" : "signal";
  const isSignal = agentBridgeState.mode === "signal";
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
  if (focus) {
    (isSignal ? tabSig : tabQa)?.focus();
  }
}

function isSelectedBrowserAutoSupported() {
  const selected = ($("agent-browser-select")?.value || "auto").trim().toLowerCase();
  if (!agentBridgeState.playwrightAvailable) return false;
  if (selected === "auto") return agentBridgeState.autoAnySupported;
  return agentBridgeState.chromiumBrowsers.has(selected);
}

function renderBrowserStatus(info) {
  const badge = $("agent-browser-badge");
  const sel = $("agent-browser-select");
  if (info?.url) agentBridgeState.chatgptUrl = info.url;
  agentBridgeState.playwrightAvailable = Boolean(info?.playwright_available);
  agentBridgeState.autoSupported = Boolean(info?.auto_supported);
  agentBridgeState.autoAnySupported = Boolean(info?.auto_any_supported ?? info?.auto_supported);
  agentBridgeState.chromiumBrowsers = new Set(Array.isArray(info?.chromium_browsers) ? info.chromium_browsers : []);
  const browsers = Array.isArray(info?.browsers) ? info.browsers : [];
  if (sel) {
    const prev = sel.value;
    const opts = [el("option", "Tự động chọn trình duyệt", "")];
    opts[0].value = "auto";
    for (const b of browsers) {
      const opt = el("option", b.name);
      opt.value = b.id;
      opts.push(opt);
    }
    sel.replaceChildren(...opts);
    sel.value = prev && [...sel.options].some((o) => o.value === prev) ? prev : "auto";
  }
  if (badge) {
    const ok = info?.status === "ok" && browsers.length > 0;
    badge.className = `badge ${ok ? "done" : "blocked"}`;
    const autoTxt = isSelectedBrowserAutoSupported() ? " · Auto Playwright sẵn sàng" : "";
    badge.textContent = ok
      ? `Sẵn sàng (${browsers.map((b) => b.name).join(", ")})${autoTxt}`
      : "Chưa tìm thấy trình duyệt ẩn danh";
  }
  setAutoButtonsDisabled(agentBridgeState.autoJobActive);
}

async function openChatGPTIncognito(copyText = "") {
  const browser = $("agent-browser-select")?.value || "auto";
  const browserCopied = copyText ? await copyPromptToBrowserClipboard(copyText) : false;
  const res = await api("chatgpt-web/open-incognito", "POST", {
    browser,
    copy_text: copyText || null,
  });
  return {
    ...res,
    copied: Boolean(res.copied || browserCopied),
  };
}

function applySignalPrepToUI(prep) {
  if (!prep) return;
  agentBridgeState.signalBridgeId = prep.bridge_id || "";
  agentBridgeState.signalSymbol = prep.symbol || "BTCUSDT";
  agentBridgeState.signalPrompt = prep.prompt || "";
  if ($("agent-signal-prompt")) $("agent-signal-prompt").value = prep.prompt || "";
  if ($("agent-signal-char-count")) $("agent-signal-char-count").textContent = `${num(prep.char_count)} ký tự`;
  if ($("agent-signal-open-btn")) $("agent-signal-open-btn").disabled = !prep.prompt;
  if ($("agent-signal-copy-btn")) $("agent-signal-copy-btn").disabled = !prep.prompt;
  if ($("agent-signal-apply-btn")) $("agent-signal-apply-btn").disabled = !prep.bridge_id;
  renderSignalPrepareSummary(prep);
}

function applyQaPrepToUI(prep, {autoSaved = false} = {}) {
  if (!prep) return;
  agentBridgeState.qaSymbol = prep.symbol || "BTCUSDT";
  agentBridgeState.qaQuestion = prep.question || "";
  agentBridgeState.qaPrompt = prep.prompt || "";
  agentBridgeState.qaPrepared = {
    symbol: agentBridgeState.qaSymbol,
    question: agentBridgeState.qaQuestion,
    prompt: agentBridgeState.qaPrompt,
  };
  agentBridgeState.qaAutoSaved = Boolean(autoSaved);
  if ($("agent-qa-prompt")) $("agent-qa-prompt").value = prep.prompt || "";
  if ($("agent-qa-char-count")) {
    $("agent-qa-char-count").textContent = `${num(prep.char_count)} ký tự · ${prep.context_summary}`;
  }
  if ($("agent-qa-open-btn")) $("agent-qa-open-btn").disabled = !prep.prompt;
  if ($("agent-qa-copy-btn")) $("agent-qa-copy-btn").disabled = !prep.prompt;
  if ($("agent-qa-save-btn")) $("agent-qa-save-btn").disabled = !prep.prompt || agentBridgeState.qaAutoSaved;
}

function renderSignalPrepareSummary(prep) {
  const host = $("agent-signal-prep-meta");
  if (!host) return;
  const plans = Object.entries(prep.eligible_plans || {});
  const nodes = [
    definitions([
      ["Mã phân tích", prep.symbol],
      ["Regime hiện tại", `${prep.regime?.regime || "—"} (Tradable: ${prep.regime?.tradable ? "Có" : "Không"})`],
      ["Rổ chiến lược", prep.sleeve_profile || "Mặc định"],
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
        status("agent-signal-apply-status", "Đang kiểm tra & mở vị thế trên Bot Trader…");
        try {
          await api("trader/open/" + encodeURIComponent(result.id), "POST");
          status("agent-signal-apply-status", `Đã mở vị thế ${result.symbol} (${d.direction}) trên Bot Trader.`);
        } catch (err) {
          status("agent-signal-apply-status", err.message, true);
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

const AUTO_TERMINAL_STATES = new Set(["completed", "failed", "cancelled", "needs_manual_fix"]);
const AUTO_BADGE_MAP = {
  running: ["Đang chạy", "running"],
  launching: ["Mở trình duyệt", "running"],
  sending: ["Đang gửi Prompt", "running"],
  waiting_reply: ["Đang chờ ChatGPT", "running"],
  verifying: ["Đang kiểm chứng", "running"],
  awaiting_human: ["Chờ bạn xác minh", "blocked"],
  completed: ["Hoàn tất", "done"],
  needs_manual_fix: ["Cần sửa JSON", "blocked"],
  failed: ["Thất bại", "error"],
  cancelled: ["Đã hủy", "blocked"],
};

function stopAutoPolling() {
  if (agentBridgeState.autoTimer) {
    clearTimeout(agentBridgeState.autoTimer);
    agentBridgeState.autoTimer = null;
  }
}

function setAutoButtonsDisabled(busy) {
  const canAuto = isSelectedBrowserAutoSupported();
  if ($("agent-signal-auto-btn")) $("agent-signal-auto-btn").disabled = busy || !canAuto;
  if ($("agent-qa-auto-btn")) $("agent-qa-auto-btn").disabled = busy || !canAuto;
}

function renderAutoJob(job) {
  const box = $("agent-auto-box");
  if (!box || !job) return;
  box.hidden = false;
  const waiting = job.status === "awaiting_human";
  box.classList.toggle("is-waiting", waiting);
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
    $("agent-auto-msg").textContent = job.gate_reason || job.message || "";
  }
  const terminal = AUTO_TERMINAL_STATES.has(job.status);
  if ($("agent-auto-resume-btn")) $("agent-auto-resume-btn").hidden = !waiting;
  if ($("agent-auto-cancel-btn")) $("agent-auto-cancel-btn").hidden = terminal;
  setAutoButtonsDisabled(!terminal);

  if (job.prep) {
    if (job.mode === "signal" && $("agent-signal-prompt") && !$("agent-signal-prompt").value) {
      applySignalPrepToUI(job.prep);
    } else if (job.mode === "qa" && $("agent-qa-prompt") && !$("agent-qa-prompt").value) {
      applyQaPrepToUI(job.prep);
    }
  }
}

async function handleAutoJobDone(job) {
  stopAutoPolling();
  setAutoButtonsDisabled(false);
  if (job.mode === "signal") {
    if (job.raw_response && $("agent-signal-response")) {
      $("agent-signal-response").value = job.raw_response;
    }
    if (job.status === "completed" && job.result) {
      agentBridgeState.signalResult = job.result;
      agentBridgeState.signalBridgeId = "";
      if ($("agent-signal-apply-btn")) $("agent-signal-apply-btn").disabled = true;
      renderAgentSignalResult(job.result);
      const notiMsg = notification(job.result.notification);
      status(
        "agent-signal-apply-status",
        `Đã tự động nhận phản hồi ChatGPT, chốt ${job.result.decision?.direction || "NO TRADE"} và lưu vào Lịch sử.${notiMsg ? " " + notiMsg : ""}`,
      );
      status("agent-signal-status", "Hoàn tất phiên ChatGPT Web tự động.");
    } else if (job.status === "needs_manual_fix") {
      if ($("agent-manual-details")) $("agent-manual-details").open = true;
      if ($("agent-signal-apply-btn")) $("agent-signal-apply-btn").disabled = false;
      status(
        "agent-signal-apply-status",
        `${job.error || "JSON chưa hợp lệ"} — Bạn có thể chỉnh trực tiếp câu trả lời bên trên rồi bấm "Kiểm chứng JSON & Chốt tín hiệu".`,
        true,
      );
    } else if (job.status === "failed") {
      status("agent-signal-status", job.error || job.message || "Phiên tự động thất bại", true);
    }
    return;
  }

  if (job.mode === "qa") {
    if (job.prep) {
      applyQaPrepToUI(job.prep, {autoSaved: job.status === "completed" && Boolean(job.result)});
    }
    if (job.raw_response && $("agent-qa-answer")) {
      $("agent-qa-answer").value = job.raw_response;
    }
    if (job.status === "completed" && job.result) {
      agentBridgeState.qaAutoSaved = true;
      if ($("agent-qa-save-btn")) $("agent-qa-save-btn").disabled = true;
      status("agent-qa-save-status", "Đã nhận câu trả lời từ ChatGPT Web Ẩn danh và lưu tự động vào Nhật ký AI Agent.");
      status("agent-qa-status", "Hoàn tất hỏi đáp tự động.");
      await loadAgentQaHistory();
    } else if (job.status === "failed") {
      agentBridgeState.qaAutoSaved = false;
      if ($("agent-qa-save-btn")) $("agent-qa-save-btn").disabled = !job.raw_response;
      status("agent-qa-status", job.error || job.message || "Phiên hỏi đáp tự động thất bại", true);
      if (job.raw_response) {
        status(
          "agent-qa-save-status",
          "Đã nhận được câu trả lời nhưng lưu tự động thất bại — bạn có thể bấm \"Lưu vào Nhật ký AI Agent\" để lưu thủ công.",
          true,
        );
      }
    }
  }
}

const MAX_AUTO_POLL_RETRIES = 5;

async function pollAutoJob(jobId) {
  stopAutoPolling();
  if (
    !jobId
    || agentBridgeState.autoJobId !== jobId
    || !agentBridgeState.autoJobActive
    || agentBridgeState.autoPollInFlightJobId === jobId
  ) {
    return;
  }
  const myGen = ++agentBridgeState.autoPollGen;
  agentBridgeState.autoPollInFlightJobId = jobId;
  try {
    const job = await api("chatgpt-web/auto/" + encodeURIComponent(jobId));
    if (agentBridgeState.autoJobId !== jobId || !agentBridgeState.autoJobActive || agentBridgeState.autoPollGen !== myGen) {
      return;
    }
    agentBridgeState.autoPollFailures = 0;
    renderAutoJob(job);
    if (AUTO_TERMINAL_STATES.has(job.status)) {
      agentBridgeState.autoJobActive = false;
      await handleAutoJobDone(job);
      return;
    }
    agentBridgeState.autoTimer = setTimeout(() => pollAutoJob(jobId), 1000);
  } catch (err) {
    if (agentBridgeState.autoJobId !== jobId || !agentBridgeState.autoJobActive || agentBridgeState.autoPollGen !== myGen) {
      return;
    }
    stopAutoPolling();
    const isMissing = /404|Không tìm thấy/i.test(String(err?.message || ""));
    if (isMissing) {
      agentBridgeState.autoJobActive = false;
      agentBridgeState.autoJobId = "";
      setAutoButtonsDisabled(false);
      status("agent-browser-status", err.message, true);
      return;
    }
    agentBridgeState.autoPollFailures += 1;
    if (agentBridgeState.autoPollFailures <= MAX_AUTO_POLL_RETRIES) {
      const delayMs = Math.min(5000, 1000 * agentBridgeState.autoPollFailures);
      status(
        "agent-browser-status",
        `Tạm mất kết nối khi theo dõi phiên tự động (${agentBridgeState.autoPollFailures}/${MAX_AUTO_POLL_RETRIES}) — đang thử nối lại…`,
        true,
      );
      agentBridgeState.autoTimer = setTimeout(() => pollAutoJob(jobId), delayMs);
      return;
    }
    setAutoButtonsDisabled(true);
    status(
      "agent-browser-status",
      `Mất kết nối tạm thời khi theo dõi phiên tự động: ${err.message}. Bấm "Thử lại" để tiếp tục theo dõi phiên đang chạy.`,
      true,
      () => {
        if (agentBridgeState.autoJobId === jobId && agentBridgeState.autoJobActive) {
          agentBridgeState.autoPollFailures = 0;
          pollAutoJob(jobId);
        }
      },
    );
  } finally {
    if (agentBridgeState.autoPollGen === myGen) {
      agentBridgeState.autoPollInFlightJobId = "";
    }
  }
}

async function startAutoSignal() {
  const sym = ($("agent-signal-symbol")?.value || "BTCUSDT").trim().toUpperCase();
  const browser = $("agent-browser-select")?.value || "auto";
  const notify = Boolean($("agent-signal-auto-notify")?.checked);
  if ($("agent-signal-notify")) $("agent-signal-notify").checked = notify;
  $("agent-signal-result")?.replaceChildren();
  if ($("agent-signal-response")) $("agent-signal-response").value = "";
  if ($("agent-signal-prompt")) $("agent-signal-prompt").value = "";
  status("agent-signal-apply-status", "");
  status("agent-signal-status", `Đang lấy dữ liệu thật ${sym} & mở cửa sổ ẩn danh ChatGPT…`);
  setAutoButtonsDisabled(true);
  try {
    const job = await api("chatgpt-web/auto/signal", "POST", {symbol: sym, browser, notify});
    agentBridgeState.autoJobId = job.id;
    agentBridgeState.autoJobActive = true;
    agentBridgeState.autoPollFailures = 0;
    if (job.prep) applySignalPrepToUI(job.prep);
    renderAutoJob(job);
    status("agent-signal-status", "Đã khởi chạy trình duyệt ẩn danh tự động. Nếu ChatGPT hỏi xác minh, hãy xác minh trên cửa sổ vừa mở rồi bấm Tiếp tục.");
    pollAutoJob(job.id);
  } catch (err) {
    agentBridgeState.autoJobActive = false;
    setAutoButtonsDisabled(false);
    status("agent-signal-status", err.message, true);
  }
}

async function startAutoQa() {
  const sym = ($("agent-qa-symbol")?.value || "BTCUSDT").trim().toUpperCase();
  const question = ($("agent-qa-question")?.value || "").trim();
  const browser = $("agent-browser-select")?.value || "auto";
  if (!question) {
    status("agent-qa-status", "Vui lòng nhập câu hỏi hoặc chọn 1 gợi ý nhanh.", true);
    return;
  }
  if ($("agent-qa-answer")) $("agent-qa-answer").value = "";
  if ($("agent-qa-prompt")) $("agent-qa-prompt").value = "";
  status("agent-qa-save-status", "");
  status("agent-qa-status", `Đang tổng hợp ngữ cảnh thật ${sym} & mở cửa sổ ẩn danh ChatGPT…`);
  setAutoButtonsDisabled(true);
  try {
    const job = await api("chatgpt-web/auto/qa", "POST", {
      symbol: sym,
      question,
      include_market: Boolean($("agent-qa-ctx-market")?.checked),
      include_trader: Boolean($("agent-qa-ctx-trader")?.checked),
      include_risk: Boolean($("agent-qa-ctx-risk")?.checked),
      browser,
    });
    agentBridgeState.autoJobId = job.id;
    agentBridgeState.autoJobActive = true;
    agentBridgeState.autoPollFailures = 0;
    if (job.prep) applyQaPrepToUI(job.prep, {autoSaved: false});
    if ($("agent-qa-save-btn")) $("agent-qa-save-btn").disabled = true;
    renderAutoJob(job);
    status("agent-qa-status", "Đã khởi chạy trình duyệt ẩn danh tự động.");
    pollAutoJob(job.id);
  } catch (err) {
    agentBridgeState.autoJobActive = false;
    setAutoButtonsDisabled(false);
    status("agent-qa-status", err.message, true);
  }
}

async function resumeAutoJob() {
  const jobId = agentBridgeState.autoJobId;
  if (!jobId) return;
  const btn = $("agent-auto-resume-btn");
  if (btn) btn.disabled = true;
  try {
    const job = await api(`chatgpt-web/auto/${encodeURIComponent(jobId)}/resume`, "POST");
    renderAutoJob(job);
  } catch (err) {
    status("agent-browser-status", err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function cancelAutoJob() {
  const jobId = agentBridgeState.autoJobId;
  if (!jobId) return;
  const btn = $("agent-auto-cancel-btn");
  if (btn) btn.disabled = true;
  try {
    const job = await api(`chatgpt-web/auto/${encodeURIComponent(jobId)}/cancel`, "POST");
    if (agentBridgeState.autoJobId !== jobId) return;
    stopAutoPolling();
    agentBridgeState.autoJobActive = false;
    setAutoButtonsDisabled(false);
    renderAutoJob(job);
    if (job.status !== "cancelled" && AUTO_TERMINAL_STATES.has(job.status)) {
      await handleAutoJobDone(job);
    }
  } catch (err) {
    status("agent-browser-status", err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function prepareAgentSignal(event) {
  if (event) event.preventDefault();
  const sym = ($("agent-signal-symbol")?.value || "BTCUSDT").trim().toUpperCase();
  const btn = $("agent-signal-prepare-btn");
  if (btn) btn.disabled = true;
  status("agent-signal-status", `Đang lấy dữ liệu thật 4 khung & Futures cho ${sym}…`);
  try {
    const prep = await api("chatgpt-web/signal/prepare", "POST", {symbol: sym});
    agentBridgeState.signalResult = null;
    $("agent-signal-response").value = "";
    $("agent-signal-result").replaceChildren();
    applySignalPrepToUI(prep);
    status("agent-signal-status", `Đã tạo prompt chuẩn cho ${prep.symbol}. Hãy bấm "Copy Prompt & Mở ChatGPT Ẩn danh".`);
  } catch (err) {
    status("agent-signal-status", err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function applyAgentSignal(event) {
  if (event) event.preventDefault();
  if (!agentBridgeState.signalBridgeId) {
    status("agent-signal-apply-status", "Hãy tạo prompt từ dữ liệu thật ở Bước 1 trước.", true);
    return;
  }
  const rawResponse = ($("agent-signal-response")?.value || "").trim();
  if (!rawResponse) {
    status("agent-signal-apply-status", "Hãy dán JSON phản hồi từ ChatGPT trước khi kiểm chứng.", true);
    return;
  }
  const btn = $("agent-signal-apply-btn");
  if (btn) btn.disabled = true;
  status("agent-signal-apply-status", "Đang kiểm chứng schema JSON & khóa mức giá Python…");
  try {
    const res = await api("chatgpt-web/signal/apply", "POST", {
      bridge_id: agentBridgeState.signalBridgeId,
      raw_response: rawResponse,
      notify: Boolean($("agent-signal-notify")?.checked),
    });
    agentBridgeState.signalResult = res;
    agentBridgeState.signalBridgeId = "";
    renderAgentSignalResult(res);
    const notiMsg = notification(res.notification);
    status(
      "agent-signal-apply-status",
      `Đã chốt quyết định ${res.decision?.direction || "NO TRADE"} và lưu vào Lịch sử.${notiMsg ? " " + notiMsg : ""}`,
    );
  } catch (err) {
    status("agent-signal-apply-status", err.message, true);
  } finally {
    if (btn) btn.disabled = !agentBridgeState.signalBridgeId;
  }
}

function renderQaPresets() {
  const host = $("agent-qa-presets");
  if (!host || host.childElementCount) return;
  host.replaceChildren(
    ...QA_PRESETS.map((text) => {
      const chip = button(text, () => {
        if ($("agent-qa-question")) $("agent-qa-question").value = text;
      }, "secondary agent-preset-chip");
      return chip;
    }),
  );
}

async function prepareAgentQa(event) {
  if (event) event.preventDefault();
  const sym = ($("agent-qa-symbol")?.value || "BTCUSDT").trim().toUpperCase();
  const question = ($("agent-qa-question")?.value || "").trim();
  if (!question) {
    status("agent-qa-status", "Vui lòng nhập câu hỏi hoặc chọn 1 gợi ý nhanh.", true);
    return;
  }
  const btn = $("agent-qa-prepare-btn");
  if (btn) btn.disabled = true;
  status("agent-qa-status", `Đang tổng hợp ngữ cảnh thật cho ${sym}…`);
  try {
    const prep = await api("chatgpt-web/qa/prepare", "POST", {
      symbol: sym,
      question,
      include_market: Boolean($("agent-qa-ctx-market")?.checked),
      include_trader: Boolean($("agent-qa-ctx-trader")?.checked),
      include_risk: Boolean($("agent-qa-ctx-risk")?.checked),
    });
    applyQaPrepToUI(prep);
    status("agent-qa-status", "Đã tạo Prompt ngữ cảnh thật. Bấm \"Copy Prompt & Mở ChatGPT Ẩn danh\" để hỏi đáp.");
  } catch (err) {
    status("agent-qa-status", err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function saveAgentQa(event) {
  if (event) event.preventDefault();
  if (agentBridgeState.qaAutoSaved) {
    status("agent-qa-save-status", "Câu trả lời tự động này đã được lưu vào Nhật ký AI Agent.", false);
    return;
  }
  const prep = agentBridgeState.qaPrepared;
  const sym = (prep?.symbol || $("agent-qa-symbol")?.value || agentBridgeState.qaSymbol || "BTCUSDT").trim().toUpperCase();
  const question = (prep?.question || $("agent-qa-question")?.value || agentBridgeState.qaQuestion || "").trim();
  const prompt = prep?.prompt || agentBridgeState.qaPrompt || $("agent-qa-prompt")?.value || "";
  const answer = ($("agent-qa-answer")?.value || "").trim();
  if (!question || !answer) {
    status("agent-qa-save-status", "Cần có cả câu hỏi và câu trả lời từ ChatGPT để lưu nhật ký.", true);
    return;
  }
  const btn = $("agent-qa-save-btn");
  if (btn) btn.disabled = true;
  status("agent-qa-save-status", "Đang lưu vào nhật ký AI Agent…");
  try {
    await api("chatgpt-web/qa/save", "POST", {
      symbol: sym,
      question,
      prompt,
      answer,
    });
    $("agent-qa-answer").value = "";
    status("agent-qa-save-status", "Đã lưu hỏi đáp vào nhật ký AI Agent.");
    await loadAgentQaHistory();
  } catch (err) {
    status("agent-qa-save-status", err.message, true);
  } finally {
    if (btn) btn.disabled = agentBridgeState.qaAutoSaved;
  }
}

async function loadAgentQaHistory() {
  const host = $("agent-qa-history");
  if (!host) return;
  try {
    const items = await api("chatgpt-web/qa/history?limit=15");
    if (!items.length) {
      host.replaceChildren(el("div", "Chưa có bản ghi hỏi đáp ChatGPT Ẩn danh nào.", "empty-state"));
      return;
    }
    const list = el("div", null, "agent-qa-list");
    for (const item of items) {
      const cardItem = el("div", null, "agent-qa-item");
      const head = el("div", null, "agent-qa-item-head");
      const titleWrap = el("div", null, "decision-title");
      titleWrap.append(
        el("strong", item.symbol),
        el("span", time(item.created_at), "step-meta"),
      );
      const delBtn = button("Xóa", async () => {
        if (!confirm("Xóa bản ghi hỏi đáp này?")) return;
        delBtn.disabled = true;
        try {
          await api("chatgpt-web/qa/" + encodeURIComponent(item.id), "DELETE");
          await loadAgentQaHistory();
        } catch (err) {
          status("agent-qa-save-status", err.message, true);
          delBtn.disabled = false;
        }
      }, "danger btn-xs");
      head.append(titleWrap, delBtn);
      cardItem.append(
        head,
        el("p", `Hỏi: ${item.question}`, "agent-qa-q"),
        el("pre", item.answer, "agent-qa-a"),
      );
      if (item.prompt) cardItem.append(detail("Xem Prompt ngữ cảnh đã gửi", item.prompt));
      list.append(cardItem);
    }
    host.replaceChildren(list);
  } catch (err) {
    host.replaceChildren(el("p", err.message, "status error"));
  }
}

function syncDefaultAiButton(activeProvider) {
  agentBridgeState.isDefaultAiProvider = activeProvider === "chatgpt_web";
  const btn = $("agent-set-default-btn");
  if (!btn) return;
  if (agentBridgeState.isDefaultAiProvider) {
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
  if (scopeEl && sysSettings?.ai_periodic_scope) {
    scopeEl.value = sysSettings.ai_periodic_scope;
  }
  if (summaryEl) {
    const providerLabel = sysSettings?.active_ai_model || autoData?.active_ai_model || "Deterministic Core";
    const isAutoOn = (sysSettings?.ai_provider || autoData?.ai_provider) === "chatgpt_web";
    const interval = autoData?.interval_seconds || sysSettings?.monitor_interval_seconds || 120;
    const nextTxt = autoData?.next_cycle_at ? ` · Lần quét kế tiếp: ${time(autoData.next_cycle_at)}` : "";
    summaryEl.textContent =
      `AI mặc định: ${providerLabel}${isAutoOn ? " (Đang bật)" : " (Chưa bật chatgpt_web)"} · Chu kỳ quét: ${interval}s${nextTxt}`;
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
  setAgentMode(agentBridgeState.mode);
  try {
    const [webStatus, sysSettings, autoData, turns] = await Promise.all([
      api("chatgpt-web/status"),
      api("settings").catch(() => null),
      api("automation").catch(() => null),
      api("agent/turns?limit=12").catch(() => []),
    ]);
    renderBrowserStatus(webStatus);
    if (sysSettings) syncDefaultAiButton(sysSettings.ai_provider);
    renderAgentAutomationStatus(sysSettings, autoData, turns);
  } catch (err) {
    status("agent-browser-status", err.message, true);
  }
  await loadAgentQaHistory();
  if (
    agentBridgeState.autoJobId
    && agentBridgeState.autoJobActive
    && !agentBridgeState.autoTimer
    && agentBridgeState.autoPollInFlightJobId !== agentBridgeState.autoJobId
  ) {
    agentBridgeState.autoPollFailures = 0;
    pollAutoJob(agentBridgeState.autoJobId);
  }
}

$("agent-tab-signal")?.addEventListener("click", () => setAgentMode("signal"));
$("agent-tab-qa")?.addEventListener("click", () => setAgentMode("qa"));
for (const tabId of ["agent-tab-signal", "agent-tab-qa"]) {
  $(tabId)?.addEventListener("keydown", (event) => {
    if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      event.preventDefault();
      setAgentMode(agentBridgeState.mode === "signal" ? "qa" : "signal", {focus: true});
    } else if (event.key === "Home") {
      event.preventDefault();
      setAgentMode("signal", {focus: true});
    } else if (event.key === "End") {
      event.preventDefault();
      setAgentMode("qa", {focus: true});
    }
  });
}

$("agent-browser-select")?.addEventListener("change", () => {
  setAutoButtonsDisabled(agentBridgeState.autoJobActive);
});

$("agent-quick-open")?.addEventListener("click", async () => {
  status("agent-browser-status", "Đang mở ChatGPT ở cửa sổ ẩn danh…");
  try {
    const res = await openChatGPTIncognito("");
    status("agent-browser-status", `Đã mở ${res.browser_name} (Ẩn danh) tới ChatGPT.`);
  } catch (err) {
    status("agent-browser-status", err.message, true);
  }
});

$("agent-set-default-btn")?.addEventListener("click", async () => {
  const btn = $("agent-set-default-btn");
  if (btn) btn.disabled = true;
  const nextProvider = agentBridgeState.isDefaultAiProvider ? "off" : "chatgpt_web";
  const browser = $("agent-browser-select")?.value || "auto";
  status("agent-browser-status", nextProvider === "chatgpt_web" ? "Đang bật ChatGPT Web Ẩn danh cho luồng phân tích chính…" : "Đang tắt AI Agent mặc định…");
  try {
    const updated = await api("settings", "PUT", {
      ai_provider: nextProvider,
      ...(nextProvider === "chatgpt_web" && browser !== "firefox" ? {chatgpt_web_browser: browser} : {}),
    });
    syncDefaultAiButton(updated.ai_provider);
    if (typeof connection === "function") connection();
    const scopeLabels = {
      eligible: "chỉ khi đạt lọc Deterministic",
      candidates: "các mã có kịch bản đạt R/R sau lọc Regime & phong cách",
      all: "toàn bộ danh sách theo dõi",
    };
    const scopeTxt = scopeLabels[updated.ai_periodic_scope] || updated.ai_periodic_scope || "theo phạm vi đã lưu";
    status(
      "agent-browser-status",
      updated.ai_provider === "chatgpt_web"
        ? `Đã chọn ChatGPT Web Ẩn danh làm AI provider mặc định. Vòng quét tự động sẽ gọi AI theo phạm vi đã lưu (${scopeTxt}).`
        : "Đã chuyển AI Agent mặc định về chế độ tắt (Deterministic Core).",
    );
    await loadAgentBridge();
  } catch (err) {
    status("agent-browser-status", err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
});

$("agent-auto-scope")?.addEventListener("change", async (event) => {
  const sel = event.target;
  sel.disabled = true;
  status("agent-browser-status", "Đang cập nhật phạm vi gọi AI trong vòng quét tự động…");
  try {
    await api("settings", "PUT", {ai_periodic_scope: sel.value});
    if (typeof connection === "function") connection();
    await loadAgentBridge();
    status("agent-browser-status", "Đã lưu phạm vi gọi AI tự động.");
  } catch (err) {
    status("agent-browser-status", err.message, true);
  } finally {
    sel.disabled = false;
  }
});

$("agent-trigger-cycle-btn")?.addEventListener("click", async () => {
  const btn = $("agent-trigger-cycle-btn");
  if (btn) btn.disabled = true;
  status("agent-browser-status", "Đang kích hoạt vòng quét tự động ngay…");
  try {
    const res = await api("automation/run-now", "POST");
    status("agent-browser-status", `${res.detail}. Theo dõi kết quả chi tiết ở tab Tín hiệu.`);
    await loadAgentBridge();
  } catch (err) {
    status("agent-browser-status", err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
});

$("agent-signal-auto-btn")?.addEventListener("click", startAutoSignal);
$("agent-qa-auto-btn")?.addEventListener("click", startAutoQa);
$("agent-auto-resume-btn")?.addEventListener("click", resumeAutoJob);
$("agent-auto-cancel-btn")?.addEventListener("click", cancelAutoJob);

$("agent-signal-form")?.addEventListener("submit", prepareAgentSignal);
$("agent-signal-apply-form")?.addEventListener("submit", applyAgentSignal);

$("agent-signal-open-btn")?.addEventListener("click", async () => {
  const prompt = $("agent-signal-prompt")?.value || agentBridgeState.signalPrompt;
  if (!prompt) return;
  status("agent-signal-status", "Đang copy Prompt & mở cửa sổ ẩn danh tới ChatGPT…");
  try {
    const res = await openChatGPTIncognito(prompt);
    status(
      "agent-signal-status",
      `Đã mở ${res.browser_name} (Ẩn danh)${res.copied ? " và copy Prompt vào Clipboard — bấm Ctrl/Cmd+V trong ChatGPT" : " — hãy bấm Chỉ Copy Prompt nếu cần"}.`,
    );
  } catch (err) {
    status("agent-signal-status", err.message, true);
  }
});

$("agent-signal-copy-btn")?.addEventListener("click", async () => {
  const prompt = $("agent-signal-prompt")?.value || agentBridgeState.signalPrompt;
  if (!prompt) return;
  const ok = await copyPromptToBrowserClipboard(prompt);
  status(
    "agent-signal-status",
    ok ? "Đã copy Prompt vào Clipboard." : "Trình duyệt chặn tự copy — hãy bôi đen khung Prompt và nhấn Cmd/Ctrl+C.",
    !ok,
  );
});

$("agent-qa-form")?.addEventListener("submit", prepareAgentQa);
$("agent-qa-save-form")?.addEventListener("submit", saveAgentQa);

$("agent-qa-open-btn")?.addEventListener("click", async () => {
  const prompt = $("agent-qa-prompt")?.value || agentBridgeState.qaPrompt;
  if (!prompt) return;
  status("agent-qa-status", "Đang copy Prompt ngữ cảnh & mở cửa sổ ẩn danh tới ChatGPT…");
  try {
    const res = await openChatGPTIncognito(prompt);
    status(
      "agent-qa-status",
      `Đã mở ${res.browser_name} (Ẩn danh)${res.copied ? " và copy Prompt vào Clipboard — dán trực tiếp vào ChatGPT" : ""}.`,
    );
  } catch (err) {
    status("agent-qa-status", err.message, true);
  }
});

$("agent-qa-copy-btn")?.addEventListener("click", async () => {
  const prompt = $("agent-qa-prompt")?.value || agentBridgeState.qaPrompt;
  if (!prompt) return;
  const ok = await copyPromptToBrowserClipboard(prompt);
  status(
    "agent-qa-status",
    ok ? "Đã copy Prompt vào Clipboard." : "Trình duyệt chặn tự copy — hãy bôi đen khung Prompt và nhấn Cmd/Ctrl+C.",
    !ok,
  );
});
