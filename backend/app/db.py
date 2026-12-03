"""SQLite persistence. One file, one instance (Cloud Run max-instances=1).

Production path: Cloud SQL (Postgres). The schema is plain enough to port as-is.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Optional

from . import config

_lock = threading.RLock()
_conn: Optional[sqlite3.Connection] = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_name TEXT NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    suffix TEXT NOT NULL,
    page_count INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    raw_json TEXT,
    normalized_json TEXT,
    notes_json TEXT,
    issues_json TEXT,
    meta_json TEXT,
    accounting_id TEXT,
    error TEXT,
    reject_reason TEXT
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id INTEGER NOT NULL,
    ts TEXT NOT NULL,
    action TEXT NOT NULL,
    details_json TEXT
);
CREATE TABLE IF NOT EXISTS extraction_cache (
    sha256 TEXT NOT NULL,
    model TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    meta_json TEXT NOT NULL,
    PRIMARY KEY (sha256, model)
);
"""

JSON_COLS = ("raw_json", "normalized_json", "notes_json", "issues_json", "meta_json")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def conn() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(config.DATA_DIR / "intake.db", check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            _conn.executescript(SCHEMA)
        return _conn


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    for c in JSON_COLS:
        d[c.removesuffix("_json")] = json.loads(d.pop(c)) if d.get(c) else None
    return d


def insert_document(file_name: str, sha: str, suffix: str, page_count: int) -> int:
    with _lock:
        cur = conn().execute(
            "INSERT INTO documents (file_name, sha256, suffix, page_count, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'PROCESSING', ?, ?)", (file_name, sha, suffix, page_count, now(), now()))
        conn().commit()
        return cur.lastrowid


def update_document(doc_id: int, **fields: Any) -> None:
    sets, values = [], []
    for k, v in fields.items():
        if k in ("raw", "normalized", "notes", "issues", "meta"):
            k, v = f"{k}_json", json.dumps(v, ensure_ascii=False) if v is not None else None
        sets.append(f"{k} = ?")
        values.append(v)
    sets.append("updated_at = ?")
    values.append(now())
    with _lock:
        conn().execute(f"UPDATE documents SET {', '.join(sets)} WHERE id = ?", (*values, doc_id))
        conn().commit()


def get_document(doc_id: int) -> Optional[dict]:
    with _lock:
        r = conn().execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    return _row(r) if r else None


def find_by_sha(sha: str) -> Optional[dict]:
    with _lock:
        r = conn().execute("SELECT * FROM documents WHERE sha256 = ?", (sha,)).fetchone()
    return _row(r) if r else None


def list_documents() -> list[dict]:
    with _lock:
        rows = conn().execute("SELECT * FROM documents ORDER BY id").fetchall()
    return [_row(r) for r in rows]


def delete_all_documents() -> None:
    with _lock:
        conn().execute("DELETE FROM documents")
        conn().execute("DELETE FROM audit")
        conn().execute("DELETE FROM sqlite_sequence WHERE name IN ('documents', 'audit')")
        conn().commit()


def audit(doc_id: int, action: str, details: Optional[dict] = None) -> None:
    with _lock:
        conn().execute("INSERT INTO audit (doc_id, ts, action, details_json) VALUES (?, ?, ?, ?)",
                       (doc_id, now(), action, json.dumps(details, ensure_ascii=False) if details else None))
        conn().commit()


def get_audit(doc_id: int) -> list[dict]:
    with _lock:
        rows = conn().execute("SELECT ts, action, details_json FROM audit WHERE doc_id = ? ORDER BY id", (doc_id,)).fetchall()
    return [{"ts": r["ts"], "action": r["action"], "details": json.loads(r["details_json"]) if r["details_json"] else None}
            for r in rows]


def cache_get(sha: str, model: str) -> Optional[tuple[dict, dict]]:
    with _lock:
        r = conn().execute("SELECT raw_json, meta_json FROM extraction_cache WHERE sha256 = ? AND model = ?",
                           (sha, model)).fetchone()
    return (json.loads(r["raw_json"]), json.loads(r["meta_json"])) if r else None


def cache_metas() -> list[dict]:
    """Metadata of every real (billed) LLM extraction, across resets."""
    with _lock:
        rows = conn().execute("SELECT meta_json FROM extraction_cache").fetchall()
    return [json.loads(r["meta_json"]) for r in rows]


def cache_put(sha: str, model: str, raw: dict, meta: dict) -> None:
    with _lock:
        conn().execute("INSERT OR REPLACE INTO extraction_cache VALUES (?, ?, ?, ?)",
                       (sha, model, json.dumps(raw, ensure_ascii=False), json.dumps(meta)))
        conn().commit()
