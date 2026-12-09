"""Native Desktop Cockpit with an integrated persistent ChatGPT tab and per-symbol auto-pipeline bridge (no Playwright)."""
from __future__ import annotations

import argparse
from collections.abc import Mapping
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import threading
import time
from urllib.parse import urlsplit
import urllib.request

import httpx

from .chatgpt_auto import detect_human_gate, is_chatgpt_origin
from .chatgpt_web import CHATGPT_WEB_URL, validate_chatgpt_url
from .config import Settings
from .store import Store

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
BRIDGE_INFO_FILENAME = ".desktop_chatgpt_bridge.json"

_SESSION_LIMIT_PHRASES = (
    "maximum length for this conversation",
    "reached the maximum length",
    "conversation is too long",
    "message you submitted was too long",
    "start a new chat to continue",
    "đạt đến độ dài tối đa",
    "cuộc trò chuyện này đã đạt",
    "cuộc trò chuyện quá dài",
)

_JS_FILL_AND_SEND = r"""
(() => {
  const text = %PROMPT_JSON%;
  const autoSend = %AUTO_SEND%;
  const selectors = [
    '#prompt-textarea',
    'div[contenteditable="true"][role="textbox"]',
    'textarea[placeholder*="ChatGPT"]',
    'div[contenteditable="true"]'
  ];
  let el = null;
  for (const sel of selectors) {
    const found = document.querySelector(sel);
    if (found) {
      el = found;
      break;
    }
  }
  if (!el) return JSON.stringify({ ok: false, reason: 'no_composer' });
  el.focus();
  if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')?.set;
    if (setter) setter.call(el, text);
    else el.value = text;
    el.dispatchEvent(new Event('input', { bubbles: true }));
  } else {
    el.textContent = text;
    el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: text }));
  }
  if (!autoSend) return JSON.stringify({ ok: true, sent: false });
  const tryClickSend = () => {
    for (const sel of ['button[data-testid="send-button"]', 'button[aria-label="Send prompt"]', 'button[aria-label*="Send"]', 'button[type="submit"]']) {
      const btn = document.querySelector(sel);
      if (btn && !btn.disabled) {
        btn.click();
        return true;
      }
    }
    return false;
  };
  if (tryClickSend()) return JSON.stringify({ ok: true, sent: true });
  setTimeout(() => {
    if (!tryClickSend()) {
      el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }));
    }
  }, 300);
  return JSON.stringify({ ok: true, sent: true });
})()
"""

_JS_READ_ASSISTANT_STATE = r"""
(() => {
  const selectors = [
    '[data-message-author-role="assistant"] .markdown',
    '[data-message-author-role="assistant"]',
    '[data-message-role="assistant"]',
    '[data-assistant-markdown]',
    '[data-assistant-markdown-root]',
    'ol[data-conversation-transcript] > li:not([data-message-role="user"])',
    'article[data-testid^="conversation-turn-"]:nth-of-type(even)',
    'article'
  ];
  let count = 0;
  let lastText = '';
  let matched = '';
  for (const sel of selectors) {
    const nodes = document.querySelectorAll(sel);
    if (nodes.length > 0) {
      count = nodes.length;
      const last = nodes[nodes.length - 1];
      const txt = (last.innerText || last.textContent || '').trim();
      if (txt) {
        lastText = txt;
        matched = sel;
        break;
      }
    }
  }
  if (!lastText) {
    const conv = document.querySelector('[aria-label="Conversation"]') || document.querySelector('main');
    if (conv) {
      const clone = conv.cloneNode(true);
      clone.querySelectorAll('form, nav, aside, button, script, style').forEach((n) => n.remove());
      const raw = (clone.innerText || clone.textContent || '').trim();
      if (raw) {
        const marker = 'ChatGPT said:';
        const idx = raw.lastIndexOf(marker);
        if (idx >= 0) {
          lastText = raw.slice(idx + marker.length).trim();
          count = raw.split(marker).length - 1;
          matched = 'conversation:marker';
        } else {
          // Fallback: take the last JSON object or trailing reply block after the user prompt.
          const jStart = raw.lastIndexOf('{"analyst"');
          if (jStart >= 0) {
            lastText = raw.slice(jStart).trim();
            count = 1;
            matched = 'conversation:json';
          } else if (raw.length > 0) {
            lastText = raw;
            count = 1;
            matched = 'conversation:text';
          }
        }
      }
    }
  }
  const generating = Boolean(
    document.querySelector('button[data-testid="stop-button"], button[aria-label="Stop streaming"], [data-message-author-role="assistant"] [aria-busy="true"], [data-assistant-markdown] [aria-busy="true"], ol[data-conversation-transcript] [aria-busy="true"]')
  );
  const bodyText = (document.body?.innerText || '').slice(0, 3000);
  const hasComposer = Boolean(
    document.querySelector('#prompt-textarea, div[contenteditable="true"][role="textbox"], textarea[placeholder*="ChatGPT"], div[contenteditable="true"]')
  );
  return JSON.stringify({
    href: String(window.location.href || ''),
    count,
    lastText,
    matched,
    generating,
    hasComposer,
    bodyText,
  });
})()
"""

_JS_TAB_STATUS = r"""
(() => {
  const href = String(window.location.href || '');
  const hasComposer = Boolean(
    document.querySelector('#prompt-textarea, div[contenteditable="true"][role="textbox"], textarea[placeholder*="ChatGPT"], div[contenteditable="true"]')
  );
  const bodyText = (document.body?.innerText || '').slice(0, 3000);
  const low = bodyText.toLowerCase();
  const needsLogin = href.includes('/auth/login') || low.includes('log in or sign up') || low.includes('sign up to continue');
  return JSON.stringify({ href, hasComposer, needsLogin, bodyText });
})()
"""

_JS_FIND_PROJECT_IN_SIDEBAR = r"""
(() => {
  const target = (%PROJECT_NAME_JSON% || '').trim().toLowerCase();
  const href = String(window.location.href || '');
  let clickedSidebar = false;
  const nav = document.querySelector('nav');
  if (!nav || nav.offsetWidth < 40) {
    const openBtn = Array.from(document.querySelectorAll('button')).find((b) => {
      const lbl = ((b.getAttribute('aria-label') || '') + ' ' + (b.innerText || '')).toLowerCase();
      return lbl.includes('open sidebar') || lbl.includes('show sidebar') || lbl.includes('mở thanh bên');
    });
    if (openBtn) {
      openBtn.click();
      clickedSidebar = true;
    }
  }
  const links = Array.from(document.querySelectorAll('a[href*="/g/g-p-"]'));
  for (const a of links) {
    const txt = (a.innerText || a.textContent || a.getAttribute('aria-label') || '').trim();
    if (txt && txt.toLowerCase() === target) {
      return JSON.stringify({ found: true, href: String(a.href || ''), text: txt, clickedSidebar, currentHref: href });
    }
  }
  const addBtn = Array.from(document.querySelectorAll('button')).find((b) => {
    const lbl = ((b.getAttribute('aria-label') || '') + ' ' + (b.innerText || '')).trim().toLowerCase();
    return lbl === 'add new project' || lbl === 'new project' || lbl.includes('add new project') || lbl.includes('dự án mới') || lbl.includes('tạo dự án mới');
  });
  return JSON.stringify({ found: false, hasAddButton: Boolean(addBtn), clickedSidebar, currentHref: href });
})()
"""

_JS_CLICK_ADD_PROJECT = r"""
(() => {
  const findAdd = () => Array.from(document.querySelectorAll('button')).find((b) => {
    const lbl = ((b.getAttribute('aria-label') || '') + ' ' + (b.innerText || '')).trim().toLowerCase();
    return lbl === 'add new project' || lbl === 'new project' || lbl.includes('add new project') || lbl.includes('dự án mới') || lbl.includes('tạo dự án mới');
  });
  let btn = findAdd();
  if (!btn) {
    const projToggle = Array.from(document.querySelectorAll('button')).find((b) => {
      const lbl = ((b.getAttribute('aria-label') || '') + ' ' + (b.innerText || '')).trim().toLowerCase();
      return lbl === 'projects' || lbl === 'dự án';
    });
    if (projToggle) {
      projToggle.click();
      btn = findAdd();
    }
  }
  if (!btn) {
    return JSON.stringify({ ok: false, reason: 'add_project_button_not_found' });
  }
  btn.click();
  return JSON.stringify({ ok: true });
})()
"""

_JS_FILL_PROJECT_NAME = r"""
(() => {
  const name = (%PROJECT_NAME_JSON% || '').trim();
  if (!name) return JSON.stringify({ ok: false, reason: 'empty_name' });
  const dialog = document.querySelector('[role="dialog"]') || document;
  const input =
    dialog.querySelector('#chatgpt-project-name') ||
    document.querySelector('#chatgpt-project-name') ||
    dialog.querySelector('input[type="text"], input:not([type])');
  if (!input) {
    return JSON.stringify({ ok: false, reason: 'project_name_input_not_found' });
  }
  input.focus();
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
  if (setter) {
    setter.call(input, name);
  } else {
    input.value = name;
  }
  input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: name }));
  input.dispatchEvent(new Event('change', { bubbles: true }));
  return JSON.stringify({ ok: true, value: input.value });
})()
"""

_JS_CLICK_CREATE_PROJECT_SUBMIT = r"""
(() => {
  const dlg = document.querySelector('[role="dialog"]');
  if (!dlg) {
    return JSON.stringify({ ok: true, dialogClosed: true });
  }
  const buttons = Array.from(dlg.querySelectorAll('button'));
  const submitBtn = buttons.find((b) => {
    const lbl = ((b.getAttribute('aria-label') || '') + ' ' + (b.innerText || '')).trim().toLowerCase();
    return lbl === 'create project' || lbl.includes('create project') || lbl === 'tạo dự án' || lbl.includes('tạo dự án') || b.type === 'submit';
  });
  if (!submitBtn) {
    return JSON.stringify({ ok: false, reason: 'create_project_button_not_found' });
  }
  if (submitBtn.disabled || submitBtn.getAttribute('aria-disabled') === 'true') {
    return JSON.stringify({ ok: false, reason: 'create_project_button_disabled' });
  }
  const form = submitBtn.closest('form') || dlg.querySelector('form');
  submitBtn.focus();
  submitBtn.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
  submitBtn.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
  submitBtn.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
  submitBtn.click();
  if (form && typeof form.requestSubmit === 'function') {
    try { form.requestSubmit(submitBtn); } catch (_) {}
  }
  return JSON.stringify({ ok: true, clicked: true, text: (submitBtn.innerText || '').trim() });
})()
"""


def is_chatgpt_project_url(raw_url: str) -> bool:
    """Return True if raw_url is a valid HTTPS chatgpt.com/g/g-p-<slug>[/project] URL."""
    if not is_chatgpt_origin(raw_url):
        return False
    parsed = urlsplit(str(raw_url or "").strip())
    parts = [p for p in (parsed.path or "").split("/") if p]
    return len(parts) >= 2 and parts[0] == "g" and parts[1].startswith("g-p-")


def extract_chatgpt_project_url(raw_url: str) -> str | None:
    """Extract canonical https://chatgpt.com/g/g-p-<slug>/project URL from a Project or Project-thread URL."""
    if not is_chatgpt_origin(raw_url):
        return None
    parsed = urlsplit(str(raw_url or "").strip())
    parts = [p for p in (parsed.path or "").split("/") if p]
    if len(parts) >= 2 and parts[0] == "g" and parts[1].startswith("g-p-"):
        return f"https://chatgpt.com/g/{parts[1]}/project"
    return None


def _extract_conversation_id(raw_url: str) -> str | None:
    """Extract canonical conversation ID from a chatgpt.com conversation URL (standard or inside a Project)."""
    if not is_chatgpt_origin(raw_url):
        return None
    parsed = urlsplit(str(raw_url or "").strip())
    parts = [p for p in (parsed.path or "").split("/") if p]
    conv_id = ""
    if len(parts) >= 2 and parts[0] == "c":
        conv_id = parts[1]
    elif len(parts) >= 4 and parts[0] == "g" and parts[1].startswith("g-p-") and parts[2] == "c":
        conv_id = parts[3]
    else:
        return None
    low_id = conv_id.lower()
    if len(conv_id) < 8 or low_id.startswith("local-chatgpt"):
        return None
    return conv_id


def is_chatgpt_conversation_url(raw_url: str) -> bool:
    """Return True if raw_url is a valid HTTPS chatgpt.com conversation URL (standard or inside a Project)."""
    return _extract_conversation_id(raw_url) is not None


def _url_matches_target(cur_url: str, *, saved_url: str | None, project_url: str | None) -> bool:
    """Return True only when the ChatGPT tab has actually navigated to the target thread or new-chat URL."""
    if not is_chatgpt_origin(cur_url):
        return False
    cur_conv = _extract_conversation_id(cur_url)
    if saved_url:
        target_conv = _extract_conversation_id(saved_url)
        if target_conv:
            return cur_conv == target_conv
        return cur_url.rstrip("/") == saved_url.rstrip("/")
    if cur_conv is not None:
        return False
    if project_url:
        return extract_chatgpt_project_url(cur_url) == project_url
    return True


def detect_session_limit(page_text: str) -> str | None:
    """Detect ChatGPT conversation-length limit notices so the bridge rotates to a fresh session in the same Project."""
    low = str(page_text or "").lower()
    for phrase in _SESSION_LIMIT_PHRASES:
        if phrase in low:
            return f"Phiên ChatGPT chạm giới hạn độ dài ({phrase})"
    return None


def bridge_descriptor_path(db_path: Path | str | None = None) -> Path:
    base = Path(db_path).resolve().parent if db_path is not None else (Path.cwd() / "data").resolve()
    return base / BRIDGE_INFO_FILENAME


def _webview_storage_dir(base_dir: Path | None = None) -> Path:
    root = (base_dir or (Path.cwd() / "data")).resolve()
    storage = root / "webview_storage"
    storage.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(storage, 0o700)
        except OSError:
            pass
    return storage


class SymbolThreadStore:
    """SQLite-backed per-symbol ChatGPT Project & session manager (persisted in analyst.sqlite3)."""

    def __init__(self, db_or_store: Store | Path) -> None:
        self.store = db_or_store if isinstance(db_or_store, Store) else Store(db_or_store)

    def get(self, symbol: str) -> str | None:
        row = self.store.get_chatgpt_session(symbol)
        return row["active_session_url"] if row else None

    def get_entry(self, symbol: str) -> dict | None:
        return self.store.get_chatgpt_session(symbol)

    def set_project(self, symbol: str, project_url: str | None, *, project_name: str | None = None) -> dict:
        canonical = extract_chatgpt_project_url(project_url) if project_url else None
        if project_url and canonical is None:
            raise ValueError("URL Project không hợp lệ (phải có dạng https://chatgpt.com/g/g-p-.../project)")
        return self.store.set_chatgpt_project(symbol, canonical, project_name=project_name)

    def record(self, symbol: str, url: str, *, project_url: str | None = None, project_name: str | None = None) -> bool:
        if not is_chatgpt_conversation_url(url):
            return False
        inferred_project = extract_chatgpt_project_url(url) or (
            extract_chatgpt_project_url(project_url) if project_url else None
        )
        self.store.record_chatgpt_turn(symbol, url, project_url=inferred_project, project_name=project_name)
        return True

    def rotate(self, symbol: str, reason: str) -> dict | None:
        return self.store.rotate_chatgpt_session(symbol, reason)

    def clear(self, symbol: str | None = None, *, keep_project: bool = True) -> int:
        return self.store.clear_chatgpt_session(symbol, keep_project=keep_project)

    def snapshot(self) -> dict[str, dict]:
        return self.store.list_chatgpt_sessions()


def read_desktop_bridge_descriptor(db_path: Path | str | None = None) -> dict | None:
    """Return active Desktop Tab Bridge {url, token, pid} if the Desktop App is running."""
    path = bridge_descriptor_path(db_path)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    url = str(data.get("url") or "").strip()
    token = str(data.get("token") or "").strip()
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not token:
        return None
    return {"url": url, "token": token, "pid": data.get("pid")}


async def fetch_desktop_chatgpt_status(db_path: Path | str | None = None) -> dict | None:
    """Query the running Desktop App's ChatGPT tab status over loopback (returns None if Desktop App is closed)."""
    info = read_desktop_bridge_descriptor(db_path)
    if info is None:
        return None
    try:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            resp = await client.get(f"{info['url']}/status", headers={"X-Desktop-Token": info["token"]})
            if resp.status_code != 200:
                return None
            return resp.json()
    except (httpx.HTTPError, ValueError):
        return None


async def ask_desktop_chatgpt(
    *,
    symbol: str,
    prompt: str,
    timeout_seconds: float = 90.0,
    db_path: Path | str | None = None,
) -> dict:
    """Send a prompt to the Desktop App's persistent ChatGPT tab (using symbol's own thread) and return the reply."""
    info = read_desktop_bridge_descriptor(db_path)
    if info is None:
        raise RuntimeError("Chưa mở ứng dụng Desktop (Tab ChatGPT tích hợp) — hãy mở Desktop App và đăng nhập 1 lần.")
    http_timeout = max(float(timeout_seconds) + 25.0, 45.0)
    try:
        async with httpx.AsyncClient(timeout=http_timeout, trust_env=False) as client:
            resp = await client.post(
                f"{info['url']}/ask",
                headers={"X-Desktop-Token": info["token"]},
                json={
                    "symbol": str(symbol or "GENERAL").strip().upper(),
                    "prompt": prompt,
                    "timeout_seconds": float(timeout_seconds),
                },
            )
    except httpx.TimeoutException as exc:
        raise TimeoutError(f"Quá thời gian chờ phản hồi từ Tab ChatGPT ({int(timeout_seconds)}s)") from exc
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Không kết nối được tới Tab ChatGPT của ứng dụng Desktop: {exc}") from exc

    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    if resp.status_code != 200 or not data.get("ok"):
        raise RuntimeError(str(data.get("error") or f"Tab ChatGPT trả về lỗi HTTP {resp.status_code}"))
    return data


async def clear_desktop_chatgpt_threads(
    symbol: str | None = None,
    *,
    db_path: Path | str | None = None,
    keep_project: bool = True,
) -> dict:
    """Reset the active ChatGPT session for one symbol or all symbols (keeping Project URL by default)."""
    db_target = Path(db_path) if db_path is not None else Settings().db
    store = SymbolThreadStore(db_target)
    removed = store.clear(symbol, keep_project=keep_project)
    return {"cleared": removed, "threads": store.snapshot()}


async def ensure_desktop_chatgpt_project(
    *,
    symbol: str,
    project_name: str | None = None,
    db_path: Path | str | None = None,
    timeout_seconds: float = 30.0,
) -> dict:
    """Create (or find existing) ChatGPT Project for a symbol via the Desktop App's ChatGPT tab and persist in SQLite."""
    info = read_desktop_bridge_descriptor(db_path)
    if info is None:
        raise RuntimeError("Chưa mở ứng dụng Desktop (Tab ChatGPT tích hợp) — hãy mở Desktop App trước.")
    http_timeout = max(float(timeout_seconds) + 10.0, 25.0)
    try:
        async with httpx.AsyncClient(timeout=http_timeout, trust_env=False) as client:
            resp = await client.post(
                f"{info['url']}/ensure-project",
                headers={"X-Desktop-Token": info["token"]},
                json={
                    "symbol": str(symbol or "GENERAL").strip().upper(),
                    "project_name": project_name,
                },
            )
    except httpx.TimeoutException as exc:
        raise TimeoutError(f"Quá thời gian tạo Project trên Tab ChatGPT cho {symbol}") from exc
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Không kết nối được tới Tab ChatGPT của ứng dụng Desktop: {exc}") from exc

    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    if resp.status_code != 200 or not data.get("ok"):
        raise RuntimeError(str(data.get("error") or f"Không tạo được Project trên Tab ChatGPT (HTTP {resp.status_code})"))
    return data


def _server_healthy(host: str, port: int, timeout: float = 0.8) -> bool:
    url = f"http://{host}:{port}/api/health"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def _port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def _ensure_local_server(host: str, port: int, *, enable_remote: bool = True, remote_port: int | None = None):
    """Attach to an existing LocalCryptoAnalyst server or start one in-process on a background thread."""
    if _server_healthy(host, port):
        return None, None
    if _port_open(host, port):
        raise RuntimeError(
            f"Cổng {host}:{port} đang bị tiến trình khác chiếm dụng (không phải máy chủ LocalCryptoAnalyst)."
        )

    import uvicorn
    from .api import app
    from .remote_tunnel import RemoteViewerManager

    cfg = Settings.load()
    remote_mgr = None
    if enable_remote and cfg.remote_view_enabled:
        base_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path.cwd()
        remote_mgr = RemoteViewerManager(
            app,
            enabled=True,
            remote_port=int(remote_port if remote_port is not None else cfg.remote_port),
            primary_port=port,
            access_token=cfg.remote_access_token,
            tunnel_token=cfg.cloudflare_tunnel_token,
            public_url=cfg.cloudflare_public_url,
            cloudflared_path=cfg.cloudflared_path,
            base_dir=base_dir,
        )
        app.state.remote_manager = remote_mgr
        remote_mgr.start()

    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="lca-uvicorn", daemon=True)
    thread.start()

    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        if _server_healthy(host, port):
            return server, remote_mgr
        time.sleep(0.25)
    return server, remote_mgr


class _DesktopBridge:
    """Bridge exposed to Cockpit JS and local HTTP RPC for automated per-symbol ChatGPT tab turns."""

    def __init__(self, threads: SymbolThreadStore) -> None:
        self.cockpit_window = None
        self.chatgpt_window = None
        self.threads = threads
        self._ask_lock = threading.Lock()

    def is_desktop_app(self) -> bool:
        return True

    def _safe_chatgpt_url(self) -> str:
        win = self.chatgpt_window
        if win is None:
            return ""
        try:
            return str(win.get_current_url() or "")
        except Exception:
            return ""

    def _eval_chatgpt(self, script: str) -> dict:
        win = self.chatgpt_window
        if win is None:
            return {}
        try:
            # Call WKWebView.evaluateJavaScript directly (avoiding pywebview's JS eval() wrapper blocked by chatgpt.com CSP).
            gui = getattr(win, "gui", None)
            uid = getattr(win, "uid", None)
            if gui is not None and uid is not None and hasattr(gui, "evaluate_js"):
                res = gui.evaluate_js(script, uid, True)
            else:
                res = win.evaluate_js(script)
            if isinstance(res, str):
                parsed = json.loads(res)
                return parsed if isinstance(parsed, dict) else {}
            if isinstance(res, Mapping):
                return dict(res)
            return {}
        except Exception:
            return {}

    def get_chatgpt_tab_status(self) -> dict:
        win = self.chatgpt_window
        if win is None:
            return {"available": False, "logged_in": False, "on_chatgpt": False, "threads": self.threads.snapshot()}
        cur_url = self._safe_chatgpt_url()
        on_chatgpt = is_chatgpt_origin(cur_url)
        if not on_chatgpt:
            return {
                "available": True,
                "logged_in": False,
                "on_chatgpt": False,
                "url": cur_url,
                "threads": self.threads.snapshot(),
            }
        info = self._eval_chatgpt(_JS_TAB_STATUS)
        state = self._eval_chatgpt(_JS_READ_ASSISTANT_STATE)
        has_composer = bool(info.get("hasComposer"))
        needs_login = bool(info.get("needsLogin"))
        gate = detect_human_gate(cur_url, str(info.get("bodyText") or "")) if not has_composer else None
        return {
            "available": True,
            "on_chatgpt": True,
            "logged_in": has_composer and not needs_login and gate is None,
            "needs_login": needs_login,
            "gate_reason": gate,
            "url": cur_url,
            "assistant_count": int(state.get("count") or 0),
            "generating": bool(state.get("generating")),
            "matched_selector": state.get("matched") or "",
            "reply_len": len(str(state.get("lastText") or "")),
            "threads": self.threads.snapshot(),
        }

    def _ensure_symbol_project_locked(self, sym: str, project_name: str | None = None) -> dict:
        """Find or create a dedicated ChatGPT Project for `sym` in the Desktop ChatGPT tab (caller holds _ask_lock)."""
        win = self.chatgpt_window
        if win is None:
            return {"ok": False, "error": "Tab ChatGPT chưa sẵn sàng"}

        entry = self.threads.get_entry(sym) or {}
        existing_url = extract_chatgpt_project_url(entry.get("project_url") or "")
        target_name = str(project_name or entry.get("project_name") or f"LCA - {sym}").strip()
        if existing_url:
            return {
                "ok": True,
                "created": False,
                "reused": True,
                "symbol": sym,
                "project_url": existing_url,
                "project_name": target_name,
            }

        cur_url = self._safe_chatgpt_url()
        if not is_chatgpt_origin(cur_url):
            win.load_url(CHATGPT_WEB_URL)
            time.sleep(2.0)

        find_script = _JS_FIND_PROJECT_IN_SIDEBAR.replace(
            "%PROJECT_NAME_JSON%", json.dumps(target_name, ensure_ascii=False)
        )
        found_res = self._eval_chatgpt(find_script)
        if found_res.get("clickedSidebar"):
            time.sleep(0.7)
            found_res = self._eval_chatgpt(find_script)

        if found_res.get("found"):
            canonical = extract_chatgpt_project_url(str(found_res.get("href") or ""))
            if canonical:
                saved_session = entry.get("active_session_url") or ""
                self.threads.set_project(sym, canonical, project_name=target_name)
                if saved_session and extract_chatgpt_project_url(saved_session) != canonical:
                    self.threads.clear(sym, keep_project=True)
                return {
                    "ok": True,
                    "created": False,
                    "reused": True,
                    "symbol": sym,
                    "project_url": canonical,
                    "project_name": target_name,
                }

        prev_project = extract_chatgpt_project_url(self._safe_chatgpt_url())
        click_res = self._eval_chatgpt(_JS_CLICK_ADD_PROJECT)
        if not click_res.get("ok"):
            return {
                "ok": False,
                "error": f"Không tìm thấy nút tạo Project trên ChatGPT ({click_res.get('reason') or 'unknown'})",
            }

        fill_script = _JS_FILL_PROJECT_NAME.replace(
            "%PROJECT_NAME_JSON%", json.dumps(target_name, ensure_ascii=False)
        )
        fill_deadline = time.monotonic() + 5.0
        filled = False
        last_reason = "dialog_timeout"
        while time.monotonic() < fill_deadline:
            time.sleep(0.35)
            fill_res = self._eval_chatgpt(fill_script)
            if fill_res.get("ok"):
                filled = True
                break
            last_reason = str(fill_res.get("reason") or last_reason)
        if not filled:
            return {"ok": False, "error": f"Không mở được hộp thoại tạo Project ({last_reason})"}

        # Wait briefly for React to enable the Create Project button, then click & verify.
        submit_deadline = time.monotonic() + 4.0
        submitted = False
        submit_reason = "submit_timeout"
        while time.monotonic() < submit_deadline:
            time.sleep(0.3)
            sub_res = self._eval_chatgpt(_JS_CLICK_CREATE_PROJECT_SUBMIT)
            if sub_res.get("ok"):
                submitted = True
                break
            submit_reason = str(sub_res.get("reason") or submit_reason)
        if not submitted:
            return {"ok": False, "error": f"Không bấm được nút Create project ({submit_reason})"}

        # Wait for ChatGPT to navigate to /g/g-p-<slug>/project or show it in sidebar.
        wait_deadline = time.monotonic() + 12.0
        created_url = None
        while time.monotonic() < wait_deadline:
            time.sleep(0.6)
            href = self._safe_chatgpt_url()
            cand = extract_chatgpt_project_url(href)
            if cand and cand != prev_project:
                created_url = cand
                break
            check_sidebar = self._eval_chatgpt(find_script)
            if check_sidebar.get("found"):
                sb_cand = extract_chatgpt_project_url(str(check_sidebar.get("href") or ""))
                if sb_cand:
                    created_url = sb_cand
                    break

        if not created_url:
            return {"ok": False, "error": f"Đã bấm tạo Project '{target_name}' nhưng chưa nhận được URL Project từ ChatGPT"}

        saved_session = entry.get("active_session_url") or ""
        self.threads.set_project(sym, created_url, project_name=target_name)
        if saved_session and extract_chatgpt_project_url(saved_session) != created_url:
            self.threads.clear(sym, keep_project=True)
        return {
            "ok": True,
            "created": True,
            "reused": False,
            "symbol": sym,
            "project_url": created_url,
            "project_name": target_name,
        }

    def ensure_symbol_project(self, symbol: str, project_name: str | None = None) -> dict:
        sym = str(symbol or "GENERAL").strip().upper()
        with self._ask_lock:
            return self._ensure_symbol_project_locked(sym, project_name=project_name)

    def ask_symbol(self, symbol: str, prompt: str, timeout_seconds: float = 90.0) -> dict:
        """Route to symbol's single active session inside its dedicated Project, rotating only on length limit."""
        sym = str(symbol or "GENERAL").strip().upper()
        text = str(prompt or "").strip()
        if not text:
            return {"ok": False, "error": "Prompt trống"}
        win = self.chatgpt_window
        if win is None:
            return {"ok": False, "error": "Tab ChatGPT chưa sẵn sàng"}

        with self._ask_lock:
            project_created = False
            project_error = None
            initial_entry = self.threads.get_entry(sym) or {}
            if not extract_chatgpt_project_url(initial_entry.get("project_url") or ""):
                proj_res = self._ensure_symbol_project_locked(sym)
                if proj_res.get("ok"):
                    project_created = bool(proj_res.get("created"))
                else:
                    project_error = str(proj_res.get("error") or "")

            rotated = False
            for attempt in range(2):
                entry = self.threads.get_entry(sym) or {}
                project_url = extract_chatgpt_project_url(entry.get("project_url") or "")
                saved_url = entry.get("active_session_url")
                if saved_url and not is_chatgpt_conversation_url(saved_url):
                    self.threads.clear(sym, keep_project=True)
                    saved_url = None
                if saved_url and project_url and extract_chatgpt_project_url(saved_url) != project_url:
                    self.threads.clear(sym, keep_project=True)
                    saved_url = None
                new_chat_url = project_url or CHATGPT_WEB_URL
                cur_url = self._safe_chatgpt_url()
                origin_url = cur_url.rstrip("/")
                target_url = saved_url or new_chat_url

                # Reuse the symbol's single active session until ChatGPT reports a conversation length limit.
                if origin_url != target_url.rstrip("/"):
                    win.load_url(target_url)
                    time.sleep(1.5)

                ready_deadline = time.monotonic() + 18.0
                state = {}
                limit_hit = None
                url_matched = False
                matched_since: float | None = None
                expected_turns = int(entry.get("turns_in_session") or 0) if saved_url else 0
                while time.monotonic() < ready_deadline:
                    state = self._eval_chatgpt(_JS_READ_ASSISTANT_STATE)
                    cur_url = str(state.get("href") or self._safe_chatgpt_url())
                    body_txt = str(state.get("bodyText") or "")
                    if not state.get("hasComposer"):
                        gate = detect_human_gate(cur_url, body_txt)
                        if gate:
                            return {"ok": False, "code": "human_gate", "error": f"Tab ChatGPT cần đăng nhập/xác minh: {gate}"}
                    url_matched = _url_matches_target(cur_url, saved_url=saved_url, project_url=project_url)
                    if url_matched:
                        limit_hit = detect_session_limit(body_txt)
                        if limit_hit and saved_url and attempt == 0:
                            self.threads.rotate(sym, limit_hit)
                            rotated = True
                            break
                        if saved_url and (
                            "not found" in body_txt.lower()
                            or "unable to load conversation" in body_txt.lower()
                        ):
                            self.threads.rotate(sym, "Phiên cũ không còn tồn tại trên ChatGPT")
                            rotated = True
                            limit_hit = "missing_session"
                            break
                        if state.get("hasComposer") and not state.get("generating"):
                            if matched_since is None:
                                matched_since = time.monotonic()
                            cur_count_ready = int(state.get("count") or 0)
                            # On existing threads, wait briefly for old messages to render before snapshotting prev_count/prev_text.
                            if expected_turns > 0 and cur_count_ready == 0 and (time.monotonic() - matched_since) < 3.0:
                                time.sleep(0.4)
                                continue
                            break
                    time.sleep(0.6)

                if limit_hit and attempt == 0:
                    continue

                cur_url = str(state.get("href") or self._safe_chatgpt_url())
                if not is_chatgpt_origin(cur_url):
                    return {"ok": False, "error": "Tab ChatGPT hiện không ở tên miền chatgpt.com"}
                if not _url_matches_target(cur_url, saved_url=saved_url, project_url=project_url):
                    return {
                        "ok": False,
                        "error": f"Tab ChatGPT chưa chuyển sang đúng phiên của {sym} (hiện đang ở {cur_url})",
                    }
                if not state.get("hasComposer"):
                    return {"ok": False, "code": "human_gate", "error": "Chưa thấy ô nhập chat trên Tab ChatGPT — hãy kiểm tra đăng nhập ở Tab 2."}

                prev_count = int(state.get("count") or 0)
                prev_text = str(state.get("lastText") or "")

                fill_script = (
                    _JS_FILL_AND_SEND
                    .replace("%PROMPT_JSON%", json.dumps(text, ensure_ascii=False))
                    .replace("%AUTO_SEND%", "true")
                )
                send_res = self._eval_chatgpt(fill_script)
                if not send_res.get("ok"):
                    return {"ok": False, "error": f"Không thể điền Prompt vào Tab ChatGPT ({send_res.get('reason')})"}

                deadline = time.monotonic() + max(float(timeout_seconds), 15.0)
                last_candidate = ""
                stable_ticks = 0
                rotated_during_wait = False
                while time.monotonic() < deadline:
                    time.sleep(0.8)
                    cur = self._eval_chatgpt(_JS_READ_ASSISTANT_STATE)
                    cur_url = str(cur.get("href") or self._safe_chatgpt_url())
                    body_txt = str(cur.get("bodyText") or "")
                    if not is_chatgpt_origin(cur_url):
                        return {"ok": False, "error": "Tab ChatGPT đã rời khỏi chatgpt.com trong lúc chờ trả lời"}
                    if not cur.get("hasComposer"):
                        gate = detect_human_gate(cur_url, body_txt)
                        if gate:
                            return {"ok": False, "code": "human_gate", "error": f"Tab ChatGPT yêu cầu xác minh: {gate}"}

                    limit_after = detect_session_limit(body_txt)
                    if limit_after and attempt == 0:
                        self.threads.rotate(sym, limit_after)
                        rotated = True
                        rotated_during_wait = True
                        break

                    cur_count = int(cur.get("count") or 0)
                    cur_text = str(cur.get("lastText") or "").strip()
                    generating = bool(cur.get("generating"))
                    if not saved_url and origin_url and _extract_conversation_id(origin_url) and cur_url.rstrip("/") == origin_url:
                        continue
                    is_new_reply = bool(cur_text) and (
                        cur_count > prev_count or (cur_count == prev_count and cur_text != prev_text)
                    )
                    if is_new_reply and not generating:
                        if cur_text == last_candidate:
                            stable_ticks += 1
                        else:
                            last_candidate = cur_text
                            stable_ticks = 1
                        if stable_ticks >= 2:
                            if not is_chatgpt_conversation_url(cur_url):
                                for _ in range(6):
                                    time.sleep(0.5)
                                    settled = self._safe_chatgpt_url()
                                    if is_chatgpt_conversation_url(settled):
                                        cur_url = settled
                                        break
                            if is_chatgpt_conversation_url(cur_url):
                                self.threads.record(sym, cur_url, project_url=project_url)
                            updated = self.threads.get_entry(sym) or {}
                            return {
                                "ok": True,
                                "symbol": sym,
                                "reply": cur_text,
                                "conversation_url": cur_url,
                                "project_url": updated.get("project_url"),
                                "project_created": project_created,
                                "project_error": project_error,
                                "session_index": updated.get("session_index", 1),
                                "session_rotated": rotated,
                            }
                    elif is_new_reply:
                        last_candidate = cur_text
                        stable_ticks = 0

                if rotated_during_wait and attempt == 0:
                    continue
                return {"ok": False, "error": f"Quá thời gian chờ phản hồi từ Tab ChatGPT cho {sym} ({int(timeout_seconds)}s)"}

            return {"ok": False, "error": f"Không thể tạo session mới cho {sym} sau khi xoay vòng giới hạn"}

    def focus_chatgpt(self) -> dict:
        win = self.chatgpt_window
        if win is not None:
            try:
                if sys.platform == "darwin":
                    _macos_select_window(win)
                else:
                    win.show()
            except Exception:
                pass
        return {"focused": win is not None, "url": CHATGPT_WEB_URL}

    def focus_cockpit(self) -> dict:
        win = self.cockpit_window
        if win is not None:
            try:
                if sys.platform == "darwin":
                    _macos_select_window(win)
                else:
                    win.show()
            except Exception:
                pass
        return {"focused": win is not None}

    def reload_chatgpt(self) -> dict:
        win = self.chatgpt_window
        if win is not None:
            win.load_url(validate_chatgpt_url(CHATGPT_WEB_URL))
        return {"reloaded": win is not None}


def _start_local_rpc_server(bridge: _DesktopBridge, descriptor_file: Path) -> tuple[ThreadingHTTPServer, str]:
    token = secrets.token_hex(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _auth_ok(self) -> bool:
            got = str(self.headers.get("X-Desktop-Token") or "")
            return hmac.compare_digest(got, token)

        def _send_json(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if not self._auth_ok():
                self._send_json(403, {"error": "forbidden"})
                return
            if self.path == "/status":
                self._send_json(200, bridge.get_chatgpt_tab_status())
                return
            self._send_json(404, {"error": "not_found"})

        def do_POST(self):
            if not self._auth_ok():
                self._send_json(403, {"error": "forbidden"})
                return
            if self.path not in ("/ask", "/ensure-project"):
                self._send_json(404, {"error": "not_found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > 2_000_000:
                    self._send_json(400, {"ok": False, "error": "Payload không hợp lệ"})
                    return
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except (OSError, ValueError):
                self._send_json(400, {"ok": False, "error": "JSON không hợp lệ"})
                return
            if self.path == "/ensure-project":
                res = bridge.ensure_symbol_project(
                    symbol=str(body.get("symbol") or "GENERAL"),
                    project_name=body.get("project_name"),
                )
                self._send_json(200 if res.get("ok") else 409, res)
                return
            res = bridge.ask_symbol(
                symbol=str(body.get("symbol") or "GENERAL"),
                prompt=str(body.get("prompt") or ""),
                timeout_seconds=float(body.get("timeout_seconds") or 90.0),
            )
            self._send_json(200 if res.get("ok") else 409, res)

        def do_DELETE(self):
            if not self._auth_ok():
                self._send_json(403, {"error": "forbidden"})
                return
            if self.path == "/threads":
                removed = bridge.threads.clear(None)
                self._send_json(200, {"cleared": removed, "threads": bridge.threads.snapshot()})
                return
            if self.path.startswith("/threads/"):
                sym = self.path.split("/threads/", 1)[1].strip()
                removed = bridge.threads.clear(sym)
                self._send_json(200, {"cleared": removed, "threads": bridge.threads.snapshot()})
                return
            self._send_json(404, {"error": "not_found"})

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    url = f"http://127.0.0.1:{port}"
    descriptor_file.parent.mkdir(parents=True, exist_ok=True)
    descriptor_file.write_text(
        json.dumps({"url": url, "token": token, "pid": os.getpid()}, ensure_ascii=False),
        encoding="utf-8",
    )
    if os.name != "nt":
        try:
            os.chmod(descriptor_file, 0o600)
        except OSError:
            pass
    threading.Thread(target=httpd.serve_forever, name="lca-desktop-rpc", daemon=True).start()
    return httpd, url


def _native_nswindow(pywebview_win):
    native = getattr(pywebview_win, "native", None)
    if native is None:
        return None
    if hasattr(native, "window"):
        try:
            return native.window()
        except TypeError:
            return native.window
    return native


def _macos_select_window(pywebview_win) -> None:
    from PyObjCTools import AppHelper

    def _activate():
        nswin = _native_nswindow(pywebview_win)
        if nswin is not None:
            nswin.makeKeyAndOrderFront_(None)

    AppHelper.callAfter(_activate)


def _macos_merge_into_tabs(cockpit_win, chatgpt_win) -> None:
    """Merge the Cockpit and ChatGPT native NSWindows into a single macOS tabbed window."""
    import AppKit
    from PyObjCTools import AppHelper

    def _merge():
        c_ns = _native_nswindow(cockpit_win)
        g_ns = _native_nswindow(chatgpt_win)
        if c_ns is None or g_ns is None:
            return
        c_ns.setTabbingMode_(AppKit.NSWindowTabbingModePreferred)
        g_ns.setTabbingMode_(AppKit.NSWindowTabbingModePreferred)
        c_ns.addTabbedWindow_ordered_(g_ns, AppKit.NSWindowAbove)
        try:
            tab_group = c_ns.tabGroup()
            if tab_group is not None and not tab_group.isTabBarVisible():
                c_ns.toggleTabBar_(None)
        except Exception:
            pass
        c_ns.makeKeyAndOrderFront_(None)

    def _delayed():
        time.sleep(0.45)
        AppHelper.callAfter(_merge)

    threading.Thread(target=_delayed, daemon=True).start()


class _CockpitJsApi:
    """Minimal JS API exposed to the verified local Cockpit window only (never exposes ask_symbol)."""

    def __init__(self, bridge: _DesktopBridge, *, expected_origin: str) -> None:
        self._bridge = bridge
        self._expected_origin = expected_origin.rstrip("/").lower()

    def focus_chatgpt(self) -> dict:
        win = self._bridge.cockpit_window
        current_url = ""
        if win is not None:
            try:
                current_url = str(win.get_current_url() or "")
            except Exception:
                current_url = ""
        if current_url:
            parsed = urlsplit(current_url)
            origin = f"{parsed.scheme}://{parsed.netloc}".lower()
            if origin != self._expected_origin:
                return {"ok": False, "error": "origin_not_allowed"}
        return self._bridge.focus_chatgpt()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LocalCryptoAnalyst Native Desktop App (Cockpit + ChatGPT Tab)")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-remote", action="store_true", help="Disable read-only remote viewer & Cloudflare Tunnel")
    parser.add_argument("--remote-port", type=int, default=None, help="Override local port for read-only remote viewer")
    args = parser.parse_args(argv)

    try:
        import webview
    except ImportError:
        print("Chưa cài pywebview. Chạy: uv pip install --python .venv/bin/python pywebview", file=sys.stderr)
        return 1

    try:
        server, remote_mgr = _ensure_local_server(
            args.host, args.port, enable_remote=not args.no_remote, remote_port=args.remote_port
        )
    except RuntimeError as exc:
        print(f"Lỗi khởi động LocalCryptoAnalyst: {exc}", file=sys.stderr)
        return 1
    storage = _webview_storage_dir()
    db_file = Settings().db
    threads = SymbolThreadStore(db_file)
    bridge = _DesktopBridge(threads)
    descriptor_file = bridge_descriptor_path(db_file)
    rpc_server, _ = _start_local_rpc_server(bridge, descriptor_file)

    cockpit_url = f"http://{args.host}:{args.port}/"
    chatgpt_url = validate_chatgpt_url(CHATGPT_WEB_URL)

    cockpit_origin = f"http://{args.host}:{args.port}"
    cockpit_win = webview.create_window(
        "LocalCryptoAnalyst Cockpit",
        url=cockpit_url,
        width=1360,
        height=880,
        min_size=(960, 640),
        js_api=_CockpitJsApi(bridge, expected_origin=cockpit_origin),
    )
    chatgpt_win = webview.create_window(
        "ChatGPT",
        url=chatgpt_url,
        width=1360,
        height=880,
        min_size=(960, 640),
    )
    bridge.cockpit_window = cockpit_win
    bridge.chatgpt_window = chatgpt_win

    def _on_start():
        if sys.platform == "darwin":
            _macos_merge_into_tabs(cockpit_win, chatgpt_win)

    try:
        webview.start(
            func=_on_start,
            private_mode=False,
            storage_path=str(storage),
        )
    finally:
        try:
            rpc_server.shutdown()
            rpc_server.server_close()
        except Exception:
            pass
        try:
            descriptor_file.unlink(missing_ok=True)
        except OSError:
            pass
        if remote_mgr is not None:
            remote_mgr.stop()
        if server is not None:
            server.should_exit = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
