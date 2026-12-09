"use strict";
// System Preflight & One-Click Installer Wizard.

const PREFLIGHT_SEEN_KEY = "lca_preflight_seen_v1";

let preflightData = null;
let preflightInstalling = false;
const preflightSelected = new Set();

function preflightStatusMeta(statusKey) {
  if (statusKey === "ok" || statusKey === "done") return {label: "Sẵn sàng", badge: "done", icon: "✓", iconCls: "is-ok", rowCls: "is-ok"};
  if (statusKey === "running") return {label: "Đang cài…", badge: "running", icon: "…", iconCls: "is-warn", rowCls: "is-missing"};
  if (statusKey === "missing") return {label: "Cần cài đặt", badge: "blocked", icon: "!", iconCls: "is-warn", rowCls: "is-missing"};
  if (statusKey === "needs_action") return {label: "Cần thao tác", badge: "blocked", icon: "!", iconCls: "is-warn", rowCls: "is-missing"};
  return {label: "Lỗi", badge: "error", icon: "✕", iconCls: "is-err", rowCls: "is-error"};
}

function updatePreflightInstallButton() {
  const btn = $("pf-install-btn");
  if (!btn) return;
  const installable = (preflightData?.items || []).filter((it) => it.installable);
  if (!installable.length) {
    btn.hidden = true;
    return;
  }
  btn.hidden = false;
  const count = preflightSelected.size;
  btn.disabled = preflightInstalling || count === 0;
  btn.textContent = preflightInstalling
    ? "Đang cài đặt…"
    : count > 0
      ? `Cài đặt tất cả mục đã chọn (${count})`
      : "Chọn ít nhất 1 mục để cài";
}

function renderPreflightItems(data, jobState = null) {
  const listEl = $("pf-list");
  const badgeEl = $("pf-summary-badge");
  const enterBtn = $("pf-enter-btn");
  if (!listEl) return;

  preflightData = data;
  const jobById = new Map((jobState?.items || []).map((it) => [it.id, it]));

  if (!jobState) {
    preflightSelected.clear();
    for (const item of data.items || []) {
      if (item.installable && item.default_selected !== false) {
        preflightSelected.add(item.id);
      }
    }
  }

  const installableCount = (data.items || []).filter((it) => it.installable).length;
  const missingReqCount = (data.missing_required_ids || []).length;
  if (badgeEl) {
    if (preflightInstalling) {
      badgeEl.textContent = "Đang cài đặt…";
      badgeEl.className = "badge running";
    } else if (data.all_ready) {
      badgeEl.textContent = "Tất cả đã sẵn sàng";
      badgeEl.className = "badge done";
    } else if (installableCount > 0) {
      badgeEl.textContent = `Cần cài đặt ${installableCount} mục`;
      badgeEl.className = "badge blocked";
    } else if (missingReqCount > 0) {
      badgeEl.textContent = `Cần hoàn tất ${missingReqCount} mục`;
      badgeEl.className = "badge blocked";
    } else {
      badgeEl.textContent = "Sẵn sàng cơ bản";
      badgeEl.className = "badge done";
    }
  }

  if (enterBtn) {
    enterBtn.disabled = preflightInstalling;
    enterBtn.textContent = missingReqCount > 0 ? "Vào Cài đặt để hoàn tất →" : "Vào hệ thống →";
  }

  const rows = (data.items || []).map((item) => {
    const jobItem = jobById.get(item.id);
    const effectiveStatus = jobItem ? (jobItem.status === "pending" ? "missing" : jobItem.status) : item.status;
    const meta = preflightStatusMeta(effectiveStatus);
    const row = el("div", null, `pf-item ${meta.rowCls}`);

    const left = el("div", null, "pf-item-left");
    if (item.installable && !jobItem) {
      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.className = "pf-item-check";
      chk.checked = preflightSelected.has(item.id);
      chk.disabled = preflightInstalling;
      chk.setAttribute("aria-label", `Chọn cài đặt ${item.name}`);
      chk.addEventListener("change", () => {
        if (chk.checked) preflightSelected.add(item.id);
        else preflightSelected.delete(item.id);
        updatePreflightInstallButton();
      });
      left.append(chk);
    } else {
      const ico = el("span", meta.icon, `pf-item-icon ${meta.iconCls}`);
      ico.setAttribute("aria-hidden", "true");
      left.append(ico);
    }

    const body = el("div", null, "pf-item-body");
    const title = el("div", null, "pf-item-title");
    title.append(el("span", item.name));
    if (item.required) {
      title.append(el("span", "Bắt buộc", "badge"));
    } else {
      title.append(el("span", "Khuyến nghị", "badge"));
    }
    const detailText = jobItem?.message || item.detail || "";
    body.append(title, el("div", detailText, "pf-item-detail"));
    left.append(body);

    const right = el("div", null, "pf-item-right");
    right.append(el("span", meta.label, `badge ${meta.badge}`));
    if (item.action_route && item.status !== "ok" && !preflightInstalling) {
      const goBtn = button(item.action_label || "Thiết lập", () => {
        closePreflightScreen({markSeen: true, navigateTo: item.action_route});
      }, "secondary btn-xs");
      right.append(goBtn);
    }

    row.append(left, right);
    return row;
  });

  listEl.replaceChildren(...rows);
  updatePreflightInstallButton();
}

function setPreflightProgress(visible, pct = 0, text = "") {
  const wrap = $("pf-progress");
  const fill = $("pf-progress-fill");
  const lbl = $("pf-progress-text");
  if (!wrap) return;
  wrap.hidden = !visible;
  if (fill) fill.style.width = `${Math.max(0, Math.min(100, pct))}%`;
  if (lbl) lbl.textContent = text;
}

async function runPreflightScan() {
  const recheckBtn = $("pf-recheck");
  if (recheckBtn) recheckBtn.disabled = true;
  setPreflightProgress(true, 35, "Đang kiểm tra các thành phần cần thiết trên máy…");
  status("pf-status", "");
  try {
    const data = await api("preflight/check");
    setPreflightProgress(false);
    renderPreflightItems(data);
    if (data.all_ready) {
      status("pf-status", "Mọi thành phần đều đã sẵn sàng. Bạn có thể bấm \"Vào hệ thống\" để bắt đầu.");
    } else if (data.installable_count > 0) {
      status("pf-status", `Phát hiện ${data.installable_count} thành phần có thể cài đặt tự động (đã chọn sẵn). Bấm 1 nút bên dưới để cài đầy đủ.`);
    } else {
      status("pf-status", "Không có thành phần phần mềm nào cần cài thêm.");
    }
    return data;
  } catch (err) {
    setPreflightProgress(false);
    status("pf-status", err.message || "Không thể kiểm tra môi trường hệ thống.", true, runPreflightScan);
    return null;
  } finally {
    if (recheckBtn) recheckBtn.disabled = preflightInstalling;
  }
}

async function runPreflightInstall() {
  const ids = [...preflightSelected];
  if (!ids.length || preflightInstalling) return;

  preflightInstalling = true;
  const recheckBtn = $("pf-recheck");
  if (recheckBtn) recheckBtn.disabled = true;
  updatePreflightInstallButton();
  setPreflightProgress(true, 15, `Đang bắt đầu cài đặt ${ids.length} thành phần…`);
  status("pf-status", "Đang cài đặt các thành phần đã chọn, vui lòng không tắt ứng dụng…");
  const logWrap = $("pf-log-wrap");
  const logOut = $("pf-log-out");
  if (logWrap) logWrap.hidden = false;
  if (logOut) logOut.textContent = "Đang khởi chạy tiến trình cài đặt…\n";

  try {
    let job = await api("preflight/install", "POST", {items: ids});
    while (job && job.status === "running") {
      const doneCount = (job.items || []).filter((it) => it.status === "done" || it.status === "failed").length;
      const total = Math.max(1, (job.items || []).length);
      const pct = Math.round(15 + (doneCount / total) * 80);
      setPreflightProgress(true, pct, `Đang cài đặt (${doneCount}/${total})…`);
      if (logOut && Array.isArray(job.logs)) logOut.textContent = job.logs.join("\n");
      if (preflightData) renderPreflightItems(preflightData, job);
      await new Promise((resolve) => setTimeout(resolve, 600));
      job = await api("preflight/install/" + encodeURIComponent(job.id));
    }

    if (logOut && Array.isArray(job?.logs)) logOut.textContent = job.logs.join("\n");
    setPreflightProgress(true, 100, job?.status === "completed" ? "Cài đặt hoàn tất!" : "Cài đặt kết thúc có lỗi.");
    preflightInstalling = false;

    if (job?.recheck) {
      renderPreflightItems(job.recheck);
    } else {
      await runPreflightScan();
    }

    if (job?.status === "completed") {
      status("pf-status", "Đã cài đặt đầy đủ các thành phần đã chọn và kiểm tra lại thành công.");
    } else {
      status("pf-status", "Một số thành phần cài đặt chưa thành công — xem chi tiết trong Nhật ký cài đặt bên trên.", true);
    }
    if (typeof connection === "function") connection();
  } catch (err) {
    preflightInstalling = false;
    setPreflightProgress(false);
    status("pf-status", err.message || "Cài đặt thất bại.", true);
  } finally {
    preflightInstalling = false;
    if (recheckBtn) recheckBtn.disabled = false;
    updatePreflightInstallButton();
    if ($("pf-enter-btn")) $("pf-enter-btn").disabled = false;
  }
}

function openPreflightScreen({autoRun = true} = {}) {
  const screen = $("preflight-screen");
  if (!screen) return;
  screen.hidden = false;
  if (autoRun) runPreflightScan();
}

function closePreflightScreen({markSeen = true, navigateTo = null} = {}) {
  const screen = $("preflight-screen");
  if (screen) screen.hidden = true;
  if (markSeen) {
    try {
      localStorage.setItem(PREFLIGHT_SEEN_KEY, "1");
    } catch {}
  }
  if (navigateTo) {
    location.hash = navigateTo;
  }
  if (typeof connection === "function") connection();
  if (typeof loadTrader === "function") loadTrader();
}

function bindPreflightControls() {
  const screen = $("preflight-screen");
  if (screen && !screen.dataset.bound) {
    screen.dataset.bound = "1";
    $("pf-recheck")?.addEventListener("click", () => runPreflightScan());
    $("pf-install-btn")?.addEventListener("click", () => runPreflightInstall());
    $("pf-enter-btn")?.addEventListener("click", () => {
      const missingReq = (preflightData?.missing_required_ids || []).length > 0;
      closePreflightScreen({markSeen: true, navigateTo: missingReq ? "#settings" : null});
    });
  }
  const openBtn = $("open-preflight-btn");
  if (openBtn && !openBtn.dataset.bound) {
    openBtn.dataset.bound = "1";
    openBtn.addEventListener("click", () => openPreflightScreen({autoRun: true}));
  }
}

async function initPreflightOnStartup(sysInfo) {
  bindPreflightControls();
  if (sysInfo?.remote_readonly) return;
  let seen = false;
  try {
    seen = localStorage.getItem(PREFLIGHT_SEEN_KEY) === "1";
  } catch {}

  try {
    const data = await api("preflight/check");
    const shouldShow = !seen || data.installable_count > 0 || !data.required_ready;
    if (shouldShow) {
      openPreflightScreen({autoRun: false});
      renderPreflightItems(data);
      if (data.all_ready) {
        status("pf-status", "Tất cả thành phần đã sẵn sàng. Bấm \"Vào hệ thống\" để tiếp tục.");
      } else if (data.installable_count > 0) {
        status("pf-status", `Có ${data.installable_count} thành phần chưa cài đặt (đã chọn sẵn). Bấm 1 nút bên dưới để cài đầy đủ.`);
      }
    }
  } catch {
    // Ignore startup preflight error so the dashboard stays reachable.
  }
}

document.addEventListener("DOMContentLoaded", bindPreflightControls);
