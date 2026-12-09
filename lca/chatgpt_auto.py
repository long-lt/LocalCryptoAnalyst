"""Background job runner and origin/gate guards for the integrated Desktop ChatGPT tab (no Playwright)."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import logging
from pathlib import Path
import time
from urllib.parse import urlsplit
from uuid import uuid4

from .agents import AgentError
from .chatgpt_web import CHATGPT_WEB_MODEL_LABEL, ChatGPTWebBridge

MAX_AUTO_JOBS = 20
DEFAULT_CHATGPT_TIMEOUT_SECONDS = 150.0
_TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "cancelled", "needs_manual_fix"})
_ALLOWED_CHATGPT_HOSTS = frozenset({"chatgpt.com", "chat.openai.com"})
log = logging.getLogger("lca")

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


def is_chatgpt_origin(raw_url: str) -> bool:
    """Ensure the active page is still on HTTPS chatgpt.com before sending prompts or reading replies."""
    try:
        parsed = urlsplit(str(raw_url or "").strip())
    except ValueError:
        return False
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in _ALLOWED_CHATGPT_HOSTS


def detect_human_gate(url: str, page_text: str, frame_urls: list[str] | None = None) -> str | None:
    """Detect login walls or anti-bot/CAPTCHA gates so execution fails closed for manual verification."""
    main_host, main_path = _parse_url_parts(url)
    low_text = str(page_text or "").lower()
    targets = [(main_host, main_path), *(_parse_url_parts(u) for u in (frame_urls or []))]

    if "/auth/login" in main_path or "log in or sign up" in low_text or "sign up to continue" in low_text:
        return "ChatGPT yêu cầu đăng nhập hoặc xác nhận tài khoản trên Tab ChatGPT."
    if any(
        _host_matches(host, "challenges.cloudflare.com") or "/cdn-cgi/challenge" in path
        for host, path in targets
    ):
        return "Phát hiện cổng kiểm tra Cloudflare trên Tab ChatGPT — vui lòng tự xác minh trên Tab 2."
    for key, domains in _GATE_HOST_PATTERNS:
        if any(_host_matches(host, domain) for host, _ in targets for domain in domains):
            return f"Phát hiện cổng xác minh con người ({key}) — vui lòng tự hoàn tất trên Tab ChatGPT."
    for key, path_token in _GATE_PATH_PATTERNS:
        if any(path_token in path for _, path in targets):
            return f"Phát hiện cổng xác minh con người ({key}) — vui lòng tự hoàn tất trên Tab ChatGPT."
    for phrase in _GATE_TEXT_PHRASES:
        if phrase in low_text:
            return f"ChatGPT đang yêu cầu xác minh ({phrase}) — vui lòng tự hoàn tất trên Tab ChatGPT."
    return None


class ChatGPTAutoRunner:
    """Single-flight background job manager delegating to the Desktop App's integrated ChatGPT tab."""

    def __init__(self, driver_fn=None, *, timeout_seconds: float = DEFAULT_CHATGPT_TIMEOUT_SECONDS):
        self._driver_fn = driver_fn
        self._timeout_seconds = float(timeout_seconds)
        self._lock = asyncio.Lock()
        self._jobs: OrderedDict[str, dict] = OrderedDict()
        self._tasks: dict[str, asyncio.Task] = {}

    async def _call_driver(
        self,
        *,
        symbol: str,
        prompt: str,
        timeout_seconds: float,
        on_status,
        db_path: Path | None = None,
    ) -> str:
        if self._driver_fn is not None:
            return await self._driver_fn(
                symbol=symbol,
                prompt=prompt,
                timeout_seconds=timeout_seconds,
                on_status=on_status,
            )
        from .cockpit_desktop import ask_desktop_chatgpt

        on_status("waiting_reply", f"Đang gửi & chờ trả lời trên Tab ChatGPT (session riêng {symbol})…")
        res = await ask_desktop_chatgpt(
            symbol=symbol,
            prompt=prompt,
            timeout_seconds=timeout_seconds,
            db_path=db_path,
        )
        return str(res.get("reply") or "")

    def _snapshot_job(self, job: dict) -> dict:
        return {
            "id": job["id"],
            "mode": job["mode"],
            "symbol": job["symbol"],
            "status": job["status"],
            "message": job["message"],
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

    def _create_job(self, *, mode: str, symbol: str, prep: dict) -> dict:
        job_id = uuid4().hex
        job = {
            "id": job_id,
            "mode": mode,
            "symbol": symbol,
            "status": "running",
            "message": f"Đang kết nối Tab ChatGPT cho {symbol}…",
            "started_at": time.time_ns() // 1_000_000,
            "finished_at": None,
            "prep": prep,
            "raw_response": None,
            "result": None,
            "error": None,
        }
        self._jobs[job_id] = job
        while len(self._jobs) > MAX_AUTO_JOBS:
            self._jobs.popitem(last=False)
        return job

    async def start_signal_job(
        self,
        *,
        symbol: str,
        notify: bool,
        settings,
        market,
        store,
        bridge: ChatGPTWebBridge,
        telegram=None,
    ) -> dict:
        if self._lock.locked():
            raise RuntimeError("Đang có một phiên Tab ChatGPT khác đang chạy")
        await self._lock.acquire()
        handed_off = False
        try:
            prep = await bridge.prepare_signal(symbol, settings, market, store)
            job = self._create_job(mode="signal", symbol=prep["symbol"], prep=prep)

            def on_status(status_name: str, msg: str) -> None:
                if job["status"] == "cancelled":
                    return
                job["status"] = status_name
                job["message"] = msg

            async def runner() -> None:
                try:
                    raw_reply = await self._call_driver(
                        symbol=prep["symbol"],
                        prompt=prep["prompt"],
                        timeout_seconds=self._timeout_seconds,
                        on_status=on_status,
                        db_path=getattr(settings, "db", None),
                    )
                    job["raw_response"] = raw_reply
                    job["status"] = "verifying"
                    job["message"] = "Đã nhận phản hồi từ Tab ChatGPT, đang kiểm chứng JSON & khóa mức giá…"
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
                    job["message"] = "Đã hủy phiên Tab ChatGPT."
                except Exception as exc:
                    job["status"] = "failed"
                    job["error"] = str(exc)
                    job["message"] = str(exc)
                finally:
                    job["finished_at"] = time.time_ns() // 1_000_000
                    self._tasks.pop(job["id"], None)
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
        store,
        db_path: Path | None = None,
    ) -> dict:
        if self._lock.locked():
            raise RuntimeError("Đang có một phiên Tab ChatGPT khác đang chạy")
        await self._lock.acquire()
        handed_off = False
        try:
            job = self._create_job(mode="qa", symbol=symbol, prep=prep)

            def on_status(status_name: str, msg: str) -> None:
                if job["status"] == "cancelled":
                    return
                job["status"] = status_name
                job["message"] = msg

            async def runner() -> None:
                try:
                    answer = await self._call_driver(
                        symbol=symbol,
                        prompt=prompt,
                        timeout_seconds=self._timeout_seconds,
                        on_status=on_status,
                        db_path=db_path,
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
                        "instructions": "ChatGPT Desktop Tab Q&A",
                        "input": {"question": payload["question"]},
                        "output": {"answer": payload["answer"]},
                        "error": None,
                    }
                    elapsed_ms = max(0, now_ms - int(job["started_at"]))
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
                    try:
                        store.add_log(symbol, "AI", f"Đã nhận & lưu hỏi đáp tự động Tab ChatGPT ({symbol})", level="INFO")
                    except Exception:
                        log.warning("Failed to append diagnostic log after saving Q&A record %s", record_id)
                    job["result"] = {"id": record_id, **payload}
                    job["status"] = "completed"
                    job["message"] = "Đã nhận câu trả lời từ Tab ChatGPT và lưu vào Nhật ký AI Agent."
                except asyncio.CancelledError:
                    job["status"] = "cancelled"
                    job["message"] = "Đã hủy phiên Tab ChatGPT."
                except Exception as exc:
                    job["status"] = "failed"
                    job["error"] = str(exc)
                    job["message"] = str(exc)
                finally:
                    job["finished_at"] = time.time_ns() // 1_000_000
                    self._tasks.pop(job["id"], None)
                    if self._lock.locked():
                        self._lock.release()

            self._tasks[job["id"]] = asyncio.create_task(runner())
            handed_off = True
            return self._snapshot_job(job)
        finally:
            if not handed_off and self._lock.locked():
                self._lock.release()

    async def cancel_job(self, job_id: str) -> dict:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError("Không tìm thấy phiên Tab ChatGPT")
        if job["status"] in _TERMINAL_JOB_STATUSES:
            return self._snapshot_job(job)
        job["status"] = "cancelled"
        job["message"] = "Đang hủy phiên Tab ChatGPT…"
        task = self._tasks.get(job_id)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return self._snapshot_job(job)

    async def shutdown(self) -> None:
        for job_id, task in list(self._tasks.items()):
            job = self._jobs.get(job_id)
            if job is not None and job["status"] not in _TERMINAL_JOB_STATUSES:
                job["status"] = "cancelled"
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
