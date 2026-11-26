#!/usr/bin/env python3
"""tools/demo.py - the whole loop on the bundled fixtures, zero credentials.

    make demo
    python3 tools/demo.py

Forces the `mock` provider, `shadow` mode and `mock` adapters, so it works on a
fresh clone with an empty .env. Two stages, each with its own database in data/demo/:

  1. imap mode: the mock mailbox (fixtures/inbound/) -> prefilter -> gate -> policy -> draft
  2. handoff mode: a staged copy of fixtures/handoff/ (what the router would write)

Prints the line every check reads:   DEMO OK - 7 items processed, 7 drafted, 0 sent (shadow)
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import handoff as ho  # noqa: E402
import policy_engine as pe  # noqa: E402
from core.adapters import get_pms  # noqa: E402
from core.config import ConfigError, load_settings, sub_data_dir  # noqa: E402
from core.log import summary_line  # noqa: E402
from engine import Context, check_config, open_store  # noqa: E402
from run import one_pass  # noqa: E402


def _show(store, title: str) -> None:
    print(f"\n{title}")
    for item in store.list_items(kind="email", limit=100, order="rowid ASC"):
        p = item.payload or {}
        skip = (p.get("_skip_reason") or {}).get("reason", "")
        if item.review_status == "skipped":
            print(f"  {p.get('subject', '')[:44]:<44} -> skipped ({skip})")
            continue
        draft = item.draft or {}
        print(f"  {p.get('subject', '')[:44]:<44} -> {item.intent}: {draft.get('outcome', '-')}"
              f" [{draft.get('rule', '')[:34]}] status={item.review_status}")


def main() -> int:
    try:
        settings = load_settings(demo=True)
        check_config(settings)
        policy = pe.load_policy(settings.root, str(settings.agent_get(
            "policy_file", "knowledge/change-policy.yaml")), allow_example=True)
    except (ConfigError, pe.PolicyError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    demo_dir = sub_data_dir("demo")
    for old in demo_dir.iterdir():
        shutil.rmtree(old) if old.is_dir() else old.unlink()
    handoff_conf = settings.agent.setdefault("handoff", {})
    intake_conf = settings.agent.setdefault("intake", {})

    print("Inbox Changes AI demo - sample emails from fixtures/inbound/ (The Marlow House)\n")
    # ---- stage 1: imap mode ------------------------------------------------
    intake_conf["mode"] = "imap"
    handoff_conf["dir"] = str(demo_dir / "imap-folder")
    ho.configure(settings)
    store = open_store(settings, path=demo_dir / "demo.db")
    ctx = Context(settings, get_pms(settings), policy, provider="mock")
    code, stats = one_pass(settings, store, ctx, limit=50, verbose=False)
    if code != 0 or not stats["processed"]:
        print("demo found no change requests in fixtures/inbound/", file=sys.stderr)
        return 1
    _show(store, "What the agent did with each email (mode: shadow, nothing sent):")
    print(f"\n{stats['needs_human']} of {stats['processed']} need a person to decide first "
          f"(outside policy, no booking match, a lower total, or a language the hotel does not serve).")
    print("Nothing was sent and no PMS change was made: mode is shadow, and the demo never calls send().")
    store.close()

    # ---- stage 2: handoff mode ---------------------------------------------
    folder = demo_dir / "inbox-handoff"
    shutil.copytree(REPO_ROOT / "fixtures" / "handoff", folder)
    intake_conf["mode"] = "handoff"
    handoff_conf["dir"] = str(folder)
    ho.configure(settings)
    store2 = open_store(settings, path=demo_dir / "demo-handoff.db")
    code2, stats2 = one_pass(settings, store2, ctx, limit=50, verbose=False)
    done = sorted((folder / "done" / ho.CODE).glob("*/*.json"))
    _show(store2, "Handoff mode (files the router would have written to queue/changes/):")
    print(f"  {stats2['processed']} claimed and drafted, {len(done)} done file(s) in done/changes/")
    keys = {json.loads(p.read_text())["dedup_key"] for p in done}
    print(f"  dedup keys of the done files: {', '.join(sorted(keys))} (the same keys the imap stage used)")
    store2.close()
    if code2 != 0 or not stats2["processed"]:
        print("demo handoff stage failed", file=sys.stderr)
        return 1
    print("\nNext: `make review` to see the drafts, or read workflows/10-change.md.\n")
    print(f"DEMO OK — {summary_line(stats, settings.mode)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
