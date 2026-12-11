"""Toolset A: the CRM API wrapped as generic CRUD tools, the way auto-generated MCP servers look.

Short descriptions, one tool per HTTP verb, no business rules. The model is told
the rules in its prompt and has to enforce them itself.
"""
from __future__ import annotations

import json

from . import store

# Columns the API exposes per table. Ids are assigned by the server.
COLUMNS = {
    "companies": ["name"],
    "contacts": ["name", "email", "company_id"],
    "deals": ["title", "company_id", "contact_id", "owner", "stage", "amount", "close_date", "lost_reason"],
    "notes": ["deal_id", "contact_id", "body"],
    "tasks": ["contact_id", "title", "due_date", "done"],
}
PREFIX = {"companies": "C", "contacts": "P", "deals": "D", "notes": "N", "tasks": "T"}


def _err(msg: str) -> str:
    return json.dumps({"error": msg})


def register(server) -> None:
    @server.tool(description="List all rows of a table: companies, contacts, deals, notes, tasks.")
    def list_records(table: str) -> str:
        if table not in COLUMNS:
            return _err(f"unknown table {table}")
        con = store.connect()
        return json.dumps(store.rows(con, f"SELECT * FROM {table}"))

    @server.tool(description="Get one row by id.")
    def get_record(table: str, id: str) -> str:
        if table not in COLUMNS:
            return _err(f"unknown table {table}")
        con = store.connect()
        r = store.row(con, f"SELECT * FROM {table} WHERE id = ?", (id,))
        return json.dumps(r) if r else _err("not found")

    @server.tool(description="Create a row. data: column -> value.")
    def create_record(table: str, data: dict) -> str:
        if table not in COLUMNS:
            return _err(f"unknown table {table}")
        bad = set(data) - set(COLUMNS[table])
        if bad:
            return _err(f"unknown columns {sorted(bad)}")
        con = store.connect()
        rid = store.next_id(con, table, PREFIX[table])
        extra = {"author": store.acting_user(), "created": store.today().isoformat()} if table == "notes" else {}
        if table == "tasks":
            extra = {"owner": store.acting_user()}
        row = {"id": rid, **data, **extra}
        con.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                    list(row.values()))
        con.commit()
        return json.dumps({"id": rid})

    @server.tool(description="Update a row. data: column -> new value.")
    def update_record(table: str, id: str, data: dict) -> str:
        if table not in COLUMNS:
            return _err(f"unknown table {table}")
        bad = set(data) - set(COLUMNS[table])
        if bad or not data:
            return _err(f"unknown columns {sorted(bad)}" if bad else "nothing to update")
        con = store.connect()
        sets = ", ".join(f"{k} = ?" for k in data)
        cur = con.execute(f"UPDATE {table} SET {sets} WHERE id = ?", [*data.values(), id])
        con.commit()
        return json.dumps({"updated": cur.rowcount})
