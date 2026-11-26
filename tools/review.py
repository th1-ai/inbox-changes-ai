#!/usr/bin/env python3
"""tools/review.py - work the review queue: list / show / approve / edit / reject / send.

    python3 tools/review.py list [--status needs_human] [--kind email]
    python3 tools/review.py show <id>
    python3 tools/review.py approve <id> [--by "Dana"] [--note "..."]
    python3 tools/review.py edit <id> --body-file draft.txt [--subject "..."] [--by "Dana"]
    python3 tools/review.py reject <id> --reason "wrong tone"
    python3 tools/review.py retry <id>          # re-queue a failed send
    python3 tools/review.py send                # PMS change, then the email, for everything approved
    python3 tools/review.py stale               # go-live: mark the un-sent shadow queue stale

Only this tool writes `approved` / `edited` / `rejected`. `send` applies the stored PMS
change (only after approval, only in `mode: live`) and then sends the reply from the
mailbox the email arrived on, threaded to the guest's message. In `mode: shadow`
approve / edit / reject record the decision only and `send` is blocked.
A cancellation is never applied: the stored proposal is for a person to do in the PMS.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import handoff as ho  # noqa: E402
import intake  # noqa: E402
from core.adapters import get_pms  # noqa: E402
from core.adapters.base import AdapterError  # noqa: E402
from core.config import ConfigError, load_settings  # noqa: E402
from core.review import (WriteBlocked, approve, edit, list_queue, reject, retry,  # noqa: E402
                         show, stale_backlog)
from core.store import StoreError  # noqa: E402
from engine import apply_pms_change, check_config, open_store, pms_patch_of, sync_handoff  # noqa: E402


def _line(item) -> None:
    p = item.payload or {}
    mark = "[SAMPLE] " if item.is_sample else ""
    print(f"  {item.id[:8]}  {item.review_status:<14} {item.intent or '-':<14} "
          f"{mark}{str(p.get('subject', ''))[:48]}")


def _resolve(store, ident: str):
    """Accept the full id or a unique prefix (the list shows 8 characters)."""
    item = store.get_item(ident)
    if item is not None:
        return item
    rows = store.db.execute("SELECT id FROM items WHERE id LIKE ?", (ident + "%",)).fetchall()
    if len(rows) == 1:
        return store.get_item(rows[0]["id"])
    raise StoreError(f"no item {ident}" if not rows else f"{ident} matches {len(rows)} items")


def _note_reviewer(store, item, by: str | None) -> None:
    if by:
        fresh = store.get_item(item.id)
        store.set_fields(item.id, payload={**(fresh.payload or {}), "_approved_by": by})


def cmd_list(store, args) -> int:
    items = list_queue(store, status=args.status, kind=args.kind, limit=args.limit)
    if not items:
        print("Nothing is waiting for you.")
        return 0
    print(f"{len(items)} item(s) waiting:\n")
    for item in items:
        _line(item)
    print("\nRun `python3 tools/review.py show <id>` for the draft and the policy check.")
    return 0


def cmd_show(store, args) -> int:
    item = _resolve(store, args.id)
    detail = show(store, item.id)
    row = store.db.execute("SELECT * FROM change_requests WHERE item_id=?", (item.id,)).fetchone()
    if row is not None:
        detail["change_request"] = {k: row[k] for k in row.keys()}
    p = detail["item"]["payload"]
    detail["item"]["payload"] = {k: v for k, v in p.items() if not k.startswith("_")}
    print(json.dumps(detail, indent=2, ensure_ascii=False, default=str))
    return 0


def _after(store, item_id: str) -> None:
    sync_handoff(store, store.get_item(item_id))


def cmd_send(store, settings, args) -> int:
    claimed = store.claim_for_send(limit=args.limit)
    if not claimed:
        print("Nothing approved or edited is waiting to send.")
        return 0
    pms = get_pms(settings)
    sent = failed = 0
    for item in claimed:
        payload, draft = item.payload or {}, item.draft or {}
        try:
            how = apply_pms_change(settings, store, item, pms)
            if how == "manual":
                print(f"note {item.id[:8]}: the cancellation is yours to do in the PMS "
                      f"(see `show {item.id[:8]}`, change_request.pms_patch_json)")
            mailbox = payload.get("mailbox") or {}
            adapter = intake.mailbox_adapter(settings, mailbox)
            result = adapter.send(payload.get("from_email", ""), draft.get("subject", ""),
                                  draft.get("body", ""),
                                  reply_to_message_id=payload.get("message_id_header") or None,
                                  item=item)
        except WriteBlocked as exc:
            store.transition(item.id, "approved", "agent", {"blocked": str(exc)[:200]})
            print(f"blocked {item.id[:8]} (approval kept): {exc}")
            failed += 1
            continue
        except Exception as exc:  # noqa: BLE001 - record and move on, never crash the batch
            store.mark_send_failed(item.id, str(exc))
            print(f"failed {item.id[:8]}: {exc}")
            failed += 1
            _after(store, item.id)
            continue
        store.mark_sent(item.id, result.get("message_id"))
        ho.register_thread(result.get("message_id", ""), ho.CODE, item.id)
        _after(store, item.id)
        print(f"sent {item.id[:8]}")
        sent += 1
    print(f"\n{sent} sent, {failed} not sent.")
    return 0 if failed == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("list", help="what is waiting for a person")
    p.add_argument("--status", default=None)
    p.add_argument("--kind", default=None)
    p.add_argument("--limit", type=int, default=50)
    sub.add_parser("show", help="the draft, the policy check and the audit trail").add_argument("id")
    p = sub.add_parser("approve", help="approve the draft unchanged")
    p.add_argument("id")
    p.add_argument("--by", default=None, help="your name, written in the PMS note")
    p.add_argument("--note", default="")
    p = sub.add_parser("edit", help="rewrite the draft, then queue it")
    p.add_argument("id")
    p.add_argument("--body-file", required=True)
    p.add_argument("--subject", default=None)
    p.add_argument("--by", default=None)
    p.add_argument("--note", default="")
    p = sub.add_parser("reject", help="discard the draft")
    p.add_argument("id")
    p.add_argument("--reason", "--note", dest="reason", default="")
    sub.add_parser("retry", help="re-queue a failed send").add_argument("id")
    sub.add_parser("send", help="apply the PMS change and send everything approved").add_argument(
        "--limit", type=int, default=20)
    sub.add_parser("stale", help="go-live step: mark everything un-sent as stale")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        check_config(settings)
        ho.configure(settings)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    store = open_store(settings)
    try:
        if args.command == "list":
            return cmd_list(store, args)
        if args.command == "show":
            return cmd_show(store, args)
        if args.command == "send":
            return cmd_send(store, settings, args)
        if args.command == "stale":
            moved = stale_backlog(store)
            for iid in moved:
                _after(store, iid)
            print(f"marked {len(moved)} item(s) stale. Nothing from before go-live will be sent.")
            return 0
        item = _resolve(store, args.id)
        if args.command == "approve":
            approve(store, item.id, note=args.note)
            _note_reviewer(store, item, args.by)
            print(f"approved {item.id[:8]} - now in the send queue")
        elif args.command == "edit":
            draft = dict(item.draft or {})
            draft["body"] = Path(args.body_file).read_text(encoding="utf-8")
            if args.subject:
                draft["subject"] = args.subject
            edit(store, item.id, draft, note=args.note)
            _note_reviewer(store, item, args.by)
            print(f"edited {item.id[:8]} - now in the send queue")
        elif args.command == "reject":
            reject(store, item.id, reason=args.reason)
            print(f"rejected {item.id[:8]}")
        elif args.command == "retry":
            retry(store, item.id)
            print(f"queued {item.id[:8]} for another send attempt")
        _after(store, item.id)
        return 0
    except (StoreError, AdapterError, OSError) as exc:
        print(f"cannot do that: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
