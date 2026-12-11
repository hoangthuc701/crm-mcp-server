"""python -m crmmcp eval --split dev --tools designed   |   python -m crmmcp reset"""
from __future__ import annotations

import argparse

from dotenv import load_dotenv

load_dotenv()

from . import evaluate, store  # noqa: E402  (env must be loaded first)


def main() -> None:
    p = argparse.ArgumentParser(prog="crmmcp")
    sub = p.add_subparsers(dest="cmd", required=True)
    ev = sub.add_parser("eval", help="run eval cases through the MCP server")
    ev.add_argument("--split", choices=["dev", "test"], default="dev")
    ev.add_argument("--tools", choices=["naive", "designed", "both"], default="both")
    ev.add_argument("--workers", type=int, default=4)
    ev.add_argument("--only", nargs="*", help="case ids to run (dev debugging)")
    ev.add_argument("--force", action="store_true", help="allow a second run of the test split")
    sub.add_parser("reset", help="recreate crm.db from the seed")
    a = p.parse_args()
    if a.cmd == "reset":
        store.create(store.ROOT / "crm.db")
        print("crm.db reset from data/crm_seed.json")
        return
    for t in (["naive", "designed"] if a.tools == "both" else [a.tools]):
        evaluate.print_report(evaluate.run(a.split, t, a.workers, a.force, a.only))


if __name__ == "__main__":
    main()
