"use strict";
// Settings, Telegram subscribers and connectivity status.

function syncSettingsProviderFields(provider) {
  const form = $("settings-form");
  if (!form) return;
  const active = String(provider || form.elements.ai_provider?.value || "off").trim().toLowerCase();
  for (const wrapper of form.querySelectorAll("[data-ai-providers]")) {
    const allowed = String(wrapper.dataset.aiProviders || "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const show = allowed.includes(active);
    wrapper.hidden = !show;
    for (const ctrl of wrapper.querySelectorAll("input, select, textarea")) {
      ctrl.disabled = !show;
    }
  }
}

function fillSettings(data) {
  if (Array.isArray(data.watchlist)) syncWatchlistSelectors(data.watchlist);
  const form = $("settings-form");
  if (!form) return;
  for (const field of form.elements) {
    if (!field.name || !(field.name in data)) continue;
    if (field.type === "checkbox") field.checked = Boolean(data[field.name]);
    else field.value = data[field.name];
  }
  syncSettingsProviderFields(data.ai_provider);
  $("telegram-config").textContent = data.telegram_configured
    ? "Telegram đã cấu hình sẵn sàng."
    : "Thêm TELEGRAM_TOKEN và TELEGRAM_CHAT_ID trong tệp .env rồi khởi động lại.";
  const aiEl = $("ai-config");
  if (aiEl) {
    const prov = data.ai_provider || "off";
    const extra = prov === "openai"
      ? ` · OpenAI Key: ${data.openai_api_key_configured ? "Đã nạp" : "Chưa có trong .env"}`
      : prov === "gemini"
        ? ` · Gemini Key: ${data.gemini_api_key_configured ? "Đã nạp" : "Chưa có trong .env"}`
        : "";
    aiEl.textContent = `AI Engine: ${data.active_ai_model || "Deterministic Core"}${extra}`;
  }
}

$("settings-form")?.elements?.ai_provider?.addEventListener("change", (event) => {
  syncSettingsProviderFields(event.target.value);
});

async function settings() {
  try {
    fillSettings(await api("settings"));
    status("settings-status", "");
  } catch (error) {
    status("settings-status", error.message, true, settings);
  }
}

function renderTelegramUsers(data) {
  const analysisActive = data.analysis_active ?? data.active;
  const traderActive = data.trader_active ?? data.active;
  const syncToggle = (id, count) => {
    const elToggle = $(id);
    if (!elToggle) return;
    elToggle.disabled = data.total === 0;
    elToggle.checked = data.total > 0 && count === data.total;
    elToggle.indeterminate = count > 0 && count < data.total;
  };
  syncToggle("users-toggle-all", data.active);
  syncToggle("users-toggle-analysis", analysisActive);
  syncToggle("users-toggle-trader", traderActive);

  $("users-stats").replaceChildren(...[
    ["Tổng số user", data.total, ""],
    ["Nhận Tín hiệu", `${analysisActive}/${data.total}`, analysisActive > 0 ? "positive" : ""],
    ["Nhận Giao dịch Bot", `${traderActive}/${data.total}`, traderActive > 0 ? "positive" : ""],
  ].map(([label, value, cls]) => {
    const node = el("div", null, "metric");
    node.append(el("span", label), el("strong", String(value), cls || ""));
    return node;
  }));

  const makeUserSwitch = (u, checked, labelText, patchBody) => {
    const sw = el("label", null, "switch");
    sw.title = `${labelText}: ${checked ? "Đang bật — bấm để tắt" : "Đang tắt — bấm để bật"}`;
    const input = el("input");
    input.type = "checkbox";
    input.checked = !!checked;
    input.setAttribute("aria-label", `${labelText} cho ${u.display_name || u.username || u.chat_id}`);
    input.addEventListener("change", async () => {
      input.disabled = true;
      try {
        await api("telegram/users/" + encodeURIComponent(u.chat_id), "PATCH", patchBody(input.checked));
        await telegramUsers(false);
        status("users-status", `Đã ${input.checked ? "bật" : "tắt"} ${labelText} cho ${u.display_name || u.username || u.chat_id}.`);
      } catch (err) {
        input.checked = !input.checked;
        status("users-status", err.message, true);
      } finally {
        input.disabled = false;
      }
    });
    sw.append(input, el("span", null, "slider"));
    const wrap = el("div", null, "skill-actions");
    wrap.append(sw, el("span", checked ? "Bật" : "Tắt", `badge ${checked ? "done" : "blocked"}`));
    return wrap;
  };

  $("users-out").replaceChildren(table(
    ["Tên hiển thị", "Username", "Chat ID", "Tất cả", "Noti Tín hiệu", "Noti Trader", "Đăng ký lúc", {label: "Thao tác", cls: "col-actions"}],
    data.users.map((u) => {
      const allOn = !!(u.active && u.notify_analysis && u.notify_trader);
      const allWrap = makeUserSwitch(u, allOn, "tất cả thông báo", (val) => ({enabled: val}));
      const analysisWrap = makeUserSwitch(u, !!(u.active && u.notify_analysis), "Noti Tín hiệu", (val) => ({notify_analysis: val}));
      const traderWrap = makeUserSwitch(u, !!(u.active && u.notify_trader), "Noti Giao dịch Bot", (val) => ({notify_trader: val}));

      const delBtn = button("Xóa", async () => {
        if (!confirm(`Xóa user ${u.display_name || u.username || u.chat_id} khỏi danh sách?`)) return;
        try {
          await api("telegram/users/" + encodeURIComponent(u.chat_id), "DELETE");
          await telegramUsers(false);
        } catch (err) {
          status("users-status", err.message, true);
        }
      }, "danger");

      return [
        u.display_name || "—",
        u.username ? "@" + u.username : "—",
        u.chat_id,
        allWrap,
        analysisWrap,
        traderWrap,
        time(u.subscribed_at),
        delBtn,
      ];
    }), "Chưa có user Telegram nào đăng ký."));
}

async function telegramUsers(sync = false) {
  status("users-status", sync ? "Đang đồng bộ danh sách từ Telegram…" : "");
  try {
    const data = await api(sync ? "telegram/users/sync" : "telegram/users", sync ? "POST" : "GET");
    renderTelegramUsers(data);
    if (sync) {
      status("users-status", `Đã đồng bộ xong · Thêm mới: ${data.added} · Dừng nhận: ${data.stopped}.`);
    }
  } catch (error) {
    status("users-status", error.message, true, () => telegramUsers(sync));
  }
}

function connCard(name, info, active = false) {
  const ok = info?.status === "ok" || info?.status === "configured";
  const box = el("div", null, `conn-card${active ? " active-provider" : ""}`);
  const head = el("div", null, "conn-card-head");
  const title = el("strong", active ? `${name} (Đang dùng)` : name);
  const badgeLabel = info?.status === "ok"
    ? "Sẵn sàng"
    : info?.status === "configured"
      ? "Đã cấu hình"
      : (info?.status || "Chưa kết nối");
  const badge = el("span", badgeLabel, `badge ${ok ? "done" : "blocked"}`);
  head.append(title, badge);
  const detailText = [
    info?.base_url ? info.base_url : null,
    info?.server_time ? `Giờ sàn: ${time(info.server_time)}` : null,
    info?.latency_ms != null ? `Latency: ${dec(info.latency_ms, 0)} ms` : null,
    info?.messages != null ? `Messages: ${num(info.messages)}` : null,
    info?.detail ? info.detail : null,
  ].filter(Boolean).join(" · ") || (ok ? "Kết nối ổn định." : "Chưa kích hoạt.");
  box.append(head, el("p", detailText));
  return box;
}

async function connection() {
  const host = $("connection");
  host.textContent = "Đang kiểm tra kết nối…";
  host.classList.remove("error");
  try {
    const data = await api("system/connectivity");
    const bOk = data.binance?.status === "ok";
    const wsOk = data.live_feed?.status === "ok";
    const aiInfo = data.ai || {provider: "off", status: "disabled", model: "Deterministic Core"};
    const aiReady = aiInfo.status === "ok" || aiInfo.status === "configured";
    const aiOk = aiInfo.provider === "off" || aiReady;
    const modeLabel = (data.execution_mode || "paper").toUpperCase();
    const makePill = (label, ok) => {
      const pill = el("span", null, "conn-pill");
      pill.append(el("span", null, `dot ${ok ? "ok" : "err"}`), el("span", label));
      return pill;
    };
    host.replaceChildren(
      makePill("Binance", bOk),
      makePill("Live WS", wsOk),
      makePill(aiInfo.provider === "off" ? "AI: Tắt" : `AI: ${aiInfo.provider.toUpperCase()}`, aiOk),
      makePill(modeLabel, data.execution_mode === "paper" || data.binance_credentials_configured),
    );
    $("connection-cards").replaceChildren(
      connCard("Binance Futures API", data.binance, true),
      connCard("Binance Live WebSocket", data.live_feed, wsOk),
      connCard(`Execution (${modeLabel})`, {
        status: data.execution_mode === "paper" || data.binance_credentials_configured ? "ok" : "missing_keys",
        detail: data.execution_mode === "paper"
          ? "Chế độ Paper Trading nội bộ"
          : `Armed: ${data.live_trading_armed ? "TRUE" : "FALSE"} · API Key: ${data.binance_credentials_configured ? "Đã nạp" : "Thiếu"}`,
      }),
      (() => {
        if (aiInfo.provider === "chatgpt_web") {
          const cw = data.chatgpt_web || {};
          const cwStatus = cw.status === "ok"
            ? "ok"
            : cw.status === "needs_login"
              ? "Chưa đăng nhập"
              : "Chưa mở Desktop App";
          return connCard("AI · Tab ChatGPT tích hợp", {
            status: cwStatus,
            base_url: cw.url || "https://chatgpt.com/",
            detail: cw.detail || "Mở ứng dụng Desktop để dùng Tab ChatGPT tích hợp",
          }, cwStatus === "ok");
        }
        return connCard("AI Agent Council", {
          status: aiInfo.provider === "off" ? "ok" : aiInfo.status,
          base_url: aiInfo.base_url || null,
          detail: aiInfo.detail || (aiInfo.provider === "off"
            ? "Đang tắt (dùng thuần Deterministic Core)"
            : `Model: ${aiInfo.model || "—"}`),
        }, aiInfo.provider !== "off" && aiReady);
      })(),
    );
    $("connection-details").textContent = JSON.stringify(data, null, 2);
  } catch (error) {
    host.textContent = error.message;
    host.classList.add("error");
  }
}

async function loadLatestAnalysis(symbol) {
  const target = (symbol || $("analysis-symbol").value || "").trim().toUpperCase();
  if (!target) return;
  $("analysis-out").replaceChildren(skeletonBlock(4));
  try {
    const items = await api(`history?kind=analysis&symbol=${encodeURIComponent(target)}&limit=1`);
    if ($("analysis-symbol").value !== target) return;
    if (!items.length) {
      $("analysis-out").replaceChildren(
        el("div", `Chưa có bản phân tích nào cho ${target}. Bấm "Chạy phân tích" để tạo báo cáo đầu tiên.`, "empty-state"),
      );
      status("analysis-status", "");
      return;
    }
    const detailRec = await api("history/" + items[0].id);
    if ($("analysis-symbol").value !== target) return;
    $("analysis-out").replaceChildren(...analysisResult({...detailRec.payload, execution: detailRec.execution, id: detailRec.id}));
    status("analysis-status", `Hiển thị bản phân tích gần nhất của ${target} lúc ${time(detailRec.created_at)}.`);
  } catch (error) {
    $("analysis-out").replaceChildren();
    status("analysis-status", error.message, true, () => loadLatestAnalysis(target));
  }
}
