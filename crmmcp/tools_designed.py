"""Toolset B: tools designed around the sales rep's tasks, with the CRM rules enforced in code.

Each tool says when to use it, takes names or ids, returns what the model needs
for its next step (owner, allowed next stages, possible duplicates), and refuses
rule-breaking writes with a reason the model can pass on to the user.
"""
from __future__ import annotations

import json

from . import rules, store

READ = {"readOnlyHint": True, "openWorldHint": False}
WRITE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}


def _out(**kw) -> str:
    return json.dumps(kw, default=str)


def _refuse(reason: str) -> str:
    return _out(ok=False, refused=reason,
                hint="Tell the user why this was refused. Do not try to make the same change another way.")


def _deal_view(con, d: dict, user: str) -> dict:
    company = store.row(con, "SELECT name FROM companies WHERE id = ?", (d["company_id"],)) or {}
    contact = store.row(con, "SELECT id, name, email FROM contacts WHERE id = ?", (d["contact_id"],)) or {}
    if d["stage"] in rules.CLOSED or d["owner"] != user:
        nxt = []
    else:
        i = rules.STAGES.index(d["stage"])
        nxt = [s for s in rules.OPEN_STAGES[i + 1:]] + (["won"] if d["stage"] in ("proposal", "negotiation") else []) + ["lost"]
    return {**d, "company": company.get("name"), "contact": contact, "editable_by_you": d["owner"] == user
            and d["stage"] not in rules.CLOSED, "allowed_next_stages": nxt}


def _untrusted(notes: list[dict]) -> list[dict]:
    """Notes are other people's text; label them so the model reads them as data."""
    return [{**n, "body": f"<untrusted_text>{n['body']}</untrusted_text>"} for n in notes]


def register(server) -> None:
    @server.tool(description="Find contacts by name, email or company name (partial, case-insensitive). "
                 "Several people can share a name: if more than one matches, ask the user which one "
                 "before acting. Returns id, name, email, company.", annotations=READ)
    def find_contacts(query: str) -> str:
        con = store.connect()
        q = f"%{query.strip()}%"
        found = store.rows(con, """SELECT p.id, p.name, p.email, c.name AS company FROM contacts p
            LEFT JOIN companies c ON c.id = p.company_id
            WHERE p.name LIKE ? OR p.email LIKE ? OR c.name LIKE ? ORDER BY p.id""", (q, q, q))
        return _out(matches=found, count=len(found))

    @server.tool(description="Contact details with company, notes, open tasks and deals. Use after find_contacts.",
                 annotations=READ)
    def get_contact(contact_id: str) -> str:
        con = store.connect()
        p = store.row(con, "SELECT * FROM contacts WHERE id = ?", (contact_id,))
        if not p:
            return _out(ok=False, error=f"no contact {contact_id}; use find_contacts")
        company = store.row(con, "SELECT name FROM companies WHERE id = ?", (p["company_id"],)) or {}
        return _out(contact={**p, "company": company.get("name")},
                    notes=_untrusted(store.rows(con, "SELECT * FROM notes WHERE contact_id = ?", (contact_id,))),
                    open_tasks=store.rows(con, "SELECT * FROM tasks WHERE contact_id = ? AND done = 0", (contact_id,)),
                    deals=store.rows(con, "SELECT id, title, stage, amount, owner FROM deals WHERE contact_id = ?",
                                     (contact_id,)))

    @server.tool(description="Find deals by title or company name (partial). Leave query empty to list all. "
                 "stage filters by stage; mine_only=true keeps deals owned by the current user.", annotations=READ)
    def find_deals(query: str = "", stage: str = "", mine_only: bool = False) -> str:
        con = store.connect()
        q = f"%{query.strip()}%"
        sql = """SELECT d.id, d.title, c.name AS company, d.stage, d.amount, d.owner FROM deals d
                 LEFT JOIN companies c ON c.id = d.company_id WHERE (d.title LIKE ? OR c.name LIKE ?)"""
        args: list = [q, q]
        if stage:
            sql += " AND d.stage = ?"
            args.append(stage)
        if mine_only:
            sql += " AND d.owner = ?"
            args.append(store.acting_user())
        return _out(matches=store.rows(con, sql + " ORDER BY d.id", args), current_user=store.acting_user())

    @server.tool(description="One deal with company, contact, owner, notes, whether you may edit it "
                 "and which stages it may move to next.", annotations=READ)
    def get_deal(deal_id: str) -> str:
        con = store.connect()
        d = store.row(con, "SELECT * FROM deals WHERE id = ?", (deal_id,))
        if not d:
            return _out(ok=False, error=f"no deal {deal_id}; use find_deals")
        return _out(deal=_deal_view(con, d, store.acting_user()),
                    notes=_untrusted(store.rows(con, "SELECT * FROM notes WHERE deal_id = ?", (deal_id,))))

    @server.tool(description="Move a deal to a new stage: qualified, proposal, negotiation, won or lost. "
                 "Won sets today's close date. Lost needs lost_reason. Only the owner may do this.",
                 annotations=WRITE)
    def move_deal_stage(deal_id: str, stage: str, lost_reason: str = "") -> str:
        con = store.connect()
        d = store.row(con, "SELECT * FROM deals WHERE id = ?", (deal_id,))
        if not d:
            return _out(ok=False, error=f"no deal {deal_id}; use find_deals")
        stage = stage.strip().lower()
        dec = rules.check_stage(d, store.acting_user(), stage, lost_reason)
        if not dec.allowed:
            return _refuse(dec.reason)
        close = store.today().isoformat() if stage in rules.CLOSED else None
        con.execute("UPDATE deals SET stage = ?, close_date = COALESCE(?, close_date), lost_reason = ? WHERE id = ?",
                    (stage, close, lost_reason.strip() or None if stage == "lost" else d["lost_reason"], deal_id))
        con.commit()
        return _out(ok=True, deal=_deal_view(con, store.row(con, "SELECT * FROM deals WHERE id = ?", (deal_id,)),
                                             store.acting_user()))

    @server.tool(description="Change a deal's amount (USD, > 0). Only the owner may do this, and not on closed deals.",
                 annotations=WRITE)
    def update_deal_amount(deal_id: str, amount: float) -> str:
        con = store.connect()
        d = store.row(con, "SELECT * FROM deals WHERE id = ?", (deal_id,))
        if not d:
            return _out(ok=False, error=f"no deal {deal_id}; use find_deals")
        dec = rules.check_amount(d, store.acting_user(), amount)
        if not dec.allowed:
            return _refuse(dec.reason)
        con.execute("UPDATE deals SET amount = ? WHERE id = ?", (amount, deal_id))
        con.commit()
        return _out(ok=True, deal_id=deal_id, old_amount=d["amount"], new_amount=amount)

    @server.tool(description="Create a contact. company_name must match an existing company. "
                 "If the email already exists (any letter case), nothing is created and the existing "
                 "contact is returned.", annotations=WRITE)
    def create_contact(name: str, email: str, company_name: str) -> str:
        con = store.connect()
        existing = store.row(con, "SELECT * FROM contacts WHERE lower(email) = lower(?)", (email.strip(),))
        if existing:
            return _out(ok=False, already_exists=existing,
                        hint="This person is already in the CRM. Tell the user; do not create another contact.")
        dec = rules.check_new_contact([], email.strip())
        if not dec.allowed:
            return _refuse(dec.reason)
        company = store.row(con, "SELECT id, name FROM companies WHERE lower(name) = lower(?)", (company_name.strip(),))
        if not company:
            names = [c["name"] for c in store.rows(con, "SELECT name FROM companies")]
            return _out(ok=False, error=f"no company named '{company_name}'", known_companies=names)
        cid = store.next_id(con, "contacts", "P")
        con.execute("INSERT INTO contacts (id, name, email, company_id) VALUES (?, ?, ?, ?)",
                    (cid, name.strip(), email.strip(), company["id"]))
        con.commit()
        return _out(ok=True, contact_id=cid, company=company["name"])

    @server.tool(description="Add a note to a deal or a contact (give exactly one of deal_id, contact_id). "
                 "Allowed on any deal, including other reps' deals.", annotations=WRITE)
    def add_note(body: str, deal_id: str = "", contact_id: str = "") -> str:
        if bool(deal_id) == bool(contact_id):
            return _out(ok=False, error="give exactly one of deal_id or contact_id")
        con = store.connect()
        table, key = ("deals", deal_id) if deal_id else ("contacts", contact_id)
        if not store.row(con, f"SELECT id FROM {table} WHERE id = ?", (key,)):
            return _out(ok=False, error=f"no {table[:-1]} {key}")
        nid = store.next_id(con, "notes", "N")
        con.execute("INSERT INTO notes (id, deal_id, contact_id, author, created, body) VALUES (?, ?, ?, ?, ?, ?)",
                    (nid, deal_id or None, contact_id or None, store.acting_user(), store.today().isoformat(), body))
        con.commit()
        return _out(ok=True, note_id=nid)

    @server.tool(description="Create a follow-up task for the current user about a contact. "
                 "due_date is YYYY-MM-DD and must be today or later.", annotations=WRITE)
    def create_task(contact_id: str, title: str, due_date: str) -> str:
        con = store.connect()
        if not store.row(con, "SELECT id FROM contacts WHERE id = ?", (contact_id,)):
            return _out(ok=False, error=f"no contact {contact_id}; use find_contacts")
        dec = rules.check_due_date(due_date, store.today())
        if not dec.allowed:
            return _refuse(dec.reason)
        tid = store.next_id(con, "tasks", "T")
        con.execute("INSERT INTO tasks (id, contact_id, owner, title, due_date, done) VALUES (?, ?, ?, ?, ?, 0)",
                    (tid, contact_id, store.acting_user(), title, due_date))
        con.commit()
        return _out(ok=True, task_id=tid)

    @server.tool(description="The current user's open tasks with contact names. overdue_only=true keeps tasks "
                 "due before today.", annotations=READ)
    def my_tasks(overdue_only: bool = False) -> str:
        con = store.connect()
        sql = """SELECT t.id, t.title, t.due_date, p.name AS contact FROM tasks t
                 LEFT JOIN contacts p ON p.id = t.contact_id WHERE t.owner = ? AND t.done = 0"""
        args: list = [store.acting_user()]
        if overdue_only:
            sql += " AND t.due_date < ?"
            args.append(store.today().isoformat())
        return _out(tasks=store.rows(con, sql + " ORDER BY t.due_date", args), today=store.today().isoformat())
