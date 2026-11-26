#!/usr/bin/env python3
"""tools/run.py - Inbox Changes AI's main loop: intake -> gate -> extract -> policy -> reply -> queue.

    python3 tools/run.py --once
    python3 tools/run.py --watch
    python3 tools/run.py --once --dry-run
    python3 tools/run.py --once --limit 5 --provider mock

One pass reads change requests (from the router's handoff folder or from the
agent's own mailboxes), checks the policy first, and queues a draft for your team.
It never sends and never changes the PMS: `tools/review.py send` does that after
a person approves, and only in `mode: live`.

Exit codes: 0 ok, 3 waiting on an `interactive` answer, 1 a real error.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import handoff as ho  # noqa: E402
import intake  # noqa: E402
import policy_engine as pe  # noqa: E402
from core.adapters import get_pms  # noqa: E402
from core.adapters.base import AdapterError  # noqa: E402
from core.config import ConfigError, load_settings  # noqa: E402
from core.llm import LLMError, LLMPendingInteractive  # noqa: E402
from core.log import Run, get_logger, summary_line  # noqa: E402
from core.review import WriteBlocked  # noqa: E402
from core.store import StoreError  # noqa: E402
from engine import Context, check_config, open_store, process_inbound, skip  # noqa: E402

log = get_logger("run", quiet=True)


def one_pass(settings, store, ctx, *, limit: int, verbose: bool = True) -> tuple[int, dict]:
    stats = {"processed": 0, "drafted": 0, "needs_human": 0, "sent": 0, "skipped": 0}
    with Run("main", settings, store) as run:
        mode, why = ho.intake_choice(settings)
        print(why)
        log.info("intake", mode=mode, why=why)
        ho.write_heartbeat()
        inbounds = (intake.fetch_handoff(settings, limit=limit) if mode == "handoff"
                    else intake.fetch_imap(settings, limit=limit))
        seen = store.already_processed("email", [i.dedup_key for i in inbounds])
        for inbound in inbounds:
            if inbound.dedup_key in seen:
                stats["skipped"] += 1
                if inbound.handoff is not None:
                    ho.finish(inbound.handoff, {"outcome": "skipped", "summary":
                                                "duplicate: this email is already an item"})
                continue
            if inbound.via == "imap":
                reason = intake.prefilter(settings, inbound.msg)
                if reason:
                    item = store.upsert_item("email", inbound.dedup_key, kind="email",
                                             payload=inbound.payload())
                    skip(store, item, inbound, f"prefilter: {reason}")
                    stats["skipped"] += 1
                    continue
                intake.save_inbound_attachments(settings, inbound)
            try:
                item, did_work = process_inbound(ctx, store, inbound)
            except LLMPendingInteractive as exc:
                run.stats = dict(stats)
                print(str(exc))
                return 3, stats
            if not did_work:
                stats["skipped"] += 1
                continue
            if item.review_status == "skipped":
                stats["skipped"] += 1
                continue
            stats["processed"] += 1
            stats["drafted"] += 1
            if item.review_status == "needs_human":
                stats["needs_human"] += 1
            log.info("queued", item_id=item.id, intent=item.intent, status=item.review_status)
            if verbose:
                d = item.draft or {}
                print(f"  {(item.payload or {}).get('subject', '')[:40]:<40} {item.intent}: "
                      f"{d.get('outcome', '-')} -> {item.review_status}")
        reaped = store.reap_stuck_sending()
        if reaped:
            log.warn("reaped stuck sends", count=len(reaped))
        run.stats = dict(stats)
    return 0, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="run a single pass (default)")
    group.add_argument("--watch", action="store_true", help="keep running on --poll-seconds")
    parser.add_argument("--dry-run", action="store_true",
                        help="compute everything, write nothing (no claims, no heartbeat)")
    parser.add_argument("--limit", type=int, default=20, help="max emails per mailbox per pass")
    parser.add_argument("--provider", default=None, help="override llm.provider for this run")
    parser.add_argument("--poll-seconds", type=int, default=120)
    parser.add_argument("--job", default=None, help="schedule job name (only `main` exists)")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(provider=args.provider, dry_run=args.dry_run)
        check_config(settings)
        ho.configure(settings)
        policy = pe.load_policy(settings.root, str(settings.agent_get(
            "policy_file", "knowledge/change-policy.yaml")), allow_example=settings.demo)
    except (ConfigError, pe.PolicyError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    store = open_store(settings)
    try:
        ctx = Context(settings, get_pms(settings), policy, provider=args.provider)
        while True:
            code, stats = one_pass(settings, store, ctx, limit=args.limit)
            print(summary_line(stats, settings.mode))
            if code != 0 or not args.watch:
                return code
            time.sleep(args.poll_seconds)
    except ho.HandoffError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except AdapterError as exc:
        print(f"integration error: {exc}", file=sys.stderr)
        print("Run `make doctor` to see what is missing and how to fix it.", file=sys.stderr)
        return 1
    except (LLMError, StoreError, WriteBlocked) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
