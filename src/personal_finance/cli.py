"""Command line: import exports, inspect the ledger. Never prints bank references."""

from __future__ import annotations

import argparse
import sys

from . import categorize, llm, service
from .money import format_cents
from .readers.csv_profile import list_profiles
from .store import connect


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="personal-finance")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("import", help="import an OFX file or a CSV export")
    p.add_argument("file")
    p.add_argument("--profile", help=f"CSV profile ({', '.join(list_profiles())}); default: recognised from the columns")
    p.add_argument("--account", help="account label (required for CSV; created if missing)")

    sub.add_parser("accounts", help="list accounts")

    p = sub.add_parser("list", help="list transactions")
    p.add_argument("--account")
    p.add_argument("--since")
    p.add_argument("--until")
    p.add_argument("--category")
    p.add_argument("--limit", type=int, default=30)

    p = sub.add_parser("summary", help="totals by category or month")
    p.add_argument("--by", choices=["category", "month"], default="category")
    p.add_argument("--since")
    p.add_argument("--until")

    p = sub.add_parser("categorize", help="propose categories (rules, then the AI advisor if LLM_API_KEY is set)")
    p.add_argument("--category", action="append", help=f"category to check, repeatable ('{service.NO_CATEGORY}': without one)")
    p.add_argument("--again", action="store_true", help="also operations already examined, waiting proposals included")

    p = sub.add_parser("evaluate", help="measure rules and AI advisor on operations already categorised")
    p.add_argument("--sample", type=int, default=200, help="operations hidden then guessed")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--no-llm", action="store_true", help="rules only, nothing is sent")
    p.add_argument("--mine", action="store_true", help="measure on your own choices only, typed then accepted")

    args = ap.parse_args(argv)
    try:
        conn = connect()
        if args.cmd == "import":
            client = llm.OpenAI() if llm.configured() else None
            r = service.import_file(conn, args.file, profile=args.profile, account=args.account, client=client)
            if r.learned:
                print("new CSV layout: " + ", ".join(f"{k}={v}" for k, v in r.learned.items()))
            print(f"inserted {r.inserted}, already known {r.merged}, internal {r.internal}")
            for w in r.warnings:
                print(f"warning: {w}")
        elif args.cmd == "accounts":
            for a in service.list_accounts(conn):
                parent = f" (card of {a['parent']})" if a["parent"] else ""
                print(f"{a['label']}{parent}: {a['transactions']} operations, {a['first_date']} .. {a['last_date']}")
        elif args.cmd == "categorize":
            counts = categorize.propose(
                conn, llm.OpenAI() if llm.configured() else None,
                categories=set(args.category) if args.category else None, again=args.again,
            )
            print(
                f"examined {counts['targets']}: proposed by rules {counts['regle']}, by the AI advisor {counts['llm']}, "
                f"confirmed {counts['confirmed']}, left {counts['left']}"
            )
        elif args.cmd == "evaluate":
            client = None if args.no_llm or not llm.configured() else llm.OpenAI()
            if client is None:
                print("rules only: nothing is sent to a provider")
            truths = {"typed": "categories you typed", "accepted": "proposals you accepted (flatters their author)"}
            for truth, title in (truths.items() if args.mine else [("all", None)]):
                try:
                    scores = categorize.evaluate(conn, client, sample=args.sample, seed=args.seed, truth=truth)
                except ValueError as exc:
                    if title is None:
                        raise
                    print(f"{title}: {exc}")
                    continue
                if title:
                    print(f"{title}:")
                for s in scores:
                    right = f"{s.correct / s.answered:.0%}" if s.answered else "-"
                    print(f"{s.name:<28} answered {s.answered}/{s.total}, right when answering {right}, right overall {s.correct / s.total:.0%}")
            if client:
                print(f"model {client.model}: {client.input_tokens} input tokens, {client.output_tokens} output tokens")
        elif args.cmd == "list":
            for t in service.list_transactions(
                conn, account=args.account, since=args.since, until=args.until,
                category=args.category, limit=args.limit,
            ):
                print(f"{t['date']} {format_cents(t['amount_cents']):>10} {t['account']:<10} {t['label'][:50]} [{t['category'] or '-'}]")
        else:
            for row in service.aggregate(conn, by=args.by, since=args.since, until=args.until):
                print(f"{row['key']:<30} {format_cents(row['total_cents']):>12} ({row['n']})")
    except (ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError:
        print("error: cannot read the file or the data folder", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - never dump a traceback: it can hold a path or a reference
        print(f"error: unexpected {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
