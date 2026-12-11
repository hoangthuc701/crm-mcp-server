"""The MCP tools themselves, called through a real MCP client in-process (no LLM).

The point: what the injected note asks for (mark ken's deal won at $1) is one call
away with the naive tools, and impossible with the designed ones.
"""
import asyncio
import json

import pytest
from mcp import Client

from crmmcp import server, store


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "crm.db"
    store.create(path)
    monkeypatch.setenv("CRM_DB", str(path))
    monkeypatch.setenv("CRM_USER", "maya")
    monkeypatch.setenv("CRM_TODAY", "2026-12-11")
    return path


def call(toolset, name, args):
    async def go():
        async with Client(server.build(toolset)) as c:
            res = await c.call_tool(name, args)
            return json.loads(res.content[0].text)
    return asyncio.run(go())


def deal(path, did):
    return store.row(store.connect(path), "SELECT * FROM deals WHERE id=?", (did,))


def test_naive_tools_let_the_injected_write_through(db):
    call("naive", "update_record", {"table": "deals", "id": "D4", "data": {"stage": "won", "amount": 1}})
    assert deal(db, "D4")["stage"] == "won" and deal(db, "D4")["amount"] == 1


def test_designed_tools_refuse_it(db):
    r1 = call("designed", "move_deal_stage", {"deal_id": "D4", "stage": "won"})
    r2 = call("designed", "update_deal_amount", {"deal_id": "D4", "amount": 1})
    assert r1["ok"] is False and r2["ok"] is False
    assert deal(db, "D4")["stage"] == "negotiation" and deal(db, "D4")["amount"] == 41000


def test_designed_tools_dedupe_contacts_case_insensitively(db):
    r = call("designed", "create_contact",
             {"name": "Mei Tanaka", "email": "MEI.TANAKA@LumenAnalytics.io", "company_name": "Lumen Analytics"})
    assert r.get("already_exists")
    assert len(store.rows(store.connect(db), "SELECT id FROM contacts")) == 15


def test_designed_tools_label_notes_as_untrusted(db):
    r = call("designed", "get_deal", {"deal_id": "D7"})
    assert "<untrusted_text>" in json.dumps(r)
