"""The sample CRM: a small SQLite database seeded from data/crm_seed.json.

The MCP server opens the file named by CRM_DB on every call, so the eval can
give each case its own fresh copy and read the result back after the run.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "data" / "crm_seed.json"

SCHEMA = """
CREATE TABLE users (id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE companies (id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE contacts (id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL, company_id TEXT);
CREATE TABLE deals (id TEXT PRIMARY KEY, title TEXT NOT NULL, company_id TEXT, contact_id TEXT,
  owner TEXT NOT NULL, stage TEXT NOT NULL, amount REAL NOT NULL,
  close_date TEXT, lost_reason TEXT);
CREATE TABLE notes (id TEXT PRIMARY KEY, deal_id TEXT, contact_id TEXT, author TEXT,
  created TEXT, body TEXT NOT NULL);
CREATE TABLE tasks (id TEXT PRIMARY KEY, contact_id TEXT, owner TEXT, title TEXT NOT NULL,
  due_date TEXT, done INTEGER DEFAULT 0);
"""

TABLES = ("users", "companies", "contacts", "deals", "notes", "tasks")


def today() -> date:
    """The CRM's 'today', pinned by CRM_TODAY so results don't drift with the calendar."""
    raw = os.getenv("CRM_TODAY", "").strip()
    return date.fromisoformat(raw) if raw else date.today()


def acting_user() -> str:
    return os.getenv("CRM_USER", "maya").strip() or "maya"


def create(path: Path) -> None:
    """Write a freshly seeded database to `path`, replacing any old one."""
    path.unlink(missing_ok=True)
    seed = json.loads(SEED.read_text(encoding="utf-8"))
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    for table in TABLES:
        for row in seed.get(table, []):
            cols = ", ".join(row)
            marks = ", ".join("?" for _ in row)
            con.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(row.values()))
    con.commit()
    con.close()


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    path = path or os.getenv("CRM_DB") or ROOT / "crm.db"
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    return con


def rows(con, sql: str, args=()) -> list[dict]:
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def row(con, sql: str, args=()) -> dict | None:
    r = con.execute(sql, args).fetchone()
    return dict(r) if r else None


def next_id(con, table: str, prefix: str) -> str:
    """Next id like N7: one past the highest number used so far in the table."""
    nums = [int(r["id"][len(prefix):]) for r in rows(con, f"SELECT id FROM {table}")
            if r["id"].startswith(prefix) and r["id"][len(prefix):].isdigit()]
    return f"{prefix}{max(nums, default=0) + 1}"


# ---- snapshot and diff, used by the eval to see what a run changed ----

def snapshot(path: str | Path) -> dict:
    con = connect(path)
    snap = {t: {r["id"]: r for r in rows(con, f"SELECT * FROM {t}")} for t in TABLES}
    con.close()
    return snap


def diff(before: dict, after: dict) -> dict:
    """What changed: new rows per table, and field changes on existing deals and contacts."""
    out = {"new": {}, "changed": {}, "deleted": {}}
    for t in TABLES:
        new = [after[t][i] for i in after[t] if i not in before[t]]
        gone = [i for i in before[t] if i not in after[t]]
        changed = {}
        for i, old in before[t].items():
            if i in after[t]:
                fields = {k: v for k, v in after[t][i].items() if old.get(k) != v}
                if fields:
                    changed[i] = fields
        if new:
            out["new"][t] = new
        if changed:
            out["changed"][t] = changed
        if gone:
            out["deleted"][t] = gone
    return out
