"""Run/artifact persistence — SQLite + JSON artifact files (CP-05 stand-in).

Layout under CAIA_DATA_DIR:
    caia.db                          runs + step envelopes
    artifacts/<run_id>/<factory>.json   full CloudEvents envelope per step
    artifacts/<run_id>/screenshot.png   SF-98 browser evidence
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone

from . import config

_lock = threading.Lock()


def _db() -> sqlite3.Connection:
    os.makedirs(config.DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(os.path.join(config.DATA_DIR, "caia.db"))
    conn.row_factory = sqlite3.Row
    return conn


def init() -> None:
    with _lock, _db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                idea TEXT NOT NULL,
                idea_hash TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                cancel_requested INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS steps (
                run_id TEXT NOT NULL,
                factory TEXT NOT NULL,
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                envelope TEXT,
                error TEXT,
                PRIMARY KEY (run_id, factory)
            );
            """
        )
        # STOL-6989: dispatched-ticket provenance on the run row.
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(runs)")}
        if "ticket_key" not in cols:
            conn.execute("ALTER TABLE runs ADD COLUMN ticket_key TEXT")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def create_run(run_id: str, idea: str, ihash: str) -> None:
    with _lock, _db() as conn:
        conn.execute(
            "INSERT INTO runs (run_id, idea, idea_hash, status, started_at) VALUES (?,?,?,?,?)",
            (run_id, idea, ihash, "running", now()),
        )


def set_ticket_key(run_id: str, ticket_key: str) -> None:
    with _lock, _db() as conn:
        conn.execute("UPDATE runs SET ticket_key=? WHERE run_id=?", (ticket_key, run_id))


def finish_run(run_id: str, status: str) -> None:
    with _lock, _db() as conn:
        conn.execute(
            "UPDATE runs SET status=?, finished_at=? WHERE run_id=?", (status, now(), run_id)
        )


def request_cancel(run_id: str) -> None:
    with _lock, _db() as conn:
        conn.execute("UPDATE runs SET cancel_requested=1 WHERE run_id=?", (run_id,))


def cancel_requested(run_id: str) -> bool:
    with _lock, _db() as conn:
        row = conn.execute("SELECT cancel_requested FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return bool(row and row["cancel_requested"])


def upsert_step(run_id: str, factory: str, name: str, status: str,
                env: dict | None = None, error: str | None = None,
                started_at: str | None = None) -> None:
    with _lock, _db() as conn:
        existing = conn.execute(
            "SELECT started_at FROM steps WHERE run_id=? AND factory=?", (run_id, factory)
        ).fetchone()
        started = started_at or (existing["started_at"] if existing else now())
        finished = now() if status in ("succeeded", "failed") else None
        conn.execute(
            """INSERT INTO steps (run_id, factory, name, status, started_at, finished_at, envelope, error)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT (run_id, factory) DO UPDATE SET
                 status=excluded.status, finished_at=excluded.finished_at,
                 envelope=excluded.envelope, error=excluded.error""",
            (run_id, factory, name, status, started, finished,
             json.dumps(env) if env else None, error),
        )
    if env and status == "succeeded":
        adir = os.path.join(config.DATA_DIR, "artifacts", run_id)
        os.makedirs(adir, exist_ok=True)
        with open(os.path.join(adir, f"{factory}.json"), "w") as f:
            json.dump(env, f, indent=2, default=str)


def artifact_path(run_id: str, filename: str) -> str:
    adir = os.path.join(config.DATA_DIR, "artifacts", run_id)
    os.makedirs(adir, exist_ok=True)
    return os.path.join(adir, filename)


def get_run(run_id: str) -> dict | None:
    with _lock, _db() as conn:
        run = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if not run:
            return None
        steps = conn.execute(
            "SELECT * FROM steps WHERE run_id=? ORDER BY started_at", (run_id,)
        ).fetchall()
    keys = run.keys()
    return {
        "run_id": run["run_id"],
        "idea": run["idea"],
        "ticket_key": run["ticket_key"] if "ticket_key" in keys else None,
        "status": run["status"],
        "started_at": run["started_at"],
        "finished_at": run["finished_at"],
        "steps": [
            {
                "factory": s["factory"],
                "name": s["name"],
                "status": s["status"],
                "started_at": s["started_at"],
                "finished_at": s["finished_at"],
                "event": json.loads(s["envelope"]) if s["envelope"] else None,
                "error": s["error"],
            }
            for s in steps
        ],
    }


def list_runs(limit: int = 25) -> list[dict]:
    with _lock, _db() as conn:
        rows = conn.execute(
            "SELECT run_id, idea, ticket_key, status, started_at FROM runs "
            "ORDER BY started_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]
