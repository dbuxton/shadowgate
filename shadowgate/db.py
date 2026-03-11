"""
shadowgate database layer — SQLite via stdlib sqlite3.

Tables:
  slots       — the two deployment slots (current / shadow)
  requests    — every proxied request + responses from both slots
  divergences — requests where current vs shadow differed meaningfully
  events      — audit log (deploys, promotions, rollbacks)
"""

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

DB_PATH = Path("shadowgate.db")


def set_db_path(path: Path) -> None:
    global DB_PATH
    DB_PATH = path


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS slots (
                id              INTEGER PRIMARY KEY,
                name            TEXT NOT NULL UNIQUE,   -- 'current' or 'shadow'
                model           TEXT NOT NULL,
                base_url        TEXT NOT NULL,
                api_key_env     TEXT NOT NULL,           -- env var name holding the key
                system_prompt   TEXT,                    -- override system prompt (NULL = passthrough)
                active          INTEGER NOT NULL DEFAULT 1,
                created_at      INTEGER NOT NULL,
                updated_at      INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS requests (
                id              INTEGER PRIMARY KEY,
                request_id      TEXT NOT NULL UNIQUE,   -- UUID per incoming request
                ts              INTEGER NOT NULL,
                endpoint        TEXT NOT NULL,           -- e.g. /v1/chat/completions
                payload_hash    TEXT NOT NULL,           -- sha256 of stripped request body
                payload_json    TEXT NOT NULL,           -- full request body

                -- current slot response
                cur_model       TEXT,
                cur_status      INTEGER,
                cur_response    TEXT,
                cur_latency_ms  INTEGER,
                cur_tokens_in   INTEGER,
                cur_tokens_out  INTEGER,
                cur_error       TEXT,

                -- shadow slot response (NULL if shadow inactive)
                shd_model       TEXT,
                shd_status      INTEGER,
                shd_response    TEXT,
                shd_latency_ms  INTEGER,
                shd_tokens_in   INTEGER,
                shd_tokens_out  INTEGER,
                shd_error       TEXT,

                -- comparison result
                similarity      REAL,   -- 0.0-1.0, NULL if no shadow
                tool_match      INTEGER, -- 1/0/NULL
                diverged        INTEGER NOT NULL DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_requests_ts ON requests(ts DESC);
            CREATE INDEX IF NOT EXISTS idx_requests_diverged ON requests(diverged);

            CREATE TABLE IF NOT EXISTS divergences (
                id              INTEGER PRIMARY KEY,
                request_id      TEXT NOT NULL REFERENCES requests(request_id),
                ts              INTEGER NOT NULL,
                similarity      REAL NOT NULL,
                cur_response    TEXT NOT NULL,
                shd_response    TEXT NOT NULL,
                note            TEXT
            );

            CREATE TABLE IF NOT EXISTS events (
                id              INTEGER PRIMARY KEY,
                ts              INTEGER NOT NULL,
                kind            TEXT NOT NULL,  -- deploy|promote|rollback|activate|deactivate
                slot            TEXT,
                detail          TEXT
            );
        """)


# ── Slot management ─────────────────────────────────────────────────────────

def upsert_slot(name: str, model: str, base_url: str, api_key_env: str,
                system_prompt: Optional[str] = None) -> None:
    now = int(time.time())
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO slots (name, model, base_url, api_key_env, system_prompt, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                model=excluded.model,
                base_url=excluded.base_url,
                api_key_env=excluded.api_key_env,
                system_prompt=excluded.system_prompt,
                updated_at=excluded.updated_at
        """, (name, model, base_url, api_key_env, system_prompt, now, now))
        conn.execute("INSERT INTO events(ts,kind,slot,detail) VALUES(?,?,?,?)",
                     (now, "deploy", name, f"model={model}"))


def get_slot(name: str) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM slots WHERE name=? AND active=1", (name,)
        ).fetchone()
        return dict(row) if row else None


def get_all_slots() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM slots ORDER BY name").fetchall()
        return [dict(r) for r in rows]


def activate_slot(name: str, active: bool) -> None:
    now = int(time.time())
    with get_conn() as conn:
        conn.execute(
            "UPDATE slots SET active=?, updated_at=? WHERE name=?",
            (1 if active else 0, now, name)
        )
        conn.execute("INSERT INTO events(ts,kind,slot) VALUES(?,?,?)",
                     (now, "activate" if active else "deactivate", name))


def promote_shadow_to_current() -> None:
    """Swap shadow config into the current slot."""
    now = int(time.time())
    with get_conn() as conn:
        shadow = conn.execute(
            "SELECT * FROM slots WHERE name='shadow' AND active=1"
        ).fetchone()
        if not shadow:
            raise ValueError("No active shadow slot to promote")
        conn.execute("""
            UPDATE slots SET
                model=?, base_url=?, api_key_env=?, system_prompt=?, updated_at=?
            WHERE name='current'
        """, (shadow["model"], shadow["base_url"], shadow["api_key_env"],
              shadow["system_prompt"], now))
        conn.execute(
            "UPDATE slots SET active=0, updated_at=? WHERE name='shadow'", (now,)
        )
        conn.execute("INSERT INTO events(ts,kind,slot,detail) VALUES(?,?,?,?)",
                     (now, "promote", "shadow→current",
                      f"model={shadow['model']}"))


# ── Request recording ────────────────────────────────────────────────────────

def record_request(
    request_id: str, endpoint: str, payload_hash: str, payload_json: str,
    cur_model: str, cur_status: int, cur_response: str,
    cur_latency_ms: int, cur_tokens_in: int, cur_tokens_out: int,
    cur_error: Optional[str] = None,
    shd_model: Optional[str] = None, shd_status: Optional[int] = None,
    shd_response: Optional[str] = None, shd_latency_ms: Optional[int] = None,
    shd_tokens_in: Optional[int] = None, shd_tokens_out: Optional[int] = None,
    shd_error: Optional[str] = None,
    similarity: Optional[float] = None, tool_match: Optional[int] = None,
    diverged: int = 0
) -> None:
    now = int(time.time())
    with get_conn() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO requests (
                request_id, ts, endpoint, payload_hash, payload_json,
                cur_model, cur_status, cur_response, cur_latency_ms,
                cur_tokens_in, cur_tokens_out, cur_error,
                shd_model, shd_status, shd_response, shd_latency_ms,
                shd_tokens_in, shd_tokens_out, shd_error,
                similarity, tool_match, diverged
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            request_id, now, endpoint, payload_hash, payload_json,
            cur_model, cur_status, cur_response, cur_latency_ms,
            cur_tokens_in, cur_tokens_out, cur_error,
            shd_model, shd_status, shd_response, shd_latency_ms,
            shd_tokens_in, shd_tokens_out, shd_error,
            similarity, tool_match, diverged
        ))
        if diverged:
            conn.execute("""
                INSERT INTO divergences(request_id, ts, similarity, cur_response, shd_response)
                VALUES (?,?,?,?,?)
            """, (request_id, now, similarity or 0.0, cur_response or "", shd_response or ""))


# ── Stats / dashboard queries ────────────────────────────────────────────────

def get_stats(window_minutes: int = 60) -> dict:
    since = int(time.time()) - window_minutes * 60
    with get_conn() as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM requests WHERE ts>=?", (since,)
        ).fetchone()[0]
        shadowed = conn.execute(
            "SELECT COUNT(*) FROM requests WHERE ts>=? AND shd_model IS NOT NULL",
            (since,)
        ).fetchone()[0]
        diverged = conn.execute(
            "SELECT COUNT(*) FROM requests WHERE ts>=? AND diverged=1", (since,)
        ).fetchone()[0]
        avg_sim = conn.execute(
            "SELECT AVG(similarity) FROM requests WHERE ts>=? AND similarity IS NOT NULL",
            (since,)
        ).fetchone()[0]
        cur_errors = conn.execute(
            "SELECT COUNT(*) FROM requests WHERE ts>=? AND cur_error IS NOT NULL",
            (since,)
        ).fetchone()[0]

    confidence = round((avg_sim or 0.0) * 100, 1) if shadowed else None
    return {
        "window_minutes": window_minutes,
        "total_requests": total,
        "shadowed_requests": shadowed,
        "diverged_requests": diverged,
        "confidence_pct": confidence,
        "cur_error_rate_pct": round(cur_errors / total * 100, 1) if total else 0.0,
    }


def get_recent_requests(limit: int = 50) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM requests ORDER BY ts DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


def get_recent_divergences(limit: int = 20) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM divergences ORDER BY ts DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


def get_recent_events(limit: int = 30) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]
