"""tools/engine.py - Inbox Changes AI: one email in, one reviewed draft out.

    gate (imap only) -> claim -> extract -> decide (policy_engine) -> reply -> amount check -> queue

Rules decide, the model writes. The three model tasks (`gate`, `extract`, `reply`)
all go through `core.llm.complete` with a JSON schema. Every stage result is cached
on the item (payload keys that start with `_`), so an `interactive` pause in a later
stage never repeats an earlier one.

Shared by tools/run.py, tools/demo.py and tools/review.py.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import handoff as ho  # noqa: E402
import policy_engine as pe  # noqa: E402
from core.adapters.base import PMS  # noqa: E402
from core.config import ConfigError, Settings  # noqa: E402
from core.llm import LLMSchemaError, complete  # noqa: E402
from core.log import get_logger  # noqa: E402
from core.store import Item, Store, utcnow  # noqa: E402
from core.templates import build_prompt  # noqa: E402
from intake import Inbound  # noqa: E402

log = get_logger("engine", quiet=True)   # the decision lines go to data/logs/*.jsonl
SCHEMAS_DIR = REPO_ROOT / "prompts" / "schemas"
OUR_INTENTS = ("date_change", "cancellation", "late_checkout", "early_checkin",
               "room_change", "name_change", "thread_reply")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS change_requests (
    item_id TEXT PRIMARY KEY,
    reservation_id TEXT,
    request_type TEXT,
    old_json TEXT,
    new_json TEXT,
    policy_rule TEXT,
    outcome TEXT,
    fee REAL,
    old_total REAL,
    new_total REAL,
    difference REAL,
    pms_patch_json TEXT,
    pms_applied_at TEXT,
    created_at TEXT
);
"""


def _schema(name: str) -> dict:
    return json.loads((SCHEMAS_DIR / f"{name}.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------
# config and store
# --------------------------------------------------------------------------
def check_config(settings: Settings) -> None:
    """Refuse `send` for guest-facing actions: the whole pack is locked to `draft`."""
    for key in ("autonomy", "actions.guest_reply", "actions.pms_change"):
        value = str(settings.agent_get(key, "draft") or "draft").lower()
        if value in ("send", "auto", "auto_send"):
            raise ConfigError(
                f"{key}: send is not allowed. Every guest-facing action of the Inbox Engine pack "
                f"stays `draft`: set {key}: draft in config/agent.yaml.")
    mode = str(settings.agent_get("intake.mode", "auto")).lower()
    if mode not in ("auto", "handoff", "imap"):
        raise ConfigError("intake.mode must be auto, handoff or imap (config/agent.yaml).")


def open_store(settings: Settings, path: Path | str | None = None) -> Store:
    """The agent store. On --dry-run: an in-memory copy of the real database, so a rehearsal
    sees what is already processed and writes nothing."""
    if settings.dry_run:
        store = Store(settings, path=":memory:")
        real = settings.db_path()
        if real.exists():
            src = sqlite3.connect(f"file:{real}?mode=ro", uri=True)
            try:
                src.backup(store.db)
            finally:
                src.close()
    else:
        store = Store(settings, path=path)
    store.migrate(SCHEMA_SQL)
    return store


@dataclass
class Context:
    """Per-pass lookups: the PMS, the policy and small caches."""

    settings: Settings
    pms: PMS
    policy: dict
    provider: str | None = None
    _res: dict = field(default_factory=dict)
    _types: list | None = None

    def reservations(self, received_day):
        if received_day not in self._res:
            end = received_day + timedelta(days=800)
            self._res[received_day] = self.pms.list_reservations(received_day.isoformat(),
                                                                 end.isoformat())
        return self._res[received_day]

    def room_types(self):
        if self._types is None:
            self._types = self.pms.list_room_types()
        return self._types


# --------------------------------------------------------------------------
# model tasks
# --------------------------------------------------------------------------
def _item_view(inbound: Inbound, extra: dict | None = None) -> dict:
    m = inbound.msg
    view = {"from_email": m.from_email, "from_name": m.from_name, "subject": m.subject,
            "body": m.body_text, "received_at": m.received_at}
    view.update(extra or {})
    return view


def _ask(task: str, ctx: Context, store: Store, item: Item, inbound: Inbound,
         view: dict, **vars) -> dict:
    prompt = build_prompt(task, settings=ctx.settings, item=view, fixture_id=inbound.fixture_id, **vars)
    result = complete(task, prompt, _schema(task), settings=ctx.settings, provider=ctx.provider,
                      store=store, item_id=item.id, fixture_id=inbound.fixture_id)
    return result.data or {}


def _cache(store: Store, item: Item, key: str, value: dict) -> Item:
    payload = {**(item.payload or {}), key: value}
    return store.set_fields(item.id, payload=payload) or item


def skip(store: Store, item: Item, inbound: Inbound, reason: str) -> Item:
    """Move an item out of `new` for good: never classified twice."""
    item = _cache(store, item, "_skip_reason", {"reason": reason})
    log.info("skipped", item_id=item.id, reason=reason)
    if inbound.handoff is not None:
        ho.return_to_router(inbound.handoff, reason)
    return store.transition(item.id, "skipped", actor="agent", detail={"reason": reason})


def _reply_language(settings: Settings, lang: str) -> str:
    return lang if lang in settings.hotel.languages else settings.hotel.default_language


def reply_facts(d: pe.Decision, settings: Settings, req: dict, language: str) -> dict:
    """What the reply task may say. Every amount is already formatted in hotel.currency."""
    cur = settings.hotel.currency
    res = d.reservation or {}
    facts = {
        "request_type": d.request_type, "stance": d.stance, "outcome": d.outcome,
        "policy_line": d.policy_line, "reply_language": language, "missing": d.missing,
        "time_wanted": d.time_wanted,
        "booking": {"check_in": res.get("check_in", ""), "check_out": res.get("check_out", ""),
                    "room_type": res.get("room_type_name", ""),
                    "total_text": pe.money(d.old_total, cur) if d.old_total is not None else ""},
        "new_check_in": d.new_check_in, "new_check_out": d.new_check_out,
        "fee_text": pe.money(d.fee, cur) if d.fee else "",
        "new_total_text": pe.money(d.new_total, cur) if d.new_total is not None else "",
        "difference_text": ("" if d.difference is None else
                            ("+" if d.difference >= 0 else "-") + pe.money(abs(d.difference), cur)),
        "new_room_type": req.get("new_room_type", ""),
        "new_guest_name": req.get("new_guest_name", ""),
        "alternatives": [
            {"kind": a["kind"], "check_in": a.get("check_in", ""), "check_out": a.get("check_out", ""),
             "room_type": a.get("room_type_name", ""), "new_total_text": pe.money(a["new_total"], cur),
             "difference_text": ("+" if a["difference"] >= 0 else "-") + pe.money(abs(a["difference"]), cur)}
            for a in d.alternatives],
    }
    return facts


def _upsert_change_row(store: Store, item: Item, d: pe.Decision) -> None:
    res = d.reservation or {}
    new = {"check_in": d.new_check_in, "check_out": d.new_check_out,
           "room_type_id": d.new_room_type_id, "time": d.time_wanted}
    store.db.execute(
        "INSERT OR REPLACE INTO change_requests (item_id, reservation_id, request_type, old_json, "
        "new_json, policy_rule, outcome, fee, old_total, new_total, difference, pms_patch_json, "
        "pms_applied_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,"
        "(SELECT pms_applied_at FROM change_requests WHERE item_id=?),?)",
        (item.id, res.get("id", ""), d.request_type, json.dumps(res), json.dumps(new),
         d.rule, d.outcome, d.fee, d.old_total, d.new_total, d.difference,
         json.dumps(d.pms_patch) if d.pms_patch else None, item.id, utcnow()))


# --------------------------------------------------------------------------
# the pipeline
# --------------------------------------------------------------------------
def process_inbound(ctx: Context, store: Store, inbound: Inbound) -> tuple[Item, bool]:
    """Gate (imap) -> claim -> extract -> decide -> reply -> queue. Idempotent and resumable.

    Returns ``(item, did_work)``. ``did_work`` is False for an item an earlier pass finished.
    A pause on the `interactive` provider (LLMPendingInteractive) propagates to run.py.
    """
    settings = ctx.settings
    item = store.upsert_item("email", inbound.dedup_key, kind="email", payload=inbound.payload())
    if item.review_status != "new" or (item.draft is not None and item.intent):
        return item, False
    msg = inbound.msg

    # 1. gate: only in imap mode. The router already did this in handoff mode.
    if inbound.via == "imap":
        gate = (item.payload or {}).get("_gate")
        if not gate:
            gate = _ask("gate", ctx, store, item, inbound, _item_view(inbound))
            item = _cache(store, item, "_gate", gate)
        need = float(settings.agent_get("intake.gate_confidence", 0.80))
        if not gate.get("is_mine") or gate.get("intent") not in OUR_INTENTS \
                or float(gate.get("confidence", 0)) < need:
            return skip(store, item, inbound,
                        f"gate: not a change request ({gate.get('intent')}, "
                        f"confidence {float(gate.get('confidence', 0)):.2f})"), True
        # the claim comes AFTER the gate has resolved (a pending gate leaves no claim behind)
        if not ho.claim_email(inbound.dedup_key, ho.SLUG, inbound.handoff_id):
            return skip(store, item, inbound, f"claimed by {ho.claim_owner(inbound.dedup_key)}"), True
        router_flag = False
    else:
        router_flag = bool(inbound.route.get("needs_person"))

    # 2. extract
    req = (item.payload or {}).get("_extract")
    if not req:
        try:
            req = _ask("extract", ctx, store, item, inbound, _item_view(inbound))
        except LLMSchemaError as exc:
            store.set_fields(item.id, error=str(exc))
            return _to_review(store, item, inbound, "needs_human", intent="other"), True
        item = _cache(store, item, "_extract", req)
    kind = str(req.get("request_type", "other"))
    if kind == "other" and inbound.via == "handoff":
        return skip(store, item, inbound, "extract: not a change request"), True

    # 3. decide (plain code)
    decision = (item.payload or {}).get("_decision")
    if not decision:
        received = pe.received_date(msg.received_at, settings.hotel.timezone)
        d = pe.decide(
            ctx.policy, req, reservations=ctx.reservations(received), from_email=msg.from_email,
            received_at=msg.received_at, tz_name=settings.hotel.timezone,
            room_types=ctx.room_types(),
            rates_for=lambda a, b: ctx.pms.get_rates(a, b),
            alt_cfg=settings.agent_get("alternatives", {}) or {},
            router_needs_person=router_flag, email_text=f"{msg.subject}\n{msg.body_text}",
            hotel_languages=settings.hotel.languages,
            confidence_threshold=float(settings.agent_get("confidence_threshold", 0.80)))
        if kind == "thread_reply":
            d.needs_human, d.stance = True, "team_check"
            d.reasons.append("a reply in a thread this agent wrote")
        decision = d.to_dict()
        item = _cache(store, item, "_decision", decision)
        log.info("decision", item_id=item.id, line=d.log_line())
    d = pe.Decision(**decision)
    if not store.db.execute("SELECT 1 FROM change_requests WHERE item_id=?", (item.id,)).fetchone():
        _upsert_change_row(store, item, d)
    thread = ho.thread_lookup(msg.in_reply_to, msg.references)
    if thread and "_thread" not in (item.payload or {}):
        item = _cache(store, item, "_thread", thread)

    # 4. reply (model writes, rules check)
    language = _reply_language(settings, str(req.get("language", "")))
    facts = reply_facts(d, settings, req, language)
    try:
        reply = _ask("reply", ctx, store, item, inbound, _item_view(inbound, {"facts": facts}))
    except LLMSchemaError as exc:
        store.set_fields(item.id, error=str(exc))
        return _to_review(store, item, inbound, "needs_human", intent=kind, d=d), True
    subject = str(reply.get("subject") or "").strip() or msg.subject
    if not subject.lower().startswith(("re:", "res:", "aw:")):
        subject = "Re: " + (msg.subject or subject)
    body = str(reply.get("body", ""))
    reasons = list(d.reasons)
    human = d.needs_human or bool(reply.get("needs_human"))
    if reply.get("needs_human") and reply.get("reason"):
        reasons.append(f"the draft asks for a person: {reply['reason']}")
    stray = pe.unexpected_amounts(body, d.allowed_amounts())
    if stray:
        human = True
        reasons.append("the draft names an amount the policy check did not compute: "
                       + ", ".join(pe.money(a, settings.hotel.currency) for a in stray))
    draft = {"subject": subject, "body": body, "language": language,
             "needs_human": human, "reasons": reasons, "outcome": d.outcome,
             "rule": d.rule, "policy_line": d.policy_line}
    store.set_fields(item.id, draft=draft)
    store.set_fields(item.id, intent=kind, confidence=float(req.get("confidence", 0.0)))
    item = store.get_item(item.id) or item
    return _to_review(store, item, inbound, "needs_human" if human else "pending_review",
                      intent=kind, d=d), True


def _to_review(store: Store, item: Item, inbound: Inbound, status: str, *, intent: str,
               d: pe.Decision | None = None) -> Item:
    if item.intent is None:
        store.set_fields(item.id, intent=intent)
    updated = store.transition(item.id, status, actor="agent",
                               detail={"intent": intent, "outcome": d.outcome if d else ""})
    sync_handoff(store, updated)
    return updated


# --------------------------------------------------------------------------
# the handoff done file always shows the latest truth
# --------------------------------------------------------------------------
def outcome_for(status: str) -> str:
    return {"needs_human": "needs_human", "pending_review": "drafted", "approved": "drafted",
            "edited": "drafted", "sending": "drafted", "sent": "sent", "auto_sent": "sent",
            "rejected": "skipped", "failed": "failed", "stale": "skipped"}.get(status, "drafted")


def sync_handoff(store: Store, item: Item) -> None:
    """Rewrite the done file of a handoff item after a review decision. No-op in imap mode."""
    payload = item.payload or {}
    if payload.get("intake") != "handoff" or not payload.get("handoff_id"):
        return
    h = ho.load_handoff(payload["handoff_id"])
    if h is None:
        return
    draft = item.draft or {}
    ho.finish(h, {"outcome": outcome_for(item.review_status), "item_id": item.id,
                  "review_status": item.review_status,
                  "summary": (draft.get("policy_line") or draft.get("outcome") or "")[:200]})


# --------------------------------------------------------------------------
# the PMS change, applied only after approval (live mode)
# --------------------------------------------------------------------------
def pms_patch_of(store: Store, item: Item) -> dict | None:
    row = store.db.execute("SELECT pms_patch_json, pms_applied_at FROM change_requests "
                           "WHERE item_id=?", (item.id,)).fetchone()
    if row is None or not row["pms_patch_json"] or row["pms_applied_at"]:
        return None
    return json.loads(row["pms_patch_json"])


def apply_pms_change(settings: Settings, store: Store, item: Item, pms: PMS) -> str:
    """Apply the stored change through the PMS adapter. The write guard decides.

    Returns "none", "manual" (a cancellation: a person does it in the PMS) or "applied".
    Raises `core.review.WriteBlocked` in shadow mode and on --dry-run: nothing is written.
    """
    patch = pms_patch_of(store, item)
    if patch is None:
        return "none"
    if patch.get("manual") or patch.get("action") == "cancel_reservation":
        return "manual"
    reviewer = (item.payload or {}).get("_approved_by") or "the team"
    rid = patch["reservation_id"]
    if patch["action"] == "update_reservation":
        pms.update_reservation(rid, patch["patch"], item=item)
    elif patch["action"] == "add_note":
        pms.add_note(rid, str(patch["text"]).replace("{reviewer}", reviewer), item=item)
    else:
        return "none"
    store.db.execute("UPDATE change_requests SET pms_applied_at=? WHERE item_id=?",
                     (utcnow(), item.id))
    store.record_event(item.id, "agent", "pms_change", {"patch": patch})
    return "applied"
