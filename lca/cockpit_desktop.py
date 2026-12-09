"""Native Desktop Cockpit with an integrated persistent ChatGPT tab and per-symbol auto-pipeline bridge (no Playwright)."""
from __future__ import annotations

import argparse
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

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
BRIDGE_INFO_FILENAME = ".desktop_chatgpt_bridge.json"
SYMBOL_THREADS_FILENAME = "symbol_threads.json"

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
    if (found && found.offsetParent !== null) {
      el = found;
      break;
    }
  }
  if (!el) return { ok: false, reason: 'no_composer' };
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
  if (!autoSend) return { ok: true, sent: false };
  const tryClickSend = () => {
    for (const sel of ['button[data-testid="send-button"]', 'button[aria-label*="Send"]', 'button[type="submit"]']) {
      const btn = document.querySelector(sel);
      if (btn && btn.offsetParent !== null && !btn.disabled) {
        btn.click();
        return true;
      }
    }
    return false;
  };
  if (tryClickSend()) return { ok: true, sent: true };
  setTimeout(() => {
    if (!tryClickSend()) {
      el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }));
    }
  }, 250);
  return { ok: true, sent: true };
})()
"""

_JS_READ_ASSISTANT_STATE = r"""
(() => {
  const selectors = [
    '[data-message-author-role="assistant"]',
    '[data-assistant-markdown]',
    '[data-assistant-markdown-root]',
    'ol[data-conversation-transcript] > li:not([data-message-role="user"])',
    'article[data-testid^="conversation-turn-"]'
  ];
  let count = 0;
  let lastText = '';
  for (const sel of selectors) {
    const nodes = document.querySelectorAll(sel);
    if (nodes.length > 0) {
      count = nodes.length;
      const last = nodes[nodes.length - 1];
      lastText = (last.innerText || last.textContent || '').trim();
      if (lastText) break;
    }
  }
  const generating = Boolean(
    document.querySelector('button[data-testid="stop-button"], button[aria-label*="Stop"], [data-assistant-markdown] [aria-busy="true"]')
  );
  const bodyText = (document.body?.innerText || '').slice(0, 3000);
  const hasComposer = Boolean(
    document.querySelector('#prompt-textarea, div[contenteditable="true"][role="textbox"], textarea[placeholder*="ChatGPT"]')
  );
  return {
    href: String(window.location.href || ''),
    count,
    lastText,
    generating,
    hasComposer,
    bodyText,
  };
})()
"""

_JS_TAB_STATUS = r"""
(() => {
  const href = String(window.location.href || '');
  const hasComposer = Boolean(
    document.querySelector('#prompt-textarea, div[contenteditable="true"][role="textbox"], textarea[placeholder*="ChatGPT"]')
  );
  const bodyText = (document.body?.innerText || '').slice(0, 3000);
  const low = bodyText.toLowerCase();
  const needsLogin = href.includes('/auth/login') || low.includes('log in or sign up') || low.includes('sign up to continue');
  return { href, hasComposer, needsLogin, bodyText };
})()
"""


def is_chatgpt_conversation_url(raw_url: str) -> bool:
    """Return True if raw_url is a valid HTTPS chatgpt.com/c/<conversation_id> thread URL."""
    if not is_chatgpt_origin(raw_url):
        return False
    parsed = urlsplit(str(raw_url or "").strip())
    parts = [p for p in (parsed.path or "").split("/") if p]
    return len(parts) >= 2 and parts[0] == "c" and len(parts[1]) >= 8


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
    """Persistent per-symbol ChatGPT conversation URL map so every coin keeps its own isolated thread."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._data: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        clean: dict[str, dict] = {}
        for sym, item in raw.items():
            if not isinstance(sym, str) or not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if is_chatgpt_conversation_url(url):
                clean[sym.upper()] = {
                    "url": url,
                    "updated_at": int(item.get("updated_at") or 0),
                    "turns": int(item.get("turns") or 1),
                }
        self._data = clean

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        if os.name != "nt":
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def get(self, symbol: str) -> str | None:
        sym = str(symbol or "").strip().upper()
        with self._lock:
            item = self._data.get(sym)
            return item["url"] if item else None

    def record(self, symbol: str, url: str) -> bool:
        sym = str(symbol or "").strip().upper()
        if not sym or not is_chatgpt_conversation_url(url):
            return False
        with self._lock:
            prev = self._data.get(sym)
            turns = int(prev.get("turns") or 0) + 1 if (prev and prev.get("url") == url) else 1
            self._data[sym] = {
                "url": url,
                "updated_at": time.time_ns() // 1_000_000,
                "turns": turns,
            }
            self._save_locked()
            return True

    def clear(self, symbol: str | None = None) -> int:
        with self._lock:
            if symbol is None or not str(symbol).strip():
                n = len(self._data)
                self._data.clear()
                self._save_locked()
                return n
            sym = str(symbol).strip().upper()
            removed = 1 if self._data.pop(sym, None) is not None else 0
            if removed:
                self._save_locked()
            return removed

    def snapshot(self) -> dict[str, dict]:
        with self._lock:
            return {sym: dict(val) for sym, val in sorted(self._data.items())}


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


async def clear_desktop_chatgpt_threads(symbol: str | None = None, *, db_path: Path | str | None = None) -> dict:
    """Reset the stored ChatGPT conversation URL for one symbol or all symbols."""
    info = read_desktop_bridge_descriptor(db_path)
    if info is not None:
        target = f"{info['url']}/threads/{symbol.strip().upper()}" if symbol else f"{info['url']}/threads"
        try:
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
                resp = await client.delete(target, headers={"X-Desktop-Token": info["token"]})
                if resp.status_code == 200:
                    return resp.json()
        except (httpx.HTTPError, ValueError):
            pass
    base = Path(db_path).resolve().parent if db_path is not None else (Path.cwd() / "data").resolve()
    store = SymbolThreadStore(_webview_storage_dir(base) / SYMBOL_THREADS_FILENAME)
    removed = store.clear(symbol)
    return {"cleared": removed, "threads": store.snapshot()}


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


def _ensure_local_server(host: str, port: int):
    """Attach to an existing LocalCryptoAnalyst server or start one in-process on a background thread."""
    if _server_healthy(host, port):
        return None
    if _port_open(host, port):
        return None

    import uvicorn
    from .api import app

    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="lca-uvicorn", daemon=True)
    thread.start()

    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        if _server_healthy(host, port):
            return server
        time.sleep(0.25)
    return server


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
            res = win.evaluate_js(script)
            return res if isinstance(res, dict) else {}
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
        has_composer = bool(info.get("hasComposer"))
        needs_login = bool(info.get("needsLogin"))
        gate = detect_human_gate(cur_url, str(info.get("bodyText") or ""))
        return {
            "available": True,
            "on_chatgpt": True,
            "logged_in": has_composer and not needs_login and gate is None,
            "needs_login": needs_login,
            "gate_reason": gate,
            "url": cur_url,
            "threads": self.threads.snapshot(),
        }

    def ask_symbol(self, symbol: str, prompt: str, timeout_seconds: float = 90.0) -> dict:
        """Automatically route to symbol's dedicated ChatGPT conversation, send prompt, and read the new reply."""
        sym = str(symbol or "GENERAL").strip().upper()
        text = str(prompt or "").strip()
        if not text:
            return {"ok": False, "error": "Prompt trống"}
        win = self.chatgpt_window
        if win is None:
            return {"ok": False, "error": "Tab ChatGPT chưa sẵn sàng"}

        with self._ask_lock:
            saved_url = self.threads.get(sym)
            target_url = saved_url or CHATGPT_WEB_URL
            cur_url = self._safe_chatgpt_url()

            # Switch Tab 2 to this symbol's dedicated thread (or a fresh conversation if none yet).
            if saved_url:
                if cur_url.rstrip("/") != saved_url.rstrip("/"):
                    win.load_url(saved_url)
                    time.sleep(1.5)
            else:
                win.load_url(CHATGPT_WEB_URL)
                time.sleep(1.5)

            # Wait up to 15s for the composer to appear (and verify we are on chatgpt.com without human gate).
            ready_deadline = time.monotonic() + 15.0
            state = {}
            while time.monotonic() < ready_deadline:
                state = self._eval_chatgpt(_JS_READ_ASSISTANT_STATE)
                cur_url = str(state.get("href") or self._safe_chatgpt_url())
                gate = detect_human_gate(cur_url, str(state.get("bodyText") or ""))
                if gate:
                    return {"ok": False, "code": "human_gate", "error": f"Tab ChatGPT cần đăng nhập/xác minh: {gate}"}
                if is_chatgpt_origin(cur_url) and state.get("hasComposer"):
                    break
                # If a saved thread no longer exists, fall back once to a fresh conversation for this symbol.
                if saved_url and ("not found" in str(state.get("bodyText") or "").lower() or "unable to load conversation" in str(state.get("bodyText") or "").lower()):
                    self.threads.clear(sym)
                    saved_url = None
                    win.load_url(CHATGPT_WEB_URL)
                    time.sleep(1.5)
                    continue
                time.sleep(0.6)

            cur_url = str(state.get("href") or self._safe_chatgpt_url())
            if not is_chatgpt_origin(cur_url):
                return {"ok": False, "error": "Tab ChatGPT hiện không ở tên miền chatgpt.com"}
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
            while time.monotonic() < deadline:
                time.sleep(0.8)
                cur = self._eval_chatgpt(_JS_READ_ASSISTANT_STATE)
                cur_url = str(cur.get("href") or self._safe_chatgpt_url())
                if not is_chatgpt_origin(cur_url):
                    return {"ok": False, "error": "Tab ChatGPT đã rời khỏi chatgpt.com trong lúc chờ trả lời"}
                gate = detect_human_gate(cur_url, str(cur.get("bodyText") or ""))
                if gate:
                    return {"ok": False, "code": "human_gate", "error": f"Tab ChatGPT yêu cầu xác minh: {gate}"}

                cur_count = int(cur.get("count") or 0)
                cur_text = str(cur.get("lastText") or "").strip()
                generating = bool(cur.get("generating"))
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
                        if is_chatgpt_conversation_url(cur_url):
                            self.threads.record(sym, cur_url)
                        return {
                            "ok": True,
                            "symbol": sym,
                            "reply": cur_text,
                            "conversation_url": cur_url,
                        }
                elif is_new_reply:
                    last_candidate = cur_text
                    stable_ticks = 0

            return {"ok": False, "error": f"Quá thời gian chờ phản hồi từ Tab ChatGPT cho {sym} ({int(timeout_seconds)}s)"}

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
            if self.path != "/ask":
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LocalCryptoAnalyst Native Desktop App (Cockpit + ChatGPT Tab)")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)

    try:
        import webview
    except ImportError:
        print("Chưa cài pywebview. Chạy: uv pip install --python .venv/bin/python pywebview", file=sys.stderr)
        return 1

    server = _ensure_local_server(args.host, args.port)
    storage = _webview_storage_dir()
    threads = SymbolThreadStore(storage / SYMBOL_THREADS_FILENAME)
    bridge = _DesktopBridge(threads)
    descriptor_file = bridge_descriptor_path()
    rpc_server, _ = _start_local_rpc_server(bridge, descriptor_file)

    cockpit_url = f"http://{args.host}:{args.port}/"
    chatgpt_url = validate_chatgpt_url(CHATGPT_WEB_URL)

    cockpit_win = webview.create_window(
        "LocalCryptoAnalyst Cockpit",
        url=cockpit_url,
        width=1360,
        height=880,
        min_size=(960, 640),
        js_api=bridge,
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
        if server is not None:
            server.should_exit = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
