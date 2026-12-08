"""Semi-automatic visible incognito Playwright runner for ChatGPT Web (pauses on human gates, never bypasses CAPTCHA)."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import logging
import time
from typing import Awaitable, Callable
from urllib.parse import urlsplit
from uuid import uuid4
import weakref

from .agents import AgentError
from .chatgpt_web import (
    CHATGPT_WEB_MODEL_LABEL,
    CHATGPT_WEB_URL,
    ChatGPTWebBridge,
    playwright_available,
    select_chromium_browser,
)

MAX_AUTO_JOBS = 20
DEFAULT_CHATGPT_TIMEOUT_SECONDS = 150.0
DEFAULT_HUMAN_GATE_TIMEOUT_SECONDS = 300.0
_TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "cancelled", "needs_manual_fix"})
_LOOP_BROWSER_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
log = logging.getLogger("lca")


def _browser_lock() -> asyncio.Lock:
    """Return a per-event-loop lock so Pipeline and UI auto sessions never launch two Chrome windows concurrently."""
    loop = asyncio.get_running_loop()
    lock = _LOOP_BROWSER_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _LOOP_BROWSER_LOCKS[loop] = lock
    return lock

_GATE_HOST_PATTERNS = (
    ("turnstile", ("challenges.cloudflare.com",)),
    ("arkose", ("arkoselabs.com", "arkoselabs.cn")),
    ("hcaptcha", ("hcaptcha.com",)),
    ("recaptcha", ("recaptcha.net",)),
)

_GATE_PATH_PATTERNS = (
    ("turnstile", "/turnstile"),
    ("arkose", "/arkose"),
    ("hcaptcha", "/hcaptcha"),
    ("recaptcha", "/recaptcha"),
)

_GATE_TEXT_PHRASES = (
    "verify you are human",
    "log in or sign up",
    "checking your browser",
    "just a moment",
    "unusual activity",
    "sign up to continue",
)


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def _parse_url_parts(raw_url: str) -> tuple[str, str]:
    try:
        parsed = urlsplit(str(raw_url or "").strip())
    except ValueError:
        return "", ""
    return (parsed.hostname or "").lower(), (parsed.path or "").lower()


def detect_human_gate(url: str, page_text: str, frame_urls: list[str] | None = None) -> str | None:
    """Detect login walls or anti-bot/CAPTCHA gates so execution pauses cleanly for manual verification."""
    main_host, main_path = _parse_url_parts(url)
    low_text = str(page_text or "").lower()
    targets = [(main_host, main_path), *(_parse_url_parts(u) for u in (frame_urls or []))]

    if "/auth/login" in main_path or "log in or sign up" in low_text or "sign up to continue" in low_text:
        return "ChatGPT yêu cầu đăng nhập hoặc xác nhận tài khoản trên cửa sổ trình duyệt."
    if any(
        _host_matches(host, "challenges.cloudflare.com") or "/cdn-cgi/challenge" in path
        for host, path in targets
    ):
        return "Phát hiện cổng kiểm tra Cloudflare trên trình duyệt — vui lòng tự xác minh trên cửa sổ vừa mở."
    for key, domains in _GATE_HOST_PATTERNS:
        if any(_host_matches(host, domain) for host, _ in targets for domain in domains):
            return f"Phát hiện cổng xác minh con người ({key}) — vui lòng tự hoàn tất trên cửa sổ trình duyệt."
    for key, path_token in _GATE_PATH_PATTERNS:
        if any(path_token in path for _, path in targets):
            return f"Phát hiện cổng xác minh con người ({key}) — vui lòng tự hoàn tất trên cửa sổ trình duyệt."
    for phrase in _GATE_TEXT_PHRASES:
        if phrase in low_text:
            return f"ChatGPT đang yêu cầu xác minh ({phrase}) — vui lòng tự hoàn tất trên cửa sổ trình duyệt."
    return None


async def _collect_gate_reason(page) -> str | None:
    url = getattr(page, "url", "") or ""
    frame_urls = [getattr(frame, "url", "") for frame in getattr(page, "frames", []) or []]
    try:
        body_text = await page.inner_text("body")
    except Exception:
        body_text = ""
    return detect_human_gate(url, body_text, frame_urls)


async def extract_chatgpt_reply_from_page(page) -> str:
    """Read the latest non-empty assistant turn text from the active ChatGPT conversation DOM."""
    for selector in (
        "[data-assistant-markdown]",
        "[data-assistant-markdown-root]",
        '[data-message-author-role="assistant"]',
        'ol[data-conversation-transcript] > li:not([data-message-role="user"])',
        'article[data-testid^="conversation-turn-"]',
    ):
        locator = page.locator(selector)
        count = await locator.count()
        if count > 0:
            last_text = (await locator.nth(count - 1).inner_text()).strip()
            if last_text:
                return last_text
    return ""


async def _find_composer(page):
    for selector in (
        "#mobile-composer-prompt",
        "#prompt-textarea",
        'div[contenteditable="true"][role="textbox"]',
        'textarea[placeholder*="ChatGPT"]',
        'div[contenteditable="true"]',
    ):
        loc = page.locator(selector).first
        try:
            if await loc.count() > 0 and await loc.is_visible():
                return selector, loc
        except Exception:
            continue
    return None, None


async def _composer_has_text(loc, selector: str) -> bool:
    try:
        if "textarea" in selector or selector == "#mobile-composer-prompt":
            return bool((await loc.input_value()).strip())
        return bool((await loc.inner_text()).strip())
    except Exception:
        return False


async def _submit_prompt_to_composer(page, selector: str, loc, prompt: str) -> None:
    await loc.click()
    if "textarea" in selector or selector == "#mobile-composer-prompt":
        await loc.fill(prompt)
    else:
        await loc.fill("")
        await page.keyboard.insert_text(prompt)

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        for send_sel in ('button[data-testid="send-button"]', 'button[aria-label*="Send"]'):
            btn = page.locator(send_sel).first
            try:
                if await btn.count() > 0 and await btn.is_visible() and await btn.is_enabled():
                    await btn.click()
                    return
            except Exception:
                continue
        await asyncio.sleep(0.15)
    await page.keyboard.press("Enter")


async def _is_generating(page) -> bool:
    for busy_sel in (
        '[data-assistant-markdown] [aria-busy="true"]',
        'ol[data-conversation-transcript] [aria-busy="true"]',
        'button[data-testid="stop-button"]',
        'button[aria-label*="Stop"]',
    ):
        el = page.locator(busy_sel).first
        try:
            if await el.count() > 0 and await el.is_visible():
                return True
        except Exception:
            continue
    return False


async def _dismiss_cookie_banner(page) -> bool:
    """Dismiss ChatGPT's 'We use cookies' banner automatically (preferring non-essential rejection in incognito)."""
    for sel in (
        'button:has-text("Reject non-essential")',
        'button:has-text("Reject all")',
        'button:has-text("Decline")',
        'button:has-text("Accept all")',
    ):
        btn = page.locator(sel).first
        try:
            if await btn.count() > 0 and await btn.is_visible() and await btn.is_enabled():
                await btn.click(timeout=2000)
                await asyncio.sleep(0.25)
                return True
        except Exception:
            continue
    return False


async def _playwright_chat_driver(
    *,
    prompt: str,
    browser_id: str,
    timeout_seconds: float,
    on_status: Callable[[str, str], None],
    wait_for_human_resume: Callable[[str], Awaitable[None]],
    compact: bool = False,
) -> str:
    """Open a visible ephemeral incognito window, submit prompt, pause on any human gate, and read reply."""
    if not playwright_available():
        raise RuntimeError("Chưa cài thư viện playwright trong môi trường Python.")
    from playwright.async_api import Error as PlaywrightError, async_playwright

    chosen = select_chromium_browser(browser_id)
    launch_kwargs: dict = {"headless": False}
    if compact:
        launch_kwargs["args"] = ["--window-size=560,740", "--window-position=24,24"]
    if chosen is not None:
        launch_kwargs["executable_path"] = chosen["binary"]
        browser_label = chosen["name"]
    else:
        browser_label = "Chromium"

    on_status("launching", f"Đang mở cửa sổ ẩn danh {browser_label} tới ChatGPT…")
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(**launch_kwargs)
            context = None
            try:
                viewport = {"width": 540, "height": 680} if compact else {"width": 1280, "height": 860}
                context = await browser.new_context(viewport=viewport)
                page = await context.new_page()
                await page.goto(CHATGPT_WEB_URL, wait_until="domcontentloaded", timeout=30_000)
                await asyncio.sleep(1.5)
                await _dismiss_cookie_banner(page)

                while True:
                    gate_reason = await _collect_gate_reason(page)
                    if gate_reason:
                        await wait_for_human_resume(gate_reason)
                        await asyncio.sleep(1.0)
                        continue
                    selector, loc = await _find_composer(page)
                    if loc is not None:
                        break
                    await wait_for_human_resume(
                        "Chưa thấy ô nhập chat trên ChatGPT — hãy kiểm tra cửa sổ trình duyệt rồi bấm Tiếp tục."
                    )
                    await asyncio.sleep(1.0)

                await _dismiss_cookie_banner(page)
                on_status("sending", f"Đang điền & gửi Prompt trên {browser_label} (Ẩn danh)…")
                await _submit_prompt_to_composer(page, selector, loc, prompt)

                deadline = time.monotonic() + float(timeout_seconds)
                last_reply = ""
                stable_ticks = 0
                while time.monotonic() < deadline:
                    await asyncio.sleep(1.0)
                    gate_reason = await _collect_gate_reason(page)
                    if gate_reason:
                        pause_t0 = time.monotonic()
                        await wait_for_human_resume(gate_reason)
                        deadline += time.monotonic() - pause_t0
                        await asyncio.sleep(1.0)
                        # Re-check whether the prompt actually got sent or needs one resubmit after gate clearance.
                        cur_reply = await extract_chatgpt_reply_from_page(page)
                        if not cur_reply:
                            sel2, loc2 = await _find_composer(page)
                            if loc2 is not None and not await _composer_has_text(loc2, sel2 or ""):
                                await _submit_prompt_to_composer(page, sel2 or "", loc2, prompt)
                        continue

                    on_status("waiting_reply", "Đang chờ ChatGPT trả lời trên cửa sổ ẩn danh…")
                    reply = await extract_chatgpt_reply_from_page(page)
                    generating = await _is_generating(page)
                    if reply and not generating:
                        if reply == last_reply:
                            stable_ticks += 1
                        else:
                            last_reply = reply
                            stable_ticks = 1
                        if stable_ticks >= 2:
                            return reply
                    elif reply:
                        last_reply = reply
                        stable_ticks = 0

                raise TimeoutError(f"Quá thời gian chờ phản hồi từ ChatGPT ({int(timeout_seconds)}s)")
            finally:
                if context is not None:
                    try:
                        await context.close()
                    except Exception:
                        pass
                try:
                    await browser.close()
                except Exception:
                    pass
    except PlaywrightError as exc:
        raise AgentError(f"Lỗi trình duyệt Playwright: {exc}") from exc


async def run_chatgpt_web_oneshot(
    *,
    prompt: str,
    browser_id: str = "auto",
    timeout_seconds: float = 120.0,
    on_status: Callable[[str, str], None] | None = None,
) -> str:
    """Run one headless=False incognito ChatGPT session for Pipeline; fails fast if human verification is required."""

    def _status(state_name: str, msg: str) -> None:
        if on_status is not None:
            on_status(state_name, msg)

    async def _fail_fast_gate(reason: str) -> None:
        raise RuntimeError(f"ChatGPT Web yêu cầu xác minh thủ công: {reason}")

    async with _browser_lock():
        return await _playwright_chat_driver(
            prompt=prompt,
            browser_id=browser_id,
            timeout_seconds=timeout_seconds,
            on_status=_status,
            wait_for_human_resume=_fail_fast_gate,
            compact=True,
        )


class ChatGPTAutoRunner:
    """Single-flight background job manager for semi-automatic ChatGPT Web sessions."""

    def __init__(
        self,
        driver_fn=None,
        *,
        timeout_seconds: float = DEFAULT_CHATGPT_TIMEOUT_SECONDS,
        human_gate_timeout_seconds: float = DEFAULT_HUMAN_GATE_TIMEOUT_SECONDS,
    ):
        self._driver_fn = driver_fn or _playwright_chat_driver
        self._timeout_seconds = float(timeout_seconds)
        self._human_gate_timeout_seconds = float(human_gate_timeout_seconds)
        self._lock = asyncio.Lock()
        self._jobs: OrderedDict[str, dict] = OrderedDict()
        self._tasks: dict[str, asyncio.Task] = {}
        self._resume_events: dict[str, asyncio.Event] = {}

    def _validate_runtime(self, browser_id: str) -> None:
        if self._driver_fn is _playwright_chat_driver:
            if not playwright_available():
                raise ValueError("Chưa cài Playwright trong .venv để chạy chế độ trình duyệt tự động.")
            select_chromium_browser(browser_id)

    async def _call_driver(self, **kwargs) -> str:
        if self._driver_fn is _playwright_chat_driver:
            async with _browser_lock():
                return await self._driver_fn(**kwargs)
        return await self._driver_fn(**kwargs)

    def _snapshot_job(self, job: dict) -> dict:
        return {
            "id": job["id"],
            "mode": job["mode"],
            "symbol": job["symbol"],
            "browser": job["browser"],
            "status": job["status"],
            "message": job["message"],
            "gate_reason": job.get("gate_reason"),
            "started_at": job["started_at"],
            "finished_at": job.get("finished_at"),
            "prep": job.get("prep"),
            "raw_response": job.get("raw_response"),
            "result": job.get("result"),
            "error": job.get("error"),
        }

    def get_job(self, job_id: str) -> dict | None:
        job = self._jobs.get(job_id)
        return self._snapshot_job(job) if job else None

    def _create_job(self, *, mode: str, symbol: str, browser_id: str, prep: dict) -> tuple[dict, asyncio.Event]:
        job_id = uuid4().hex
        job = {
            "id": job_id,
            "mode": mode,
            "symbol": symbol,
            "browser": browser_id,
            "status": "running",
            "message": "Đang khởi tạo phiên ChatGPT Web Ẩn danh…",
            "gate_reason": None,
            "started_at": time.time_ns() // 1_000_000,
            "finished_at": None,
            "prep": prep,
            "raw_response": None,
            "result": None,
            "error": None,
        }
        self._jobs[job_id] = job
        while len(self._jobs) > MAX_AUTO_JOBS:
            old_id, _ = self._jobs.popitem(last=False)
            self._resume_events.pop(old_id, None)
        ev = asyncio.Event()
        self._resume_events[job_id] = ev
        return job, ev

    async def start_signal_job(
        self,
        *,
        symbol: str,
        browser_id: str,
        notify: bool,
        settings,
        market,
        store,
        bridge: ChatGPTWebBridge,
        telegram=None,
    ) -> dict:
        self._validate_runtime(browser_id)
        if self._lock.locked():
            raise RuntimeError("Đang có một phiên ChatGPT Web tự động khác đang chạy")
        await self._lock.acquire()
        handed_off = False
        try:
            prep = await bridge.prepare_signal(symbol, settings, market, store)
            job, resume_ev = self._create_job(mode="signal", symbol=prep["symbol"], browser_id=browser_id, prep=prep)

            def on_status(status_name: str, msg: str) -> None:
                if job["status"] == "cancelled":
                    return
                job["status"] = status_name
                job["message"] = msg
                if status_name != "awaiting_human":
                    job["gate_reason"] = None

            async def wait_for_human_resume(reason: str) -> None:
                resume_ev.clear()
                job["status"] = "awaiting_human"
                job["gate_reason"] = reason
                job["message"] = reason
                try:
                    await asyncio.wait_for(resume_ev.wait(), timeout=self._human_gate_timeout_seconds)
                except TimeoutError as exc:
                    raise TimeoutError(
                        f"Quá hạn chờ xác minh thủ công ({int(self._human_gate_timeout_seconds)}s), đã tự động đóng trình duyệt."
                    ) from exc
                if job["status"] == "cancelled":
                    raise asyncio.CancelledError()
                job["gate_reason"] = None
                job["status"] = "running"
                job["message"] = "Đang tiếp tục kiểm tra phản hồi từ ChatGPT…"

            async def runner() -> None:
                try:
                    raw_reply = await self._call_driver(
                        prompt=prep["prompt"],
                        browser_id=browser_id,
                        timeout_seconds=self._timeout_seconds,
                        on_status=on_status,
                        wait_for_human_resume=wait_for_human_resume,
                    )
                    job["raw_response"] = raw_reply
                    job["status"] = "verifying"
                    job["message"] = "Đã nhận phản hồi từ ChatGPT, đang kiểm chứng JSON & khóa mức giá…"
                    try:
                        result = await bridge.apply_signal(
                            prep["bridge_id"],
                            raw_reply,
                            market=market,
                            store=store,
                            telegram=telegram,
                            settings=settings,
                            notify=notify,
                        )
                    except AgentError as exc:
                        job["status"] = "needs_manual_fix"
                        job["error"] = str(exc)
                        job["message"] = f"Phản hồi ChatGPT sai định dạng JSON: {exc}"
                        return
                    job["result"] = result
                    job["status"] = "completed"
                    job["message"] = (
                        f"Hoàn tất · Quyết định {result['decision'].get('direction', 'NO TRADE')}"
                    )
                except asyncio.CancelledError:
                    job["status"] = "cancelled"
                    job["message"] = "Đã hủy phiên ChatGPT Web tự động."
                except Exception as exc:
                    job["status"] = "failed"
                    job["error"] = str(exc)
                    job["message"] = str(exc)
                finally:
                    job["finished_at"] = time.time_ns() // 1_000_000
                    self._tasks.pop(job["id"], None)
                    self._resume_events.pop(job["id"], None)
                    if self._lock.locked():
                        self._lock.release()

            self._tasks[job["id"]] = asyncio.create_task(runner())
            handed_off = True
            return self._snapshot_job(job)
        finally:
            if not handed_off and self._lock.locked():
                self._lock.release()

    async def start_qa_job(
        self,
        *,
        symbol: str,
        question: str,
        prompt: str,
        prep: dict,
        browser_id: str,
        store,
    ) -> dict:
        self._validate_runtime(browser_id)
        if self._lock.locked():
            raise RuntimeError("Đang có một phiên ChatGPT Web tự động khác đang chạy")
        await self._lock.acquire()
        handed_off = False
        try:
            job, resume_ev = self._create_job(mode="qa", symbol=symbol, browser_id=browser_id, prep=prep)

            def on_status(status_name: str, msg: str) -> None:
                if job["status"] == "cancelled":
                    return
                job["status"] = status_name
                job["message"] = msg
                if status_name != "awaiting_human":
                    job["gate_reason"] = None

            async def wait_for_human_resume(reason: str) -> None:
                resume_ev.clear()
                job["status"] = "awaiting_human"
                job["gate_reason"] = reason
                job["message"] = reason
                try:
                    await asyncio.wait_for(resume_ev.wait(), timeout=self._human_gate_timeout_seconds)
                except TimeoutError as exc:
                    raise TimeoutError(
                        f"Quá hạn chờ xác minh thủ công ({int(self._human_gate_timeout_seconds)}s), đã tự động đóng trình duyệt."
                    ) from exc
                if job["status"] == "cancelled":
                    raise asyncio.CancelledError()
                job["gate_reason"] = None
                job["status"] = "running"
                job["message"] = "Đang tiếp tục chờ câu trả lời từ ChatGPT…"

            async def runner() -> None:
                try:
                    answer = await self._call_driver(
                        prompt=prompt,
                        browser_id=browser_id,
                        timeout_seconds=self._timeout_seconds,
                        on_status=on_status,
                        wait_for_human_resume=wait_for_human_resume,
                    )
                    job["raw_response"] = answer
                    now_ms = time.time_ns() // 1_000_000
                    payload = {
                        "symbol": symbol,
                        "question": question.strip(),
                        "prompt": prompt,
                        "answer": answer.strip(),
                        "provider": "chatgpt_web",
                        "model": CHATGPT_WEB_MODEL_LABEL,
                        "created_at": now_ms,
                    }
                    transcript = {
                        "instructions": "ChatGPT Web Incognito Q&A (Auto)",
                        "input": {"question": payload["question"]},
                        "output": {"answer": payload["answer"]},
                        "error": None,
                    }
                    elapsed_ms = max(0, now_ms - int(job["started_at"]))
                    if hasattr(store, "save_agent_qa_record"):
                        record_id = store.save_agent_qa_record(
                            symbol,
                            payload,
                            source="chatgpt_web_qa_auto",
                            model=CHATGPT_WEB_MODEL_LABEL,
                            provider="chatgpt_web",
                            role="assistant",
                            started_at=now_ms,
                            elapsed_ms=elapsed_ms,
                            transcript=transcript,
                        )
                    else:
                        record_id = store.save("agent_qa", symbol, payload)
                        store.save_agent_turn(
                            f"qa-{record_id}",
                            symbol,
                            "chatgpt_web_qa_auto",
                            CHATGPT_WEB_MODEL_LABEL,
                            "chatgpt_web",
                            "assistant",
                            now_ms,
                            elapsed_ms,
                            transcript,
                        )
                    try:
                        store.add_log(symbol, "AI", f"Đã nhận & lưu hỏi đáp tự động ChatGPT ({symbol})", level="INFO")
                    except Exception:
                        log.warning("Failed to append diagnostic log after saving Q&A record %s", record_id)
                    job["result"] = {"id": record_id, **payload}
                    job["status"] = "completed"
                    job["message"] = "Đã nhận câu trả lời từ ChatGPT và lưu vào Nhật ký AI Agent."
                except asyncio.CancelledError:
                    job["status"] = "cancelled"
                    job["message"] = "Đã hủy phiên ChatGPT Web tự động."
                except Exception as exc:
                    job["status"] = "failed"
                    job["error"] = str(exc)
                    job["message"] = str(exc)
                finally:
                    job["finished_at"] = time.time_ns() // 1_000_000
                    self._tasks.pop(job["id"], None)
                    self._resume_events.pop(job["id"], None)
                    if self._lock.locked():
                        self._lock.release()

            self._tasks[job["id"]] = asyncio.create_task(runner())
            handed_off = True
            return self._snapshot_job(job)
        finally:
            if not handed_off and self._lock.locked():
                self._lock.release()

    def resume_job(self, job_id: str) -> dict:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError("Không tìm thấy phiên ChatGPT Web tự động")
        if job["status"] != "awaiting_human":
            raise RuntimeError("Phiên hiện tại không ở trạng thái chờ xác minh")
        ev = self._resume_events.get(job_id)
        if ev is not None:
            ev.set()
        return self._snapshot_job(job)

    async def cancel_job(self, job_id: str) -> dict:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError("Không tìm thấy phiên ChatGPT Web tự động")
        if job["status"] in _TERMINAL_JOB_STATUSES:
            return self._snapshot_job(job)
        job["status"] = "cancelled"
        job["message"] = "Đang hủy phiên ChatGPT Web tự động…"
        ev = self._resume_events.get(job_id)
        if ev is not None:
            ev.set()
        task = self._tasks.get(job_id)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return self._snapshot_job(job)

    async def shutdown(self) -> None:
        for job_id, task in list(self._tasks.items()):
            job = self._jobs.get(job_id)
            if job is not None:
                job["status"] = "cancelled"
            ev = self._resume_events.get(job_id)
            if ev is not None:
                ev.set()
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
