#!/usr/bin/env python3
"""tools/report.py - what Inbox Changes AI did, and how long your team took to answer.

    make report
    python3 tools/report.py [--days 30]

Reads only data/agent.db. Shows volumes, how many requests the agent handled without
a person having to look up the booking, the edit rate, outcomes by policy rule, the
time from arrival to the team's decision, and the model usage recorded by core.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from core.config import ConfigError, load_settings  # noqa: E402
from engine import open_store  # noqa: E402


def _parse(ts: str):
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=30)
    args = ap.parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    store = open_store(settings)
    since = (datetime.now(timezone.utc) - timedelta(days=args.days)).strftime("%Y-%m-%dT%H:%M:%S")
    rows = store.db.execute("SELECT * FROM items WHERE kind='email' AND created_at >= ?", (since,)).fetchall()
    total = len(rows)
    print(f"Inbox Changes AI - last {args.days} days (mode: {settings.mode})\n")
    if not total:
        print("No emails seen yet. Run `make run` first.")
        return 0
    by_status: dict[str, int] = {}
    for r in rows:
        by_status[r["review_status"]] = by_status.get(r["review_status"], 0) + 1
    print("Emails seen:", total)
    for k, v in sorted(by_status.items()):
        print(f"  {k:<15} {v}")
    changes = store.db.execute(
        "SELECT c.outcome, c.policy_rule, c.request_type FROM change_requests c "
        "JOIN items i ON i.id=c.item_id WHERE i.created_at >= ?", (since,)).fetchall()
    print("\nChange requests checked against policy:", len(changes))
    outcomes: dict[str, int] = {}
    for c in changes:
        outcomes[c["outcome"]] = outcomes.get(c["outcome"], 0) + 1
    for k, v in sorted(outcomes.items()):
        print(f"  {k:<16} {v}")
    decided = store.db.execute(
        "SELECT COUNT(*) n FROM events WHERE action IN ('status:approved','status:edited','status:rejected')").fetchone()["n"]
    edited = store.db.execute("SELECT COUNT(*) n FROM events WHERE action='status:edited'").fetchone()["n"]
    print(f"\nDecisions by your team: {decided}; edited before sending: "
          f"{round(100 * edited / decided) if decided else 0} %")
    gaps = []
    for r in rows:
        ev = store.db.execute("SELECT ts FROM events WHERE item_id=? AND action IN "
                              "('status:approved','status:edited') ORDER BY ts LIMIT 1", (r["id"],)).fetchone()
        a, b = _parse(r["created_at"]), _parse(ev["ts"]) if ev else None
        if a and b:
            gaps.append((b - a).total_seconds() / 60)
    if gaps:
        gaps.sort()
        print(f"Time from draft ready to the team's decision: median {gaps[len(gaps) // 2]:.0f} min "
              f"over {len(gaps)} item(s)")
        print("Compare it with how long a change request waited before. That gap is the benefit.")
    usage = store.usage_totals(since)
    print(f"\nModel calls: {usage['calls']} (input {usage['input_tokens']}, output {usage['output_tokens']} tokens)")
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
