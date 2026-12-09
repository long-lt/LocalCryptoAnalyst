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

function renderBinanceDemoStatus(data) {
  const badge = $("binance-demo-badge");
  const summary = $("binance-demo-summary");
  const keyInput = $("binance-demo-key");
  const secretInput = $("binance-demo-secret");
  const keyHint = $("binance-demo-key-hint");
  const enabledChk = $("binance-demo-enabled");
  const allowChk = $("binance-demo-allow-entries");
  const clearBtn = $("binance-demo-clear");
  if (!badge || !summary) return;

  const configured = Boolean(data?.credentials_configured);
  const demoActive = Boolean(data?.demo_active);
  const entriesOn = Boolean(data?.entries_enabled);
  const wallet = data?.wallet;

  if (configured && demoActive && entriesOn) {
    badge.textContent = "ĐÃ KẾT NỐI BINANCE DEMO";
    badge.className = "badge done";
  } else if (configured && demoActive) {
    badge.textContent = "DEMO · CHỈ ĐỌC / CHẶN MỞ LỆNH";
    badge.className = "badge blocked";
  } else {
    badge.textContent = "CHƯA CẤU HÌNH API KEY DEMO";
    badge.className = "badge error";
  }

  const walletTxt = wallet?.wallet != null ? `${dec(wallet.wallet, 2)} USDT` : (configured ? "Chờ đối soát" : "Chưa kết nối");
  const availTxt = wallet?.available != null ? `${dec(wallet.available, 2)} USDT` : "—";
  const keyTxt = configured ? (data.api_key_masked || "Đã nạp") : "Chưa có";
  const entryTxt = entriesOn ? "ĐANG BẬT" : "ĐANG TẮT";

  summary.replaceChildren(...[
    ["Số dư ví Demo", walletTxt, wallet?.wallet != null ? "positive" : ""],
    ["USDT khả dụng", availTxt, ""],
    ["API Key Demo", keyTxt, configured ? "positive" : "negative"],
    ["Đặt lệnh mới Demo", entryTxt, entriesOn ? "positive" : "warn"],
  ].map(([label, value, cls]) => {
    const box = el("div", null, "metric");
    box.append(el("span", label), el("strong", String(value), cls || ""));
    return box;
  }));

  if (keyInput) {
    keyInput.placeholder = configured
      ? `Đang dùng: ${data.api_key_masked || "Đã lưu"} (để trống để giữ nguyên)`
      : "Nhập Binance Futures Demo API Key";
  }
  if (secretInput) {
    secretInput.placeholder = configured
      ? "Để trống để giữ nguyên API Secret đã lưu"
      : "Nhập Binance Futures Demo API Secret";
  }
  if (keyHint) {
    keyHint.textContent = configured
      ? `Đã lưu API Key (${data.api_key_masked || "••••"}). Chỉ cần nhập mới nếu bạn muốn thay đổi tài khoản Demo.`
      : "Chưa có API Key Demo. Nhập API Key & Secret từ demo.binance.com rồi bấm Kiểm tra hoặc Lưu & Kết nối Demo.";
  }
  if (enabledChk) enabledChk.checked = demoActive;
  if (allowChk) allowChk.checked = Boolean(data?.allow_testnet_entries);
  if (clearBtn) clearBtn.hidden = !configured;
}

function renderBinanceDemoCheckResult(result) {
  const box = $("binance-demo-test-result");
  if (!box) return;
  if (!result) {
    box.hidden = true;
    box.replaceChildren();
    return;
  }
  const ok = Boolean(result.ok) && result.one_way_ok !== false;
  box.hidden = false;
  box.className = `demo-check-box ${ok ? "is-ok" : "is-warn"}`;
  const lines = [
    `Kết nối Binance Demo thành công (${result.base_url || "https://demo-fapi.binance.com"}) · Lệch đồng hồ: ${dec(result.clock_offset_ms || 0, 0)} ms`,
    `Ví USDT: ${dec(result.wallet_usdt, 2)} USDT · Khả dụng: ${dec(result.available_usdt, 2)} USDT`,
    `Chế độ vị thế: ${result.position_mode === "ONE_WAY" ? "One-way Mode (Hợp lệ)" : "Hedge Mode (Cần đổi sang One-way Mode)"} · Vị thế đang mở trên sàn: ${num(result.open_exchange_positions || 0)}`,
  ];
  const nodes = lines.map((line) => el("div", line));
  if (result.warning) {
    nodes.push(el("div", `Cảnh báo: ${result.warning}`, "warn"));
  }
  box.replaceChildren(...nodes);
}

async function loadBinanceDemo() {
  try {
    const data = await api("binance/demo");
    renderBinanceDemoStatus(data);
  } catch (error) {
    status("binance-demo-status", error.message, true, loadBinanceDemo);
  }
}

function bindBinanceDemoControls() {
  const form = $("binance-demo-form");
  if (!form || form.dataset.bound) return;
  form.dataset.bound = "1";

  const toggleBtn = $("binance-demo-toggle-secret");
  const secretInput = $("binance-demo-secret");
  if (toggleBtn && secretInput) {
    toggleBtn.addEventListener("click", () => {
      const showing = secretInput.type === "text";
      secretInput.type = showing ? "password" : "text";
      toggleBtn.textContent = showing ? "Hiện" : "Ẩn";
    });
  }

  const testBtn = $("binance-demo-test");
  if (testBtn) {
    testBtn.addEventListener("click", async () => {
      const apiKey = String($("binance-demo-key")?.value || "").trim();
      const apiSecret = String($("binance-demo-secret")?.value || "").trim();
      testBtn.disabled = true;
      const prev = testBtn.textContent;
      testBtn.textContent = "Đang kiểm tra…";
      status("binance-demo-status", "Đang kết nối thật tới Binance Demo API (demo-fapi.binance.com)…");
      renderBinanceDemoCheckResult(null);
      try {
        const res = await api("binance/demo/test", "POST", {
          api_key: apiKey || null,
          api_secret: apiSecret || null,
        });
        renderBinanceDemoCheckResult(res);
        status(
          "binance-demo-status",
          res.one_way_ok
            ? `Xác thực thành công · Ví Demo: ${dec(res.wallet_usdt, 2)} USDT (khả dụng ${dec(res.available_usdt, 2)} USDT).`
            : "Kết nối thành công nhưng cần chuyển tài khoản Demo sang One-way Mode.",
          !res.one_way_ok,
        );
      } catch (err) {
        renderBinanceDemoCheckResult(null);
        status("binance-demo-status", err.message, true);
      } finally {
        testBtn.disabled = false;
        testBtn.textContent = prev;
      }
    });
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const saveBtn = $("binance-demo-save");
    const apiKey = String($("binance-demo-key")?.value || "").trim();
    const apiSecret = String($("binance-demo-secret")?.value || "").trim();
    const enabled = Boolean($("binance-demo-enabled")?.checked);
    const allowEntries = Boolean($("binance-demo-allow-entries")?.checked);

    if (saveBtn) {
      saveBtn.disabled = true;
      saveBtn.textContent = "Đang xác minh & lưu…";
    }
    status("binance-demo-status", "Đang xác minh API Key trên Binance Demo và kích hoạt…");
    try {
      const res = await api("binance/demo", "PUT", {
        api_key: apiKey || null,
        api_secret: apiSecret || null,
        enabled,
        allow_entries: allowEntries,
        verify: enabled,
        clear_credentials: false,
      });
      if ($("binance-demo-key")) $("binance-demo-key").value = "";
      if ($("binance-demo-secret")) {
        $("binance-demo-secret").value = "";
        $("binance-demo-secret").type = "password";
        if (toggleBtn) toggleBtn.textContent = "Hiện";
      }
      renderBinanceDemoStatus(res);
      if (res.check) renderBinanceDemoCheckResult(res.check);
      connection();
      if (typeof loadTrader === "function") loadTrader();
      status(
        "binance-demo-status",
        res.credentials_configured
          ? `Đã lưu & kết nối Binance Demo thành công${res.wallet?.wallet != null ? ` · Số dư ví: ${dec(res.wallet.wallet, 2)} USDT` : ""}.`
          : "Đã cập nhật cấu hình Binance Demo.",
      );
    } catch (err) {
      status("binance-demo-status", err.message, true);
    } finally {
      if (saveBtn) {
        saveBtn.disabled = false;
        saveBtn.textContent = "Lưu & Kết nối Demo";
      }
    }
  });

  const clearBtn = $("binance-demo-clear");
  if (clearBtn) {
    clearBtn.addEventListener("click", async () => {
      const ok = await showTraderConfirmDialog({
        title: "Xóa API Key Binance Demo?",
        lines: ["Hệ thống sẽ xóa API Key & Secret khỏi .env và ngắt kết nối giao dịch Binance Demo."],
        confirmLabel: "Xóa API Key",
        confirmCls: "danger",
      });
      if (!ok) return;
      clearBtn.disabled = true;
      status("binance-demo-status", "Đang xóa API Key Binance Demo…");
      try {
        const res = await api("binance/demo", "PUT", {
          enabled: false,
          allow_entries: false,
          verify: false,
          clear_credentials: true,
        });
        renderBinanceDemoStatus(res);
        renderBinanceDemoCheckResult(null);
        connection();
        if (typeof loadTrader === "function") loadTrader();
        status("binance-demo-status", "Đã xóa API Key Binance Demo.");
      } catch (err) {
        status("binance-demo-status", err.message, true);
      } finally {
        clearBtn.disabled = false;
      }
    });
  }
}

document.addEventListener("DOMContentLoaded", bindBinanceDemoControls);

async function settings() {
  bindBinanceDemoControls();
  try {
    fillSettings(await api("settings"));
    status("settings-status", "");
  } catch (error) {
    status("settings-status", error.message, true, settings);
  }
  loadBinanceDemo();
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
        const ok = await showTraderConfirmDialog({
          title: "Xóa người nhận Telegram?",
          lines: [`Xóa user ${u.display_name || u.username || u.chat_id} khỏi danh sách nhận thông báo?`],
          confirmLabel: "Xóa user",
          confirmCls: "danger",
        });
        if (!ok) return;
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
    const modeKey = String(data.execution_mode || "paper").toLowerCase();
    const modeLabel = modeKey.toUpperCase();
    document.documentElement.dataset.execMode = modeKey;
    const makePill = (label, ok, extraCls = "") => {
      const pill = el("span", null, `conn-pill ${extraCls}`.trim());
      pill.append(el("span", null, `dot ${ok ? "ok" : "err"}`), el("span", label));
      return pill;
    };
    const modeToneCls = modeKey === "live"
      ? "conn-pill-mode is-live"
      : modeKey === "testnet"
        ? "conn-pill-mode is-testnet"
        : "conn-pill-mode is-paper";
    const remoteReadonly = Boolean(data.remote_readonly);
    document.documentElement.dataset.remoteReadonly = remoteReadonly ? "true" : "false";
    const pills = [
      makePill("Binance", bOk),
      makePill("Live WS", wsOk),
      makePill(aiInfo.provider === "off" ? "AI: Tắt" : `AI: ${aiInfo.provider.toUpperCase()}`, aiOk),
      makePill(modeLabel, modeKey === "paper" || data.binance_credentials_configured, modeToneCls),
    ];
    if (remoteReadonly) {
      pills.push(makePill("XEM TỪ XA · READ-ONLY", true, "conn-pill-mode is-paper"));
    }
    host.replaceChildren(...pills);
    const asideBinDot = $("aside-binance-dot");
    const asideBinLbl = $("aside-binance-label");
    if (asideBinDot && asideBinLbl) {
      asideBinDot.className = `dot ${bOk && wsOk ? "ok" : bOk ? "warn" : "err"}`;
      asideBinLbl.textContent = bOk && wsOk
        ? "Binance: Connected"
        : bOk
          ? "Binance: Connecting WS"
          : "Binance: Error";
    }
    $("connection-cards").replaceChildren(
      connCard("Binance Futures API", data.binance, true),
      connCard("Binance Live WebSocket", data.live_feed, wsOk),
      connCard(`Execution (${modeLabel})`, {
        status: data.execution_mode === "paper" || data.binance_credentials_configured ? "ok" : "missing_keys",
        detail: data.execution_mode === "paper"
          ? "Chế độ Paper Trading nội bộ"
          : data.execution_mode === "testnet"
            ? `Mở lệnh Demo: ${data.allow_testnet_entries ? "BẬT" : "TẮT"} · API Key: ${data.binance_credentials_configured ? `Đã nạp (${data.binance_demo_api_key_masked || "••••"})` : "Thiếu (nhập ở mục Kết nối Binance Demo)"}`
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
      (() => {
        const rem = data.remote || {};
        const remStatus = rem.status || "inactive";
        const card = connCard("Xem từ xa (Cloudflare Tunnel)", {
          status: remStatus === "ok" ? "ok" : remStatus === "local_only" ? "configured" : remStatus,
          base_url: rem.public_url || rem.local_url || null,
          detail: [
            rem.readonly ? "Chế độ Read-Only" : null,
            rem.auth_required ? "Có mật khẩu truy cập" : null,
            rem.detail || null,
          ].filter(Boolean).join(" · "),
        }, remStatus === "ok");
        if (rem.public_url) {
          const actions = el("div", null, "remote-link-actions");
          const openLink = el("a", "Mở link Cloudflare ↗", "btn-link compact");
          openLink.href = rem.public_url;
          openLink.target = "_blank";
          openLink.rel = "noopener noreferrer";
          const copyBtn = button("Copy link", async () => {
            try {
              await navigator.clipboard.writeText(rem.public_url);
              copyBtn.textContent = "Đã copy!";
              setTimeout(() => { copyBtn.textContent = "Copy link"; }, 1800);
            } catch {
              copyBtn.textContent = "Copy lỗi";
            }
          }, "secondary btn-xs");
          actions.append(openLink, copyBtn);
          card.append(actions);
        }
        return card;
      })(),
    );
    $("connection-details").textContent = JSON.stringify(data, null, 2);
  } catch (error) {
    host.textContent = error.message;
    host.classList.add("error");
    const asideBinDot = $("aside-binance-dot");
    const asideBinLbl = $("aside-binance-label");
    if (asideBinDot && asideBinLbl) {
      asideBinDot.className = "dot err";
      asideBinLbl.textContent = "Binance: Disconnected";
    }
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
