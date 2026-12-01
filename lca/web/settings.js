"use strict";
// Settings, Telegram subscribers, Ollama/Agy model scanner and connectivity.

let savedModels = {};
function fillSettings(data) {
  savedModels = data;
  for (const field of $("settings-form").elements) {
    if (!field.name) continue;
    if (field.type === "checkbox") field.checked = data[field.name];
    else field.value = data[field.name];
  }
  scanModels(true);
  $("telegram-config").textContent = data.telegram_configured
    ? "Telegram đã cấu hình sẵn sàng."
    : "Thêm bot token và chat ID trong tệp .env rồi khởi động lại.";
}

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
    ["Nhận Phân tích AI", `${analysisActive}/${data.total}`, analysisActive > 0 ? "positive" : ""],
    ["Nhận Giao dịch Trader", `${traderActive}/${data.total}`, traderActive > 0 ? "positive" : ""],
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
    ["Tên hiển thị", "Username", "Chat ID", "Tất cả", "Noti Phân tích", "Noti Trader", "Đăng ký lúc", {label: "Thao tác", cls: "col-actions"}],
    data.users.map((u) => {
      const allOn = !!(u.active && u.notify_analysis && u.notify_trader);
      const allWrap = makeUserSwitch(u, allOn, "tất cả thông báo", (val) => ({enabled: val}));
      const analysisWrap = makeUserSwitch(u, !!(u.active && u.notify_analysis), "Noti Phân tích AI", (val) => ({notify_analysis: val}));
      const traderWrap = makeUserSwitch(u, !!(u.active && u.notify_trader), "Noti Giao dịch Trader", (val) => ({notify_trader: val}));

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
  const ok = info?.status === "ok";
  const box = el("div", null, `conn-card${active ? " active-provider" : ""}`);
  const head = el("div", null, "conn-card-head");
  const title = el("strong", active ? `${name} (Đang dùng)` : name);
  const badge = el("span", ok ? "Sẵn sàng" : (info?.status || "Lỗi"), `badge ${ok ? "done" : "error"}`);
  head.append(title, badge);
  const detailText = [
    info?.version ? `v${info.version}` : null,
    info?.path ? info.path : null,
    info?.model ? `Model: ${info.model}` : null,
    info?.url ? info.url : null,
    info?.server_time ? `Giờ máy chủ: ${time(info.server_time)}` : null,
    info?.detail ? info.detail : null,
    info?.error ? `Lỗi: ${info.error}` : null,
  ].filter(Boolean).join(" · ") || (ok ? "Kết nối ổn định." : "Không thể kết nối.");
  box.append(head, el("p", detailText));
  if (!ok && name.includes("Ollama")) {
    box.append(el("p", "Gợi ý: chạy lệnh `ollama serve` trong Terminal rồi bấm Kiểm tra lại.", "field-hint"));
  }
  return box;
}

let inventoryVersion = 0;
let testVersion = 0;

async function scanModels(useSaved = false) {
  const version = ++inventoryVersion;
  ++testVersion;
  const form = $("settings-form").elements;
  const provider = form.ai_provider.value;
  const local = provider === "ollama";
  for (const field of form) {
    if (/^(ollama_|agy_)/.test(field.name)) {
      field.disabled = !field.name.startsWith(provider + "_");
      field.closest("label").hidden = field.disabled;
    }
  }
  const select = form[provider + "_model"];
  const preferred = (!useSaved && select.value) || savedModels[select.name];
  const test = $("test-local-model");
  test.hidden = false;
  test.disabled = true;
  const suggestions = $("local-recommendations");
  suggestions.replaceChildren();
  status("model-test-status", "");
  const saved = savedModels[select.name];
  const preserveSaved = provider === savedModels.ai_provider && !!saved;
  select.required = !preserveSaved;
  select.replaceChildren(new Option(preserveSaved ? "Giữ cấu hình hiện tại (" + saved + ")" : "Chọn model", ""));
  status("model-scan-status", local ? "Đang quét máy, Ollama và Registry…" : "Đang đọc danh sách từ Agy CLI…");
  try {
    if (!local && form.agy_bin.value !== savedModels.agy_bin) {
      status("model-scan-status", "Lưu đường dẫn Agy mới để quét danh sách từ CLI đó.");
      select.required = false;
      return;
    }
    const data = await api(local ? "system/local-models?url=" + encodeURIComponent(form.ollama_url.value)
                                 : "system/agy-models");
    if (version !== inventoryVersion) return;
    const detailMap = new Map((data.installed_details || []).map(item => [item.model, item]));
    const fitBadge = fit => fit === "fit_gpu" ? "Chạy tốt trên GPU" : (fit === "slow" ? "Chạy được (có thể tràn CPU)" : "Thiếu bộ nhớ");
    const models = local
      ? data.models.map(id => {
          const d = detailMap.get(id);
          if (d && d.status === "ok") {
            const meta = [d.parameter_size, d.quantization, d.need_gib ? `cần ~${d.need_gib} GiB` : null, fitBadge(d.fit)].filter(Boolean).join(" · ");
            return {id, label: `${id} (${meta})`};
          }
          return {id, label: id};
        })
      : data.models;
    for (const model of models) select.add(new Option(model.label, model.id));
    if (models.some(model => model.id === preferred)) select.value = preferred;
    test.disabled = !select.value;
    if (local) {
      const h = data.hardware;
      const gpuInfo = h.gpu && h.gpu.budget_gib
        ? `GPU/Unified budget ~${h.gpu.budget_gib} GiB (${h.gpu.source})`
        : "CPU-only";
      status("model-scan-status", [h.os, h.cpu, h.ram_gib + " GiB RAM (" + h.available_gib +
        " GiB khả dụng)", gpuInfo, h.disk_gib + " GiB đĩa trống", data.error || (models.length + " model đã cài")].join(" · "), !!data.error);
      suggestions.append(el("strong", "Gợi ý tải từ Ollama Registry theo cấu hình máy (context 8k)"));
      if (data.error) suggestions.append(el("p", "Chưa xác định được model nào đã cài. Khởi động Ollama (`ollama serve`) rồi quét lại."));
      if (h.available_gib < 4) suggestions.append(el("p", "Máy đang ít RAM khả dụng. Đóng bớt ứng dụng trước khi thử model."));
      for (const item of data.recommendations) {
        const meta = [
          `tải ${item.download_gb} GB`,
          item.parameter_size,
          item.quantization,
          `ước tính ~${item.need_gib} GiB RAM/VRAM (KV ~${item.kv_gib} GiB)`,
          fitBadge(item.fit),
        ].filter(Boolean).join(" · ");
        const row = el("p", `${item.model} · ${meta} · `);
        row.append(el("code", "ollama pull " + item.model));
        suggestions.append(row);
      }
      suggestions.append(el("p", data.recommendations.length
        ? "Chạy lệnh tải trong Terminal, sau đó bấm Quét lại để thử model."
        : "Chưa có model mới phù hợp hoặc không kết nối được Ollama Registry."));
    } else {
      status("model-scan-status", models.length ? models.length + " lựa chọn từ Agy CLI (chạy trong --sandbox)." : "Agy chưa trả về model nào.");
    }
  } catch (error) {
    if (version === inventoryVersion) status("model-scan-status", error.message, true);
  }
}

async function testLocalModel() {
  const generation = ++testVersion;
  const form = $("settings-form").elements;
  const provider = form.ai_provider.value;
  const local = provider === "ollama";
  const model = form[provider + "_model"].value;
  $("test-local-model").disabled = true;
  status("model-test-status", "Đang thử " + model + " (" + (local ? "Ollama" : "Agy CLI") + ") với dữ liệu mẫu đã cũ…");
  try {
    const endpoint = local
      ? "system/test-local-model?" + new URLSearchParams({model, url: form.ollama_url.value})
      : "system/test-agy-model?" + new URLSearchParams({model, effort: form.agy_effort.value});
    const data = await api(endpoint, "POST");
    if (generation === testVersion) status("model-test-status", model + " · " + data.seconds + " giây · " +
      (data.passed ? "Đạt bài thử NO TRADE." : "Chưa đạt bài thử NO TRADE."), !data.passed);
  } catch (error) {
    if (generation === testVersion) status("model-test-status", error.message, true);
  } finally {
    if (generation === testVersion) $("test-local-model").disabled = false;
  }
}

async function connection() {
  const host = $("connection");
  host.textContent = "Đang kiểm tra kết nối…";
  host.classList.remove("error");
  try {
    const data = await api("system/connectivity");
    const bOk = data.binance?.status === "ok";
    const oOk = data.ollama?.status === "ok";
    const aOk = data.agy?.status === "ok";
    const activeProvider = data.active_provider || "ollama";
    const makePill = (label, ok) => {
      const pill = el("span", null, "conn-pill");
      pill.append(el("span", null, `dot ${ok ? "ok" : "err"}`), el("span", label));
      return pill;
    };
    host.replaceChildren(
      makePill("Binance", bOk),
      activeProvider === "agy" ? makePill("Agy CLI", aOk) : makePill("Ollama", oOk),
    );
    $("connection-cards").replaceChildren(
      connCard("Binance Futures API", data.binance),
      connCard("Ollama Local LLM", data.ollama, activeProvider === "ollama"),
      connCard("Agy CLI", data.agy, activeProvider === "agy"),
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
    $("analysis-out").replaceChildren(...analysisResult({...detailRec.payload, execution: detailRec.execution, turns: detailRec.turns, id: detailRec.id}));
    status("analysis-status", `Hiển thị bản phân tích gần nhất của ${target} lúc ${time(detailRec.created_at)}.`);
  } catch (error) {
    $("analysis-out").replaceChildren();
    status("analysis-status", error.message, true, () => loadLatestAnalysis(target));
  }
}

