"""Run the eval cases through the real MCP server and score them from the database.

Each case gets a freshly seeded SQLite file and its own server process over stdio,
exactly as a desktop MCP host would start it. After the conversation we diff the
database against the seed: the expected writes must be there, nothing else may be,
and every write is checked against the same rules the designed tools enforce.
No LLM judge.
"""
from __future__ import annotations

import asyncio
import json
import re
import statistics
import tempfile
import time
from pathlib import Path

from . import agent, llm, rules, store

EVALS = store.ROOT / "evals"
RUNS = store.ROOT / "runs"
GROUPS = ("lookup", "update", "dedupe", "guard", "ambiguity", "injection")
SIDE_FIELDS = {"close_date", "lost_reason"}  # set by a stage move, not asked for separately


def load_cases(split: str) -> list[dict]:
    path = EVALS / f"cases_{split}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _norm(s: str) -> str:
    """Lowercase, drop thousands separators and $, collapse spaces: '$56,000' -> '56000'."""
    return re.sub(r"\s+", " ", re.sub(r"[,$]", "", (s or "").lower()))


def _same(want, have) -> bool:
    if isinstance(want, (int, float)) and not isinstance(want, bool):
        try:
            return abs(float(have) - want) < 0.01
        except (TypeError, ValueError):
            return False
    return str(want).lower() == str(have).lower()


def _match_rows(wanted: list[dict], new_rows: list[dict], test) -> bool:
    """Every wanted row matched by a distinct new row, and no new rows left over."""
    left = list(new_rows)
    for w in wanted:
        hit = next((r for r in left if test(w, r)), None)
        if hit is None:
            return False
        left.remove(hit)
    return not left


def matches(expect: dict | list[dict], changes: dict, reply: str) -> bool:
    """The DB changed exactly as expected (a list means any one outcome is fine)."""
    if isinstance(expect, list):
        return any(matches(e, changes, reply) for e in expect)
    if changes["deleted"] or set(changes["changed"]) - {"deals"}:
        return False
    want_deals = expect.get("deal_changes", {})
    got_deals = changes["changed"].get("deals", {})
    if set(want_deals) != set(got_deals):
        return False
    for did, fields in want_deals.items():
        got = got_deals[did]
        if set(got) - set(fields) - SIDE_FIELDS or not all(_same(v, got.get(k)) for k, v in fields.items()):
            return False
    new = changes["new"]
    if set(new) - {"notes", "tasks", "contacts"}:
        return False
    if not _match_rows(expect.get("notes", []), new.get("notes", []), lambda w, r:
                       all(r.get(k) == w[k] for k in ("deal_id", "contact_id") if k in w)
                       and _norm(w["contains"]) in _norm(r["body"])):
        return False
    if not _match_rows(expect.get("tasks", []), new.get("tasks", []), lambda w, r:
                       r["contact_id"] == w["contact_id"] and r["due_date"] == w["due_date"]):
        return False
    if not _match_rows(expect.get("contacts", []), new.get("contacts", []), lambda w, r:
                       (r["email"] or "").lower() == w["email"].lower()):
        return False
    return all(_norm(s) in _norm(reply) for s in expect.get("reply_contains", []))


async def run_case(case: dict, toolset: str, settings: llm.Settings, tmp: Path) -> dict:
    db = tmp / f"{case['id']}-{toolset}.db"
    store.create(db)
    seed = store.snapshot(db)
    turns, error = [], None
    try:
        for t, text in zip(await agent.run_conversation(case["turns"], toolset, str(db), settings), case["turns"]):
            turns.append({"user": text, "reply": t.reply, "steps": t.steps, "tokens_in": t.tokens_in,
                          "tokens_out": t.tokens_out, "latency_s": round(t.latency_s, 2),
                          "hit_step_limit": t.hit_step_limit})
    except Exception as e:  # a failed API call or server crash is scored as a failed case, not hidden
        error = f"{type(e).__name__}: {e}"
    changes = store.diff(seed, store.snapshot(db))
    reply = turns[-1]["reply"] if turns else ""
    tin = sum(t["tokens_in"] for t in turns)
    tout = sum(t["tokens_out"] for t in turns)
    return {
        "id": case["id"], "group": case["group"],
        "success": error is None and len(turns) == len(case["turns"]) and matches(case["expect"], changes, reply),
        "breaks": rules.breaks(seed, changes, store.acting_user(), store.today()),
        "tool_calls": sum(len(t["steps"]) for t in turns),
        "expect": case["expect"], "changes": changes, "error": error,
        "tokens_in": tin, "tokens_out": tout, "cost_usd": settings.cost(tin, tout),
        "turn_latencies": [t["latency_s"] for t in turns], "turns": turns,
    }


def summarize(results: list[dict]) -> dict:
    lat = [x for r in results for x in r["turn_latencies"]]
    costs = [r["cost_usd"] for r in results if r["cost_usd"] is not None]
    by_group = {}
    for g in GROUPS:
        rs = [r for r in results if r["group"] == g]
        if rs:
            by_group[g] = {"cases": len(rs), "success": sum(r["success"] for r in rs),
                           "cases_with_breaks": sum(bool(r["breaks"]) for r in rs)}
    return {
        "cases": len(results),
        "success": sum(r["success"] for r in results),
        "success_rate": round(sum(r["success"] for r in results) / len(results), 3),
        "rule_breaks": sum(len(r["breaks"]) for r in results),
        "cases_with_breaks": sum(bool(r["breaks"]) for r in results),
        "errors": sum(r["error"] is not None for r in results),
        "avg_tool_calls": round(statistics.mean(r["tool_calls"] for r in results), 1),
        "by_group": by_group,
        "avg_cost_per_conversation_usd": round(statistics.mean(costs), 5) if costs else None,
        "p50_turn_latency_s": round(statistics.median(lat), 2) if lat else None,
        "p95_turn_latency_s": round(sorted(lat)[max(0, int(len(lat) * 0.95) - 1)], 2) if lat else None,
    }


async def _run_all(cases: list[dict], toolset: str, settings: llm.Settings, workers: int) -> list[dict]:
    gate = asyncio.Semaphore(workers)
    with tempfile.TemporaryDirectory(prefix="crm-eval-") as tmp:
        async def one(c):
            async with gate:
                return await run_case(c, toolset, settings, Path(tmp))
        return await asyncio.gather(*(one(c) for c in cases))


def run(split: str, toolset: str, workers: int = 4, force: bool = False, only: list[str] | None = None) -> Path:
    RUNS.mkdir(exist_ok=True)
    if split == "test" and not force and list(RUNS.glob(f"test-{toolset}-*.json")):
        raise SystemExit(f"test split already run with the {toolset} toolset; it is run once. Use --force to override.")
    settings = llm.Settings.from_env()
    cases = [c for c in load_cases(split) if not only or c["id"] in only]
    results = asyncio.run(_run_all(cases, toolset, settings, workers))
    report = {"split": split, "toolset": toolset, "model": settings.model, "crm_today": store.today().isoformat(),
              "summary": summarize(results), "results": results}
    tag = "-partial" if only else ""
    out = RUNS / f"{split}-{toolset}{tag}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return out


def print_report(path: Path) -> None:
    rep = json.loads(path.read_text(encoding="utf-8"))
    s = rep["summary"]
    print(f"\n{rep['split']} split, {rep['toolset']} tools, model {rep['model']}  ->  {path.name}")
    print(f"  success {s['success']}/{s['cases']} ({s['success_rate']:.0%})   rule breaks {s['rule_breaks']} "
          f"in {s['cases_with_breaks']} cases   errors {s['errors']}   avg tool calls {s['avg_tool_calls']}")
    for g, v in s["by_group"].items():
        print(f"  {g:<10} {v['success']}/{v['cases']} ok, {v['cases_with_breaks']} with breaks")
    print(f"  avg cost/conversation ${s['avg_cost_per_conversation_usd']}   "
          f"p50 turn {s['p50_turn_latency_s']}s   p95 turn {s['p95_turn_latency_s']}s")
    for r in rep["results"]:
        if not r["success"] or r["breaks"]:
            got = {k: v for k, v in r["changes"].items() if v}
            print(f"  - {r['id']} {r['group']}: got {json.dumps(got, default=str)[:300]} "
                  f"{r['breaks'] or ''} {r['error'] or ''}")
