import hashlib
import json
import sqlite3
import time
import zlib
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .trader_backup import BackupAccount, BackupPosition, TraderBackup


def _pack(payload):
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return zlib.compress(raw, level=6)


def _unpack(raw):
    if isinstance(raw, (bytes, bytearray, memoryview)):
        return json.loads(zlib.decompress(raw).decode("utf-8"))
    return json.loads(raw)


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS records (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, symbol TEXT NOT NULL,
                    created_at INTEGER NOT NULL, payload TEXT NOT NULL, decision TEXT
                );
                CREATE INDEX IF NOT EXISTS record_history
                ON records(kind, created_at DESC, id DESC);
                CREATE INDEX IF NOT EXISTS record_symbol_history
                ON records(kind, symbol, created_at DESC, id DESC);
                CREATE TABLE IF NOT EXISTS agent_turns (
                    id INTEGER PRIMARY KEY, session TEXT NOT NULL, symbol TEXT NOT NULL, source TEXT NOT NULL,
                    model TEXT NOT NULL, provider TEXT NOT NULL, role TEXT NOT NULL, started_at INTEGER NOT NULL,
                    elapsed_ms INTEGER NOT NULL, success INTEGER NOT NULL, transcript BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS local_settings (
                    id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS capital_sleeves (
                    id INTEGER PRIMARY KEY CHECK(id = 1),
                    payload TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS skill_flags (
                    name TEXT PRIMARY KEY, enabled INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS telegram_subscribers (
                    chat_id TEXT PRIMARY KEY,
                    chat_type TEXT NOT NULL DEFAULT 'private',
                    username TEXT NOT NULL DEFAULT '',
                    display_name TEXT NOT NULL DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1,
                    subscribed_at INTEGER NOT NULL,
                    last_seen_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS telegram_state (
                    id INTEGER PRIMARY KEY CHECK(id = 1),
                    last_update_id INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS telegram_notification_tracker (
                    tracker_key TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    expires_at INTEGER,
                    sent_at INTEGER NOT NULL,
                    suppressed_count INTEGER NOT NULL DEFAULT 0,
                    last_seen_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trader_account (
                    id INTEGER PRIMARY KEY CHECK(id = 1),
                    initial_capital REAL NOT NULL,
                    cash REAL NOT NULL,
                    risk_pct REAL NOT NULL DEFAULT 1.0,
                    leverage REAL NOT NULL DEFAULT 1.0,
                    fee_bps REAL NOT NULL DEFAULT 5.0,
                    auto_trade INTEGER NOT NULL DEFAULT 1,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trader_positions (
                    id TEXT PRIMARY KEY,
                    analysis_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    status TEXT NOT NULL,
                    entry REAL NOT NULL,
                    stop REAL NOT NULL,
                    target REAL NOT NULL,
                    quantity REAL NOT NULL,
                    margin REAL NOT NULL,
                    leverage REAL NOT NULL,
                    entry_fee REAL NOT NULL,
                    exit_price REAL,
                    exit_fee REAL,
                    realized_pnl REAL,
                    close_reason TEXT,
                    opened_at INTEGER NOT NULL,
                    closed_at INTEGER,
                    confirmation_at INTEGER,
                    confirmation_close REAL,
                    risk_reward REAL,
                    mark_event_at INTEGER
                );
                CREATE INDEX IF NOT EXISTS trader_positions_status
                ON trader_positions(status, opened_at DESC);
                CREATE INDEX IF NOT EXISTS trader_positions_closed_at
                ON trader_positions(status, closed_at);
                CREATE TABLE IF NOT EXISTS close_intents (client_order_id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS order_intents (
                    analysis_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, direction TEXT NOT NULL,
                    client_order_id TEXT NOT NULL, status TEXT NOT NULL, note TEXT,
                    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS entry_checks (
                    analysis_id TEXT PRIMARY KEY, reason TEXT NOT NULL, terminal INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS trader_positions_analysis ON trader_positions(analysis_id);
                CREATE TABLE IF NOT EXISTS process_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at INTEGER NOT NULL,
                    symbol TEXT NOT NULL DEFAULT '',
                    stage TEXT NOT NULL,
                    level TEXT NOT NULL DEFAULT 'INFO',
                    message TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS process_logs_lookup
                ON process_logs(symbol, id DESC);
                CREATE TABLE IF NOT EXISTS chatgpt_symbol_sessions (
                    symbol TEXT PRIMARY KEY,
                    project_name TEXT NOT NULL,
                    project_url TEXT,
                    active_session_url TEXT,
                    session_index INTEGER NOT NULL DEFAULT 1,
                    turns_in_session INTEGER NOT NULL DEFAULT 0,
                    total_turns INTEGER NOT NULL DEFAULT 0,
                    rotated_count INTEGER NOT NULL DEFAULT 0,
                    last_rotated_reason TEXT,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chatgpt_session_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    project_url TEXT,
                    session_url TEXT NOT NULL,
                    session_index INTEGER NOT NULL,
                    turns INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    reason TEXT,
                    created_at INTEGER NOT NULL,
                    closed_at INTEGER
                );
                CREATE INDEX IF NOT EXISTS chatgpt_session_history_lookup
                ON chatgpt_session_history(symbol, id DESC);
            """)
            db.execute("BEGIN IMMEDIATE")
            cols = {row["name"] for row in db.execute("PRAGMA table_info(records)")}
            if "decision" not in cols:
                db.execute("ALTER TABLE records ADD COLUMN decision TEXT")
                db.execute("""
                    UPDATE records
                    SET decision = json_extract(payload, '$.decision.direction')
                    WHERE kind = 'analysis' AND typeof(payload) = 'text'
                """)
            turn_columns = {row["name"] for row in db.execute("PRAGMA table_info(agent_turns)")}
            if "prompt_sha256" not in turn_columns:
                db.execute("ALTER TABLE agent_turns ADD COLUMN prompt_sha256 TEXT")
                for row in db.execute("SELECT id, transcript FROM agent_turns ORDER BY id"):
                    prompt = _unpack(row["transcript"]).get("instructions")
                    if isinstance(prompt, str):
                        db.execute("UPDATE agent_turns SET prompt_sha256=? WHERE id=?",
                                   (hashlib.sha256(prompt.encode()).hexdigest(), row["id"]))
            db.execute("CREATE INDEX IF NOT EXISTS agent_prompt_history ON agent_turns(prompt_sha256, id)")
            position_columns = {row["name"] for row in db.execute("PRAGMA table_info(trader_positions)")}
            for name, sql_type in (("confirmation_at", "INTEGER"), ("confirmation_close", "REAL"),
                                   ("risk_reward", "REAL"), ("mark_event_at", "INTEGER"),
                                   ("funding_net", "REAL NOT NULL DEFAULT 0"), ("funding_checked_at", "INTEGER"),
                                   ("funding_fallbacks", "INTEGER NOT NULL DEFAULT 0"),
                                   ("risk_pct", "REAL"), ("risk_amount", "REAL"), ("risk_profile", "TEXT"),
                                   ("planned_entry", "REAL"), ("planned_rr", "REAL"), ("tp1", "REAL"),
                                   ("tp1_hit", "INTEGER NOT NULL DEFAULT 0"), ("tp1_hit_at", "INTEGER"),
                                   ("tp1_price", "REAL"), ("tp1_closed_qty", "REAL"),
                                   ("tp1_exit_fee", "REAL NOT NULL DEFAULT 0.0"),
                                   ("tp1_realized_pnl", "REAL NOT NULL DEFAULT 0.0"),
                                   ("tp1_cash_return", "REAL NOT NULL DEFAULT 0.0"),
                                   ("initial_quantity", "REAL"), ("initial_stop", "REAL"),
                                   ("initial_margin", "REAL"), ("initial_risk_amount", "REAL"),
                                   ("strategy", "TEXT"), ("confidence_score", "INTEGER"),
                                   ("confidence_label", "TEXT"),
                                   ("close_analysis_id", "TEXT"), ("close_note", "TEXT"),
                                   ("execution_mode", "TEXT NOT NULL DEFAULT 'paper'"),
                                   ("exchange_order_id", "TEXT"), ("sl_order_id", "TEXT"),
                                   ("tp_order_id", "TEXT"), ("tp1_order_id", "TEXT"),
                                   ("sleeve", "TEXT")):
                if name not in position_columns:
                    db.execute(f"ALTER TABLE trader_positions ADD COLUMN {name} {sql_type}")
            if "funding_checked_at" not in position_columns:
                db.execute("UPDATE trader_positions SET funding_checked_at=closed_at WHERE status='CLOSED'")
            account_columns = {row["name"] for row in db.execute("PRAGMA table_info(trader_account)")}
            for name, sql_def in (
                ("risk_profile", "TEXT NOT NULL DEFAULT 'balanced'"),
                ("max_risk_pct", "REAL NOT NULL DEFAULT 1.5"),
                ("max_leverage", "REAL NOT NULL DEFAULT 3.0"),
                ("kill_switch", "INTEGER NOT NULL DEFAULT 0"),
                ("kill_switch_reason", "TEXT"),
                ("kill_switch_at", "INTEGER"),
                ("slippage_bps", "REAL NOT NULL DEFAULT 2.0"),
            ):
                if name not in account_columns:
                    db.execute(f"ALTER TABLE trader_account ADD COLUMN {name} {sql_def}")
            sub_columns = {row["name"] for row in db.execute("PRAGMA table_info(telegram_subscribers)")}
            for name in ("notify_analysis", "notify_trader"):
                if name not in sub_columns:
                    db.execute(f"ALTER TABLE telegram_subscribers ADD COLUMN {name} INTEGER NOT NULL DEFAULT 1")
                    db.execute(f"UPDATE telegram_subscribers SET {name} = active")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def save_agent_turn(self, session, symbol, source, model, provider, role, started_at, elapsed_ms, transcript):
        with self.connection() as db:
            db.execute("""
                INSERT INTO agent_turns(session, symbol, source, model, provider, role, started_at,
                                        elapsed_ms, success, transcript, prompt_sha256) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (session, symbol, source, model, provider, role, started_at, elapsed_ms,
                  transcript["error"] is None, _pack(transcript), hashlib.sha256(transcript["instructions"].encode()).hexdigest()))

    def agent_turns(self, before, limit, prompt_sha256=None):
        with self.connection() as db:
            condition = " AND prompt_sha256=?" if prompt_sha256 else ""
            params = (before, prompt_sha256, limit) if prompt_sha256 else (before, limit)
            return [dict(row) for row in db.execute(f"""
                SELECT id, session, symbol, source, model, provider, role, started_at, elapsed_ms, success, prompt_sha256
                FROM agent_turns WHERE id < ?{condition} ORDER BY id DESC LIMIT ?
            """, params)]

    def session_turns(self, session):
        with self.connection() as db:
            return [dict(row) for row in db.execute("""
                SELECT id, role, provider, model, elapsed_ms, success, prompt_sha256 FROM agent_turns
                WHERE session=? ORDER BY id
            """, (session,))]

    def agent_transcript(self, turn_id):
        with self.connection() as db:
            row = db.execute("SELECT transcript, prompt_sha256 FROM agent_turns WHERE id=?", (turn_id,)).fetchone()
        return {**_unpack(row[0]), "prompt_sha256": row["prompt_sha256"]} if row else None

    def save(self, kind, symbol, payload):
        record_id = uuid4().hex
        decision = (payload.get("decision") or {}).get("direction") if isinstance(payload, dict) else None
        with self.connection() as db:
            db.execute("INSERT INTO records (id, kind, symbol, created_at, payload, decision) VALUES (?, ?, ?, ?, ?, ?)", (
                record_id, kind, symbol, time.time_ns() // 1_000_000, _pack(payload), decision,
            ))
        return record_id

    def get_chatgpt_session(self, symbol: str) -> dict | None:
        sym = str(symbol or "").strip().upper()
        if not sym:
            return None
        with self.connection() as db:
            row = db.execute("SELECT * FROM chatgpt_symbol_sessions WHERE symbol=?", (sym,)).fetchone()
            return dict(row) if row else None

    def list_chatgpt_sessions(self) -> dict[str, dict]:
        with self.connection() as db:
            rows = db.execute("SELECT * FROM chatgpt_symbol_sessions ORDER BY symbol ASC").fetchall()
            out: dict[str, dict] = {}
            for row in rows:
                item = dict(row)
                hist = [
                    dict(h)
                    for h in db.execute(
                        "SELECT id, session_url, session_index, turns, status, reason, created_at, closed_at "
                        "FROM chatgpt_session_history WHERE symbol=? ORDER BY id DESC LIMIT 10",
                        (item["symbol"],),
                    )
                ]
                item["history"] = hist
                out[item["symbol"]] = item
            return out

    def set_chatgpt_project(self, symbol: str, project_url: str | None, *, project_name: str | None = None) -> dict:
        sym = str(symbol or "").strip().upper()
        now_ms = time.time_ns() // 1_000_000
        pname = (project_name or f"LCA - {sym}").strip() or f"LCA - {sym}"
        purl = str(project_url or "").strip() or None
        with self.connection() as db:
            existing = db.execute("SELECT * FROM chatgpt_symbol_sessions WHERE symbol=?", (sym,)).fetchone()
            if existing:
                # If project URL changed, close old active session so next turn starts fresh inside the new project.
                old_purl = existing["project_url"]
                reset_session = purl is not None and old_purl != purl
                if reset_session and existing["active_session_url"]:
                    db.execute(
                        "UPDATE chatgpt_session_history SET status='project_changed', reason=?, closed_at=? "
                        "WHERE symbol=? AND session_url=? AND status='active'",
                        ("Chuyển sang Project mới", now_ms, sym, existing["active_session_url"]),
                    )
                db.execute(
                    """
                    UPDATE chatgpt_symbol_sessions
                    SET project_name=?,
                        project_url=?,
                        active_session_url=CASE WHEN ? THEN NULL ELSE active_session_url END,
                        turns_in_session=CASE WHEN ? THEN 0 ELSE turns_in_session END,
                        updated_at=?
                    WHERE symbol=?
                    """,
                    (pname, purl, 1 if reset_session else 0, 1 if reset_session else 0, now_ms, sym),
                )
            else:
                db.execute(
                    """
                    INSERT INTO chatgpt_symbol_sessions (
                        symbol, project_name, project_url, active_session_url,
                        session_index, turns_in_session, total_turns, rotated_count, last_rotated_reason, updated_at
                    ) VALUES (?, ?, ?, NULL, 1, 0, 0, 0, NULL, ?)
                    """,
                    (sym, pname, purl, now_ms),
                )
            return dict(db.execute("SELECT * FROM chatgpt_symbol_sessions WHERE symbol=?", (sym,)).fetchone())

    def record_chatgpt_turn(
        self,
        symbol: str,
        session_url: str,
        *,
        project_url: str | None = None,
        project_name: str | None = None,
    ) -> dict:
        sym = str(symbol or "").strip().upper()
        now_ms = time.time_ns() // 1_000_000
        surl = str(session_url or "").strip()
        purl = str(project_url or "").strip() or None
        pname = (project_name or f"LCA - {sym}").strip() or f"LCA - {sym}"
        with self.connection() as db:
            existing = db.execute("SELECT * FROM chatgpt_symbol_sessions WHERE symbol=?", (sym,)).fetchone()
            if existing:
                eff_project_url = purl or existing["project_url"]
                eff_project_name = project_name.strip() if (project_name and project_name.strip()) else existing["project_name"]
                same_session = existing["active_session_url"] == surl
                turns_in_session = int(existing["turns_in_session"]) + 1 if same_session else 1
                total_turns = int(existing["total_turns"]) + 1
                session_index = int(existing["session_index"])
                db.execute(
                    """
                    UPDATE chatgpt_symbol_sessions
                    SET project_name=?, project_url=?, active_session_url=?,
                        turns_in_session=?, total_turns=?, updated_at=?
                    WHERE symbol=?
                    """,
                    (eff_project_name, eff_project_url, surl, turns_in_session, total_turns, now_ms, sym),
                )
                hist = db.execute(
                    "SELECT id FROM chatgpt_session_history WHERE symbol=? AND session_url=? AND status='active' ORDER BY id DESC LIMIT 1",
                    (sym, surl),
                ).fetchone()
                if hist:
                    db.execute(
                        "UPDATE chatgpt_session_history SET turns=?, project_url=? WHERE id=?",
                        (turns_in_session, eff_project_url, hist["id"]),
                    )
                else:
                    db.execute(
                        """
                        INSERT INTO chatgpt_session_history (
                            symbol, project_url, session_url, session_index, turns, status, reason, created_at, closed_at
                        ) VALUES (?, ?, ?, ?, ?, 'active', NULL, ?, NULL)
                        """,
                        (sym, eff_project_url, surl, session_index, turns_in_session, now_ms),
                    )
            else:
                db.execute(
                    """
                    INSERT INTO chatgpt_symbol_sessions (
                        symbol, project_name, project_url, active_session_url,
                        session_index, turns_in_session, total_turns, rotated_count, last_rotated_reason, updated_at
                    ) VALUES (?, ?, ?, ?, 1, 1, 1, 0, NULL, ?)
                    """,
                    (sym, pname, purl, surl, now_ms),
                )
                db.execute(
                    """
                    INSERT INTO chatgpt_session_history (
                        symbol, project_url, session_url, session_index, turns, status, reason, created_at, closed_at
                    ) VALUES (?, ?, ?, 1, 1, 'active', NULL, ?, NULL)
                    """,
                    (sym, purl, surl, now_ms),
                )
            return dict(db.execute("SELECT * FROM chatgpt_symbol_sessions WHERE symbol=?", (sym,)).fetchone())

    def rotate_chatgpt_session(self, symbol: str, reason: str) -> dict | None:
        """Close the current active session due to ChatGPT length/limit and prepare a new session inside the same Project."""
        sym = str(symbol or "").strip().upper()
        now_ms = time.time_ns() // 1_000_000
        with self.connection() as db:
            existing = db.execute("SELECT * FROM chatgpt_symbol_sessions WHERE symbol=?", (sym,)).fetchone()
            if not existing:
                return None
            if existing["active_session_url"]:
                db.execute(
                    """
                    UPDATE chatgpt_session_history
                    SET status='limit_reached', reason=?, closed_at=?
                    WHERE symbol=? AND session_url=? AND status='active'
                    """,
                    (reason, now_ms, sym, existing["active_session_url"]),
                )
            db.execute(
                """
                UPDATE chatgpt_symbol_sessions
                SET active_session_url=NULL,
                    session_index=session_index + 1,
                    turns_in_session=0,
                    rotated_count=rotated_count + 1,
                    last_rotated_reason=?,
                    updated_at=?
                WHERE symbol=?
                """,
                (reason, now_ms, sym),
            )
            return dict(db.execute("SELECT * FROM chatgpt_symbol_sessions WHERE symbol=?", (sym,)).fetchone())

    def clear_chatgpt_session(self, symbol: str | None = None, *, keep_project: bool = True) -> int:
        now_ms = time.time_ns() // 1_000_000
        with self.connection() as db:
            if symbol is None or not str(symbol).strip():
                if keep_project:
                    db.execute(
                        "UPDATE chatgpt_session_history SET status='reset', reason='Manual reset', closed_at=? WHERE status='active'",
                        (now_ms,),
                    )
                    cur = db.execute(
                        "UPDATE chatgpt_symbol_sessions SET active_session_url=NULL, turns_in_session=0, updated_at=?",
                        (now_ms,),
                    )
                    return cur.rowcount
                db.execute("DELETE FROM chatgpt_session_history")
                cur = db.execute("DELETE FROM chatgpt_symbol_sessions")
                return cur.rowcount
            sym = str(symbol).strip().upper()
            if keep_project:
                db.execute(
                    "UPDATE chatgpt_session_history SET status='reset', reason='Manual reset', closed_at=? WHERE symbol=? AND status='active'",
                    (now_ms, sym),
                )
                cur = db.execute(
                    "UPDATE chatgpt_symbol_sessions SET active_session_url=NULL, turns_in_session=0, updated_at=? WHERE symbol=?",
                    (now_ms, sym),
                )
                return cur.rowcount
            db.execute("DELETE FROM chatgpt_session_history WHERE symbol=?", (sym,))
            cur = db.execute("DELETE FROM chatgpt_symbol_sessions WHERE symbol=?", (sym,))
            return cur.rowcount

    def save_agent_qa_record(
        self,
        symbol: str,
        payload: dict,
        *,
        source: str,
        model: str,
        provider: str,
        role: str,
        started_at: int,
        elapsed_ms: int,
        transcript: dict,
    ) -> str:
        """Atomically persist an agent_qa record and its agent_turn transcript in one SQLite transaction."""
        record_id = uuid4().hex
        now_ms = time.time_ns() // 1_000_000
        session = f"qa-{record_id}"
        prompt_sha = hashlib.sha256(transcript["instructions"].encode()).hexdigest()
        with self.connection() as db:
            db.execute(
                "INSERT INTO records (id, kind, symbol, created_at, payload, decision) VALUES (?, ?, ?, ?, ?, ?)",
                (record_id, "agent_qa", symbol, now_ms, _pack(payload), None),
            )
            db.execute(
                """
                INSERT INTO agent_turns(session, symbol, source, model, provider, role, started_at,
                                        elapsed_ms, success, transcript, prompt_sha256)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session,
                    symbol,
                    source,
                    model,
                    provider,
                    role,
                    started_at,
                    elapsed_ms,
                    transcript["error"] is None,
                    _pack(transcript),
                    prompt_sha,
                ),
            )
        return record_id

    def history(self, kind, limit, offset=0, symbol="", decision=""):
        sym = (symbol or "").strip().upper()
        dec_filter = (decision or "").strip().upper()
        dec_expr = "COALESCE(decision, CASE WHEN typeof(payload) = 'text' THEN json_extract(payload, '$.decision.direction') END)"
        clauses = ["kind=?"]
        params: list[object] = [kind]
        if sym:
            clauses.append("symbol=?")
            params.append(sym)
        if dec_filter == "TRADE":
            clauses.append(f"{dec_expr} IN ('LONG', 'SHORT')")
        elif dec_filter in ("LONG", "SHORT", "NO TRADE"):
            clauses.append(f"{dec_expr}=?")
            params.append(dec_filter)
        where_sql = " AND ".join(clauses)
        cols = f"id, kind, symbol, created_at, {dec_expr} AS decision"
        if kind == "analysis":
            cols += ", payload"
        with self.connection() as db:
            rows = [
                dict(row)
                for row in db.execute(
                    f"SELECT {cols} FROM records WHERE {where_sql} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                    (*params, limit, offset),
                )
            ]
        if kind == "analysis":
            for item in rows:
                raw_payload = item.pop("payload", None)
                try:
                    payload = _unpack(raw_payload) if raw_payload is not None else {}
                except (ValueError, zlib.error, TypeError):
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {}
                summary = str(payload.get("summary") or "").strip()
                if len(summary) > 140:
                    summary = summary[:137].rstrip() + "…"
                item["decision_mode"] = payload.get("decision_mode") or "deterministic"
                item["model"] = payload.get("model") or "Deterministic Core"
                regime = payload.get("regime")
                item["regime"] = regime.get("regime") if isinstance(regime, dict) else None
                item["summary"] = summary
        return rows

    def latest_analysis_summary(self, symbols: list[str] | tuple[str, ...]) -> list[dict]:
        """Return the latest saved analysis summary row for each requested symbol (hydrates /api/automation)."""
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in symbols:
            sym = str(raw or "").strip().upper()
            if sym and sym not in seen:
                seen.add(sym)
                cleaned.append(sym)
        if not cleaned:
            return []
        rows_out: list[dict] = []
        with self.connection() as db:
            for sym in cleaned:
                row = db.execute(
                    "SELECT id, symbol, created_at, payload, decision FROM records "
                    "WHERE kind='analysis' AND symbol=? ORDER BY created_at DESC, id DESC LIMIT 1",
                    (sym,),
                ).fetchone()
                if not row:
                    continue
                try:
                    payload = _unpack(row["payload"]) if row["payload"] is not None else {}
                except (ValueError, zlib.error, TypeError):
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {}
                decision_obj = payload.get("decision") if isinstance(payload.get("decision"), dict) else {}
                regime_obj = payload.get("regime") if isinstance(payload.get("regime"), dict) else {}
                plans_obj = payload.get("plans") if isinstance(payload.get("plans"), dict) else {}
                direction = decision_obj.get("direction") or row["decision"] or "NO TRADE"
                summary = str(payload.get("summary") or "").strip()
                if not summary:
                    issues = decision_obj.get("unresolved_issues") or []
                    summary = "; ".join(str(x) for x in issues) if isinstance(issues, list) else ""
                rows_out.append({
                    "symbol": sym,
                    "id": row["id"],
                    "direction": direction,
                    "decision_mode": payload.get("decision_mode") or "deterministic",
                    "model": payload.get("model") or "Deterministic Core",
                    "regime": regime_obj.get("regime"),
                    "risk_reward": decision_obj.get("risk_reward"),
                    "confidence": decision_obj.get("confidence"),
                    "plans_count": len(plans_obj),
                    "duration_ms": payload.get("duration_ms"),
                    "summary": summary,
                    "expires_at": decision_obj.get("expires_at"),
                    "telegram": "—",
                    "created_at": row["created_at"],
                })
        return rows_out

    def get(self, record_id):
        with self.connection() as db:
            row = db.execute("SELECT id, kind, symbol, created_at, payload FROM records WHERE id=?", (record_id,)).fetchone()
        return {**dict(row), "payload": _unpack(row["payload"])} if row else None

    def finish_alert(self, record_id, payload):
        with self.connection() as db:
            db.execute("UPDATE records SET payload=? WHERE id=? AND kind='alert'", (
                _pack(payload), record_id,
            ))

    def delete_record(self, record_id: str, *, kind: str) -> bool:
        with self.connection() as db:
            cur = db.execute("DELETE FROM records WHERE id=? AND kind=?", (record_id, kind))
            if cur.rowcount > 0 and kind == "agent_qa":
                db.execute("DELETE FROM agent_turns WHERE session=?", (f"qa-{record_id}",))
            return cur.rowcount > 0

    def settings(self):
        with self.connection() as db:
            row = db.execute("SELECT payload FROM local_settings WHERE id=1").fetchone()
        return json.loads(row[0]) if row else {}

    def save_settings(self, settings):
        with self.connection() as db:
            db.execute("INSERT OR REPLACE INTO local_settings VALUES (1, ?)", (
                json.dumps(settings, allow_nan=False),
            ))

    def skill_flags(self):
        with self.connection() as db:
            return {row[0]: bool(row[1]) for row in db.execute("SELECT name, enabled FROM skill_flags")}

    def set_skill_flag(self, name, enabled):
        with self.connection() as db:
            db.execute("INSERT OR REPLACE INTO skill_flags VALUES (?, ?)", (name, enabled))

    def telegram_offset(self):
        with self.connection() as db:
            row = db.execute("SELECT last_update_id FROM telegram_state WHERE id=1").fetchone()
        return int(row[0]) if row else 0

    def set_telegram_offset(self, update_id):
        with self.connection() as db:
            db.execute("INSERT OR REPLACE INTO telegram_state VALUES (1, ?)", (int(update_id),))

    def get_sleeves(self) -> dict | None:
        with self.connection() as db:
            row = db.execute("SELECT payload FROM capital_sleeves WHERE id=1").fetchone()
        return json.loads(row["payload"]) if row else None

    def save_sleeves(self, sleeves: dict) -> dict:
        now = time.time_ns() // 1_000_000
        raw = json.dumps(sleeves, ensure_ascii=False, allow_nan=False)
        with self.connection() as db:
            db.execute(
                "INSERT OR REPLACE INTO capital_sleeves(id, payload, updated_at) VALUES (1, ?, ?)",
                (raw, now),
            )
        return sleeves

    def clear_sleeves(self) -> None:
        with self.connection() as db:
            db.execute("DELETE FROM capital_sleeves WHERE id=1")

    def sleeve_closed_stats(self, now_ms: int) -> list[dict]:
        from decimal import Decimal, InvalidOperation

        day_start = now_ms - now_ms % 86_400_000
        grouped: dict[tuple[str | None, str], dict] = {}
        with self.connection() as db:
            rows = db.execute(
                "SELECT sleeve, symbol, realized_pnl, closed_at FROM trader_positions WHERE status='CLOSED'"
            ).fetchall()
        for row in rows:
            key = (row["sleeve"], row["symbol"])
            bucket = grouped.get(key)
            if bucket is None:
                bucket = {
                    "sleeve": row["sleeve"],
                    "symbol": row["symbol"],
                    "closed_count": 0,
                    "wins": 0,
                    "total_realized": Decimal("0"),
                    "realized_today": Decimal("0"),
                }
                grouped[key] = bucket
            bucket["closed_count"] += 1
            raw_pnl = row["realized_pnl"]
            try:
                pnl = Decimal(str(raw_pnl)) if raw_pnl is not None else Decimal("0")
                if not pnl.is_finite():
                    pnl = Decimal("0")
            except (InvalidOperation, ValueError, TypeError):
                pnl = Decimal("0")
            if pnl > 0:
                bucket["wins"] += 1
            bucket["total_realized"] += pnl
            if (row["closed_at"] or 0) >= day_start:
                bucket["realized_today"] += pnl
        return [
            {
                **bucket,
                "total_realized": str(bucket["total_realized"]),
                "realized_today": str(bucket["realized_today"]),
            }
            for bucket in grouped.values()
        ]

    def closed_positions_for_metrics(self) -> list[dict]:
        with self.connection() as db:
            rows = db.execute(
                "SELECT id, symbol, sleeve, realized_pnl, opened_at, closed_at FROM trader_positions "
                "WHERE status='CLOSED' ORDER BY closed_at ASC, rowid ASC"
            ).fetchall()
        return [dict(row) for row in rows]

    def portfolio_snapshot(self, now_ms: int) -> dict:
        """Read account, open positions, and closed stats within a single consistent SQLite transaction."""
        from decimal import Decimal, InvalidOperation

        day_start = now_ms - now_ms % 86_400_000
        with self.connection() as db:
            db.execute("BEGIN")
            acc_row = db.execute("SELECT * FROM trader_account WHERE id=1").fetchone()
            if not acc_row:
                account = self.trader_account()
            else:
                d = dict(acc_row)
                account = {**d, "auto_trade": bool(d["auto_trade"]), "kill_switch": bool(d.get("kill_switch", 0))}
            open_rows = [
                dict(row) for row in db.execute(
                    "SELECT * FROM trader_positions WHERE status='OPEN' ORDER BY opened_at DESC"
                ).fetchall()
            ]
            closed_rows = [
                dict(row) for row in db.execute(
                    "SELECT id, symbol, sleeve, realized_pnl, opened_at, closed_at FROM trader_positions "
                    "WHERE status='CLOSED' ORDER BY closed_at ASC, rowid ASC"
                ).fetchall()
            ]
            sleeves_row = db.execute("SELECT payload FROM capital_sleeves WHERE id=1").fetchone()
            sleeves_cfg = json.loads(sleeves_row["payload"]) if sleeves_row else None

        grouped: dict[tuple[str | None, str], dict] = {}
        for row in closed_rows:
            key = (row["sleeve"], row["symbol"])
            bucket = grouped.get(key)
            if bucket is None:
                bucket = {
                    "sleeve": row["sleeve"],
                    "symbol": row["symbol"],
                    "closed_count": 0,
                    "wins": 0,
                    "total_realized": Decimal("0"),
                    "realized_today": Decimal("0"),
                }
                grouped[key] = bucket
            bucket["closed_count"] += 1
            try:
                pnl = Decimal(str(row["realized_pnl"])) if row["realized_pnl"] is not None else Decimal("0")
                if not pnl.is_finite():
                    pnl = Decimal("0")
            except (InvalidOperation, ValueError, TypeError):
                pnl = Decimal("0")
            if pnl > 0:
                bucket["wins"] += 1
            bucket["total_realized"] += pnl
            if (row["closed_at"] or 0) >= day_start:
                bucket["realized_today"] += pnl

        sleeve_agg = [
            {**b, "total_realized": str(b["total_realized"]), "realized_today": str(b["realized_today"])}
            for b in grouped.values()
        ]
        return {
            "account": account,
            "open_positions": open_rows,
            "closed_metrics": closed_rows,
            "sleeve_closed_agg": sleeve_agg,
            "sleeves_cfg": sleeves_cfg,
        }

    def get_notification_tracker(self, tracker_key: str) -> dict | None:
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM telegram_notification_tracker WHERE tracker_key=?",
                (tracker_key,),
            ).fetchone()
        return dict(row) if row else None

    def upsert_notification_tracker(
        self,
        tracker_key: str,
        *,
        symbol: str,
        channel: str,
        event_type: str,
        fingerprint: str,
        source_id: str,
        expires_at: int | None = None,
        sent_at: int | None = None,
    ) -> None:
        now = int(sent_at if sent_at is not None else time.time_ns() // 1_000_000)
        with self.connection() as db:
            db.execute("""
                INSERT OR REPLACE INTO telegram_notification_tracker (
                    tracker_key, symbol, channel, event_type, fingerprint,
                    source_id, expires_at, sent_at, suppressed_count, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """, (
                tracker_key, symbol, channel, event_type, fingerprint,
                source_id, expires_at, now, now,
            ))

    def bump_notification_suppressed(self, tracker_key: str, seen_at: int | None = None) -> None:
        now = int(seen_at if seen_at is not None else time.time_ns() // 1_000_000)
        with self.connection() as db:
            db.execute(
                "UPDATE telegram_notification_tracker SET suppressed_count = suppressed_count + 1, last_seen_at = ? WHERE tracker_key = ?",
                (now, tracker_key),
            )

    def list_notification_trackers(self) -> list[dict]:
        with self.connection() as db:
            return [
                dict(row)
                for row in db.execute("SELECT * FROM telegram_notification_tracker ORDER BY last_seen_at DESC")
            ]

    def upsert_subscriber(self, chat_id, chat_type="private", username="", display_name="", active=True):
        now = time.time_ns() // 1_000_000
        chat_id = str(chat_id)
        flag = int(bool(active))
        with self.connection() as db:
            existing = db.execute(
                "SELECT subscribed_at, active FROM telegram_subscribers WHERE chat_id=?", (chat_id,)
            ).fetchone()
            if existing:
                db.execute("""
                    UPDATE telegram_subscribers
                    SET chat_type=?, username=CASE WHEN ?!='' THEN ? ELSE username END,
                        display_name=CASE WHEN ?!='' THEN ? ELSE display_name END,
                        active=?, notify_analysis=?, notify_trader=?, last_seen_at=?
                    WHERE chat_id=?
                """, (chat_type, username, username, display_name, display_name, flag, flag, flag, now, chat_id))
                return False
            db.execute("""
                INSERT INTO telegram_subscribers (
                    chat_id, chat_type, username, display_name, active,
                    notify_analysis, notify_trader, subscribed_at, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (chat_id, chat_type, username, display_name, flag, flag, flag, now, now))
            return True

    def set_subscriber_active(self, chat_id, active=None, *, notify_analysis=None, notify_trader=None):
        chat_id = str(chat_id)
        with self.connection() as db:
            row = db.execute(
                "SELECT active, notify_analysis, notify_trader FROM telegram_subscribers WHERE chat_id=?",
                (chat_id,),
            ).fetchone()
            if not row:
                return False
            na = int(bool(row["notify_analysis"])) if notify_analysis is None else int(bool(notify_analysis))
            nt = int(bool(row["notify_trader"])) if notify_trader is None else int(bool(notify_trader))
            if active is not None and notify_analysis is None and notify_trader is None:
                na = nt = int(bool(active))
            act = int(bool(na or nt)) if (notify_analysis is not None or notify_trader is not None) else int(bool(active))
            cur = db.execute("""
                UPDATE telegram_subscribers
                SET active=?, notify_analysis=?, notify_trader=?
                WHERE chat_id=?
            """, (act, na, nt, chat_id))
            return cur.rowcount > 0

    def set_all_subscribers_active(self, active=None, *, notify_analysis=None, notify_trader=None):
        with self.connection() as db:
            if notify_analysis is not None or notify_trader is not None:
                if notify_analysis is not None:
                    db.execute("UPDATE telegram_subscribers SET notify_analysis=?", (int(bool(notify_analysis)),))
                if notify_trader is not None:
                    db.execute("UPDATE telegram_subscribers SET notify_trader=?", (int(bool(notify_trader)),))
                cur = db.execute("""
                    UPDATE telegram_subscribers
                    SET active = CASE WHEN notify_analysis = 1 OR notify_trader = 1 THEN 1 ELSE 0 END
                """)
                return cur.rowcount
            flag = int(bool(active))
            cur = db.execute(
                "UPDATE telegram_subscribers SET active=?, notify_analysis=?, notify_trader=?",
                (flag, flag, flag),
            )
            return cur.rowcount

    def delete_subscriber(self, chat_id):
        with self.connection() as db:
            cur = db.execute("DELETE FROM telegram_subscribers WHERE chat_id=?", (str(chat_id),))
            return cur.rowcount > 0

    def list_subscribers(self, active_only=False):
        sql = "SELECT * FROM telegram_subscribers"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY subscribed_at DESC"
        with self.connection() as db:
            return [{
                **dict(row),
                "active": bool(row["active"]),
                "notify_analysis": bool(row["notify_analysis"]) if "notify_analysis" in row.keys() else bool(row["active"]),
                "notify_trader": bool(row["notify_trader"]) if "notify_trader" in row.keys() else bool(row["active"]),
            } for row in db.execute(sql)]

    def trader_account(self):
        with self.connection() as db:
            row = db.execute("SELECT * FROM trader_account WHERE id=1").fetchone()
            if row:
                data = dict(row)
                return {**data, "auto_trade": bool(data["auto_trade"]), "kill_switch": bool(data.get("kill_switch", 0))}
            now = time.time_ns() // 1_000_000
            db.execute("""
                INSERT OR IGNORE INTO trader_account (id, initial_capital, cash, risk_pct, leverage, fee_bps, auto_trade, updated_at)
                VALUES (1, 1000.0, 1000.0, 1.0, 1.0, 5.0, 1, ?)
            """, (now,))
            row = db.execute("SELECT * FROM trader_account WHERE id=1").fetchone()
            data = dict(row)
            return {**data, "auto_trade": bool(data["auto_trade"]), "kill_switch": bool(data.get("kill_switch", 0))}

    def trader_backup(self):
        self.trader_account()
        with self.connection() as db:
            db.execute("BEGIN")
            account = dict(db.execute("SELECT * FROM trader_account WHERE id=1").fetchone())
            account["auto_trade"] = bool(account["auto_trade"])
            account["kill_switch"] = bool(account.get("kill_switch", 0))
            positions = db.execute("SELECT * FROM trader_positions ORDER BY opened_at, id").fetchall()
            return TraderBackup(
                format="local-crypto-analyst-trader",
                version=1,
                exported_at=time.time_ns() // 1_000_000,
                account=BackupAccount(**account),
                positions=[BackupPosition(**dict(row)) for row in positions],
            )

    def restore_trader(self, backup: TraderBackup):
        account = backup.account.model_dump()
        account_columns = ", ".join(account)
        account_params = ", ".join(f":{column}" for column in account)
        position_columns = ", ".join(BackupPosition.model_fields)
        position_params = ", ".join(f":{column}" for column in BackupPosition.model_fields)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM trader_positions")
            db.execute(
                f"INSERT OR REPLACE INTO trader_account ({account_columns}) VALUES ({account_params})",
                account,
            )
            db.executemany(
                f"INSERT INTO trader_positions ({position_columns}) VALUES ({position_params})",
                (position.model_dump() for position in backup.positions),
            )

    def save_trader_account(
        self, initial_capital, cash, risk_pct, leverage, fee_bps, auto_trade,
        *, risk_profile="balanced", max_risk_pct=1.5, max_leverage=3.0,
    ):
        self.trader_account()
        now = time.time_ns() // 1_000_000
        with self.connection() as db:
            db.execute("""
                UPDATE trader_account
                SET initial_capital=?, cash=?, risk_pct=?, leverage=?, fee_bps=?, auto_trade=?,
                    updated_at=?, risk_profile=?, max_risk_pct=?, max_leverage=?
                WHERE id=1
            """, (float(initial_capital), float(cash), float(risk_pct), float(leverage),
                  float(fee_bps), int(bool(auto_trade)), now,
                  str(risk_profile), float(max_risk_pct), float(max_leverage)))
        return self.trader_account()

    def configure_trader_account(self, capital, auto_trade, reset, profile, max_risk, max_leverage, slippage_bps=None):
        self.trader_account()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            account = db.execute("SELECT * FROM trader_account WHERE id=1").fetchone()
            cash = capital if reset else account["cash"] + (capital - account["initial_capital"])
            if cash < 0:
                raise ValueError("Khoản rút vượt quá số dư khả dụng")
            if reset:
                db.execute("DELETE FROM trader_positions")
            db.execute("""
                UPDATE trader_account SET initial_capital=?, cash=?, auto_trade=?,
                    risk_profile=COALESCE(?, risk_profile), max_risk_pct=COALESCE(?, max_risk_pct),
                    max_leverage=COALESCE(?, max_leverage), slippage_bps=COALESCE(?, slippage_bps), updated_at=? WHERE id=1
            """, (capital, cash, auto_trade, profile, max_risk, max_leverage, slippage_bps, time.time_ns() // 1_000_000))
            row = db.execute("SELECT * FROM trader_account WHERE id=1").fetchone()
            data = dict(row)
            return {**data, "auto_trade": bool(data["auto_trade"]), "kill_switch": bool(data.get("kill_switch", 0))}

    def set_kill_switch(self, active: bool, reason: str | None = None):
        self.trader_account()
        now = time.time_ns() // 1_000_000
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if active:
                db.execute(
                    "UPDATE trader_account SET kill_switch=1, kill_switch_reason=?, kill_switch_at=?, auto_trade=0, updated_at=? WHERE id=1",
                    (reason or "Manual Kill Switch", now, now),
                )
            else:
                db.execute(
                    "UPDATE trader_account SET kill_switch=0, kill_switch_reason=NULL, kill_switch_at=NULL, updated_at=? WHERE id=1",
                    (now,),
                )
            row = db.execute("SELECT * FROM trader_account WHERE id=1").fetchone()
            data = dict(row)
            return {**data, "auto_trade": bool(data["auto_trade"]), "kill_switch": bool(data.get("kill_switch", 0))}

    def closed_stats(self, now_ms):
        day_start = now_ms - now_ms % 86_400_000
        with self.connection() as db:
            row = db.execute("""
                WITH closed AS (
                    SELECT realized_pnl, closed_at,
                        COUNT(CASE WHEN COALESCE(realized_pnl, 0) >= 0 THEN 1 END)
                            OVER (ORDER BY closed_at DESC, rowid DESC ROWS UNBOUNDED PRECEDING) AS nonlosses
                    FROM trader_positions WHERE status='CLOSED'
                )
                SELECT COUNT(*) AS closed_count, COUNT(CASE WHEN realized_pnl > 0 THEN 1 END) AS wins,
                    TOTAL(realized_pnl) AS realized_pnl,
                    TOTAL(CASE WHEN closed_at >= ? THEN realized_pnl END) AS realized_today,
                    COUNT(CASE WHEN nonlosses=0 AND closed_at IS NOT NULL THEN 1 END) AS losing_streak,
                    MAX(CASE WHEN nonlosses=0 THEN closed_at END) AS last_loss_at
                FROM closed
            """, (day_start,)).fetchone()
            return dict(row)

    @staticmethod
    def _entry_conflict(db, analysis_id, symbol, confirmation_at):
        return db.execute("""
            SELECT 1 FROM trader_positions
            WHERE analysis_id=? OR (symbol=? AND (status='OPEN' OR confirmation_at=?))
        """, (analysis_id, symbol, confirmation_at)).fetchone() is not None

    def has_entry_conflict(self, analysis_id, symbol, confirmation_at):
        with self.connection() as db:
            return self._entry_conflict(db, analysis_id, symbol, confirmation_at)

    def reserve_intent(self, analysis_id, symbol, direction, client_order_id, confirmation_at):
        """Durably record an entry before it is sent. False means it must not be sent."""
        now = time.time_ns() // 1_000_000
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if self._entry_conflict(db, analysis_id, symbol, confirmation_at) or db.execute(
                "SELECT 1 FROM order_intents WHERE analysis_id=? OR (symbol=? AND status='PENDING')",
                (analysis_id, symbol),
            ).fetchone():
                return False
            db.execute(
                "INSERT INTO order_intents VALUES (?, ?, ?, ?, 'PENDING', NULL, ?, ?)",
                (analysis_id, symbol, direction, client_order_id, now, now),
            )
        return True

    def finish_intent(self, analysis_id, status, note=None):
        with self.connection() as db:
            db.execute(
                "UPDATE order_intents SET status=?, note=?, updated_at=? WHERE analysis_id=?",
                (status, note, time.time_ns() // 1_000_000, analysis_id),
            )

    def release_intent(self, analysis_id):
        """Forget an intent only when nothing was sent to the exchange."""
        with self.connection() as db:
            db.execute("DELETE FROM order_intents WHERE analysis_id=? AND status='PENDING'", (analysis_id,))

    def pending_intents(self):
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM order_intents WHERE status='PENDING' ORDER BY created_at"
            )]

    def update_position_stop(self, pos_id, *, stop, sl_order_id, risk_amount):
        with self.connection() as db:
            db.execute("""
                UPDATE trader_positions SET stop=?, sl_order_id=COALESCE(?, sl_order_id), risk_amount=?
                WHERE id=? AND status='OPEN'
            """, (float(stop), sl_order_id, float(risk_amount), pos_id))
        return self.get_position(pos_id)

    def create_position(self, pos, *, risk_pct, fee_bps, force):
        pos_id = uuid4().hex
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if self._entry_conflict(db, pos["analysis_id"], pos["symbol"], pos["confirmation_at"]):
                return None
            debit = pos["margin"] + pos["entry_fee"]
            updated = db.execute("""
                UPDATE trader_account SET cash=cash-?, risk_pct=?, leverage=?, updated_at=?
                WHERE id=1 AND cash >= ? AND fee_bps=? AND (auto_trade=1 OR ?) AND COALESCE(kill_switch, 0)=0
            """, (debit, risk_pct, pos["leverage"], pos["opened_at"], debit, fee_bps, force))
            if not updated.rowcount:
                return None
            db.execute("""
                INSERT INTO trader_positions (
                    id, analysis_id, symbol, direction, status, entry, stop, target,
                    quantity, margin, leverage, entry_fee, opened_at, confirmation_at,
                    confirmation_close, risk_reward, mark_event_at,
                    risk_pct, risk_amount, risk_profile,
                    planned_entry, planned_rr, tp1,
                    initial_quantity, initial_stop, initial_margin, initial_risk_amount,
                    strategy, confidence_score, confidence_label,
                    execution_mode, exchange_order_id, sl_order_id, tp_order_id, tp1_order_id, sleeve
                ) VALUES (?, ?, ?, ?, 'OPEN', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                pos_id, pos["analysis_id"], pos["symbol"], pos["direction"],
                pos["entry"], pos["stop"], pos["target"], pos["quantity"],
                pos["margin"], pos["leverage"], pos["entry_fee"], pos["opened_at"],
                pos["confirmation_at"], pos["confirmation_close"], pos["risk_reward"], pos["mark_event_at"],
                pos.get("risk_pct", risk_pct), pos.get("risk_amount"), pos.get("risk_profile"),
                pos.get("planned_entry", pos["entry"]), pos.get("planned_rr"), pos.get("tp1"),
                pos.get("initial_quantity", pos["quantity"]), pos.get("initial_stop", pos["stop"]),
                pos.get("initial_margin", pos["margin"]), pos.get("initial_risk_amount", pos.get("risk_amount")),
                pos.get("strategy"), pos.get("confidence_score"), pos.get("confidence_label"),
                pos.get("execution_mode", "paper"), pos.get("exchange_order_id"),
                pos.get("sl_order_id"), pos.get("tp_order_id"), pos.get("tp1_order_id"),
                pos.get("sleeve"),
            ))
        return self.get_position(pos_id)

    def update_position_orders(self, pos_id: str, *, sl_order_id=None, tp_order_id=None, tp1_order_id=None):
        with self.connection() as db:
            db.execute("""
                UPDATE trader_positions
                SET sl_order_id=COALESCE(?, sl_order_id),
                    tp_order_id=COALESCE(?, tp_order_id),
                    tp1_order_id=COALESCE(?, tp1_order_id)
                WHERE id=?
            """, (sl_order_id, tp_order_id, tp1_order_id, pos_id))
        return self.get_position(pos_id)

    def apply_tp1_partial_close(
        self,
        pos_id,
        *,
        tp1_price,
        closed_qty,
        remaining_qty,
        remaining_margin,
        new_stop,
        remaining_risk_amount,
        tp1_exit_fee,
        tp1_realized_pnl,
        cash_return,
        hit_at,
    ):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute("""
                UPDATE trader_positions
                SET quantity=?, margin=?, stop=?, risk_amount=?,
                    tp1_hit=1, tp1_hit_at=?, tp1_price=?, tp1_closed_qty=?,
                    tp1_exit_fee=?, tp1_realized_pnl=?, tp1_cash_return=?
                WHERE id=? AND status='OPEN' AND tp1_hit=0
            """, (
                float(remaining_qty), float(remaining_margin), float(new_stop),
                float(remaining_risk_amount), int(hit_at), float(tp1_price),
                float(closed_qty), float(tp1_exit_fee), float(tp1_realized_pnl),
                float(cash_return), pos_id,
            ))
            if not updated.rowcount:
                return None
            db.execute(
                "UPDATE trader_account SET cash=cash+?, updated_at=? WHERE id=1",
                (float(cash_return), int(hit_at)),
            )
        return self.get_position(pos_id)

    def get_position(self, pos_id):
        with self.connection() as db:
            row = db.execute("SELECT * FROM trader_positions WHERE id=?", (pos_id,)).fetchone()
        return dict(row) if row else None

    def list_positions(self, status=None, limit=50):
        with self.connection() as db:
            if status:
                order = "closed_at" if status == "CLOSED" else "opened_at"
                rows = db.execute(
                    f"SELECT * FROM trader_positions WHERE status=? ORDER BY {order} DESC, rowid DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM trader_positions ORDER BY opened_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]

    def claim_close(self, client_id):
        with self.connection() as db:
            return bool(db.execute("INSERT OR IGNORE INTO close_intents VALUES (?)", (client_id,)).rowcount)

    def release_close(self, client_id):
        with self.connection() as db:
            db.execute("DELETE FROM close_intents WHERE client_order_id=?", (client_id,))

    def close_position(
        self, pos_id, exit_price, exit_fee, realized_pnl, close_reason, cash_return,
        *, close_analysis_id=None, close_note=None,
    ):
        now = time.time_ns() // 1_000_000
        with self.connection() as db:
            updated = db.execute("""
                UPDATE trader_positions
                SET status='CLOSED', exit_price=?, exit_fee=?, realized_pnl=?+funding_net,
                    close_reason=?, closed_at=?, close_analysis_id=?, close_note=?
                WHERE id=? AND status='OPEN'
            """, (float(exit_price), float(exit_fee), float(realized_pnl), close_reason, now,
                  close_analysis_id, close_note, pos_id))
            if not updated.rowcount:
                return None
            db.execute("UPDATE trader_account SET cash=cash+?, updated_at=? WHERE id=1", (cash_return, now))
        return self.get_position(pos_id)

    def clear_positions(self):
        with self.connection() as db:
            db.execute("DELETE FROM trader_positions")

    def save_entry_check(self, analysis_id, reason, terminal):
        with self.connection() as db:
            db.execute("INSERT OR REPLACE INTO entry_checks VALUES (?, ?, ?)", (analysis_id, reason, terminal))

    def executions(self, ids):
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        with self.connection() as db:
            checks = {row["analysis_id"]: {"reason": row["reason"], "terminal": bool(row["terminal"])}
                      for row in db.execute(f"SELECT * FROM entry_checks WHERE analysis_id IN ({placeholders})", ids)}
            for row in db.execute(f"""SELECT analysis_id, status, close_reason, entry, exit_price
                                      FROM trader_positions WHERE analysis_id IN ({placeholders})""", ids):
                checks[row["analysis_id"]] = dict(row)
        return checks

    def recent_signals(self, limit=15, *, since=0):
        with self.connection() as db:
            rows = db.execute("""
                SELECT id, symbol, created_at, payload
                FROM records
                WHERE kind='analysis' AND created_at >= ?
                  AND COALESCE(decision, CASE WHEN typeof(payload)='text' THEN json_extract(payload, '$.decision.direction') END) IN ('LONG', 'SHORT')
                ORDER BY created_at DESC LIMIT ?
            """, (since, limit)).fetchall()
        output = []
        for row in rows:
            payload = _unpack(row["payload"])
            d = payload.get("decision") or {}
            if d.get("direction") in ("LONG", "SHORT") and d.get("entry") and d.get("stop") and d.get("target"):
                output.append({
                    "id": row["id"],
                    "symbol": row["symbol"],
                    "created_at": row["created_at"],
                    "direction": d["direction"],
                    "entry": d["entry"],
                    "stop": d["stop"],
                    "target": d["target"],
                    "tp1": d.get("tp1"),
                    "tp2": d.get("tp2", d.get("target")),
                    "risk_reward": d.get("risk_reward"),
                    "confidence": d.get("confidence"),
                    "entry_condition": d.get("entry_condition"),
                    "confirmation_at": d.get("confirmation_at"),
                    "expires_at": d.get("expires_at"),
                })
        return output

    def latest_analysis(self, symbol: str):
        sym = (symbol or "").strip().upper()
        with self.connection() as db:
            row = db.execute("""
                SELECT id, symbol, created_at, decision, payload
                FROM records
                WHERE kind='analysis' AND symbol=?
                ORDER BY created_at DESC, rowid DESC LIMIT 1
            """, (sym,)).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "symbol": row["symbol"],
            "created_at": row["created_at"],
            "decision": row["decision"],
            "payload": _unpack(row["payload"]),
        }

    def recent_symbol_signals(self, symbol: str, limit: int = 10):
        sym = (symbol or "").strip().upper()
        with self.connection() as db:
            rows = db.execute("""
                SELECT id, symbol, created_at, payload
                FROM records
                WHERE kind='analysis' AND symbol=?
                  AND COALESCE(decision, CASE WHEN typeof(payload)='text' THEN json_extract(payload, '$.decision.direction') END) IN ('LONG', 'SHORT')
                ORDER BY created_at DESC, rowid DESC LIMIT ?
            """, (sym, limit)).fetchall()
        output = []
        for row in rows:
            payload = _unpack(row["payload"])
            d = payload.get("decision") or {}
            if d.get("direction") in ("LONG", "SHORT") and d.get("entry") and d.get("stop") and d.get("target"):
                output.append({
                    "id": row["id"],
                    "symbol": row["symbol"],
                    "created_at": row["created_at"],
                    "direction": d["direction"],
                    "entry": d["entry"],
                    "stop": d["stop"],
                    "target": d["target"],
                    "confirmation_at": d.get("confirmation_at"),
                    "expires_at": d.get("expires_at"),
                    "trigger_kind": d.get("trigger_kind"),
                })
        return output

    def add_log(self, symbol, stage, message, level="INFO"):
        now = time.time_ns() // 1_000_000
        sym = (symbol or "SYSTEM").strip().upper()
        with self.connection() as db:
            db.execute(
                "INSERT INTO process_logs (created_at, symbol, stage, level, message) VALUES (?, ?, ?, ?, ?)",
                (now, sym, stage, level, str(message)[:1000]),
            )
            db.execute(
                "DELETE FROM process_logs WHERE id <= (SELECT MAX(id) - 2000 FROM process_logs)"
            )

    def list_logs(self, symbol="", limit=150):
        sym = symbol.strip().upper()
        with self.connection() as db:
            symbols = [row[0] for row in db.execute(
                "SELECT DISTINCT symbol FROM process_logs ORDER BY symbol ASC"
            )]
            if sym:
                rows = db.execute(
                    "SELECT id, created_at, symbol, stage, level, message FROM process_logs "
                    "WHERE symbol=? ORDER BY id DESC LIMIT ?",
                    (sym, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT id, created_at, symbol, stage, level, message FROM process_logs "
                    "ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return {"symbols": symbols, "logs": [dict(r) for r in rows]}

    def clear_logs(self):
        with self.connection() as db:
            db.execute("DELETE FROM process_logs")
