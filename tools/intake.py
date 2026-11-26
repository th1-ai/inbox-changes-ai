"""tools/intake.py - get one uniform `Inbound` per email, by handoff or by IMAP.

Both ways end in the same shape and the same key (`handoff.dedup_key`), so the
same email can never become two items.

    handoff mode: claim files from <handoff dir>/queue/changes/ (the router did the prefilter)
    imap mode:    read each mailbox read-only, then run the shared prefilter (spec 12.8)

The gate (is this email a change request?) is a model task and lives in
tools/engine.py. The prefilter here is plain code.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import handoff as ho  # noqa: E402
from core.adapters import get_email  # noqa: E402
from core.adapters.base import Attachment, EmailMessage, save_attachments  # noqa: E402
from core.config import Settings, sub_data_dir  # noqa: E402
from core.redact import redact  # noqa: E402

AUTO_SUBJECT = re.compile(
    r"^\s*(auto(matic)?[ -]?reply|out of office|undeliverable|delivery status notification|"
    r"mail delivery failed)", re.I)


@dataclass
class Inbound:
    """One email, whichever way it arrived."""

    dedup_key: str
    mailbox: dict
    msg: EmailMessage
    via: str = "imap"                       # "imap" | "handoff"
    handoff: ho.Handoff | None = None
    route: dict = field(default_factory=dict)

    @property
    def handoff_id(self) -> str:
        return self.handoff.handoff_id if self.handoff else ho.handoff_id_for(self.dedup_key, 1)

    @property
    def fixture_id(self) -> str:
        """The id the mock provider looks up: the local part of the Message-ID, else the msg id."""
        mid = self.msg.message_id_header.strip().strip("<>")
        return mid.split("@")[0] if mid else self.msg.id

    def payload(self) -> dict:
        m = self.msg
        return {
            "from_email": m.from_email, "from_name": m.from_name, "to": list(m.to),
            "cc": list(m.cc), "subject": m.subject, "body": m.body_text,
            "received_at": m.received_at, "message_id_header": m.message_id_header,
            "thread_id": m.thread_id, "in_reply_to": m.in_reply_to, "references": m.references,
            "mailbox": dict(self.mailbox), "intake": self.via, "handoff_id": self.handoff_id,
            "route": dict(self.route),
            "attachments": [a.to_dict() for a in m.attachments],
        }


# --------------------------------------------------------------------------
# mailboxes
# --------------------------------------------------------------------------
def configured_mailboxes(settings: Settings) -> list[dict]:
    boxes = settings.agent_get("mailboxes", []) or []
    out = [{"name": str(b.get("name", "")), "address": str(b.get("address", "")).lower(),
            "env_prefix": str(b.get("env_prefix", "") or "")} for b in boxes if isinstance(b, dict)]
    if not out:
        address = str(settings.systems.email.get("mailbox", "") or settings.hotel.email).lower()
        out = [{"name": "default", "address": address, "env_prefix": ""}]
    return out


def own_addresses(settings: Settings) -> set[str]:
    addrs = {b["address"] for b in configured_mailboxes(settings) if b["address"]}
    addrs.add(str(settings.hotel.email).lower())
    addrs.add(str(settings.systems.email.get("mailbox", "") or "").lower())
    return {a for a in addrs if a}


def mailbox_adapter(settings: Settings, box: dict):
    """The adapter for one mailbox: IMAP per mailbox, the mock mailbox otherwise."""
    if settings.systems.email.adapter == "imap":
        from core.adapters.email_imap import ImapEmail
        return ImapEmail.for_mailbox(settings, env_prefix=box.get("env_prefix", ""),
                                     name=box.get("name", ""), address=box.get("address", ""))
    return get_email(settings)


# --------------------------------------------------------------------------
# prefilter (spec 12.8): auto mail, our own mail, newsletters
# --------------------------------------------------------------------------
def header(msg: EmailMessage, name: str) -> str:
    headers = (msg.extra or {}).get("headers") or {}
    for key, value in headers.items():
        if str(key).lower() == name.lower():
            return str(value or "").strip()
    return ""


def prefilter(settings: Settings, msg: EmailMessage) -> str:
    """"" when the email may go on, else the reason it is skipped."""
    domain = msg.from_email.split("@")[-1].lower()
    ota_domains = [str(d).lower() for d in (settings.agent_get("ota.sender_domains", []) or [])]
    is_ota = any(domain == d or domain.endswith("." + d) for d in ota_domains)
    auto = header(msg, "Auto-Submitted")
    if not is_ota and (
            (auto and auto.lower() != "no") or header(msg, "X-Autoreply")
            or header(msg, "X-Autorespond")
            or header(msg, "Precedence").lower() in ("bulk", "junk", "list")
            or AUTO_SUBJECT.search(msg.subject or "")):
        return "auto mail (auto-reply, bounce or bulk)"
    if msg.from_email.lower() in own_addresses(settings):
        return "our own mail"
    if header(msg, "List-Unsubscribe") and ho.thread_lookup(
            msg.in_reply_to or header(msg, "In-Reply-To"), msg.references) is None:
        return "newsletter (List-Unsubscribe, no thread match)"
    return ""


def _mailbox_for(settings: Settings, msg: EmailMessage, default: dict) -> dict:
    recipients = {a.lower() for a in (list(msg.to) + list(msg.cc))}
    for box in configured_mailboxes(settings):
        if box["address"] in recipients:
            return box
    return default


# --------------------------------------------------------------------------
# the two intakes
# --------------------------------------------------------------------------
def fetch_imap(settings: Settings, limit: int = 20) -> list[Inbound]:
    """Unread mail from every configured mailbox, read-only. No prefilter yet."""
    out: list[Inbound] = []
    boxes = configured_mailboxes(settings)
    seen: set[str] = set()
    for box in boxes:
        adapter = mailbox_adapter(settings, box)
        for msg in adapter.fetch_unread(limit=limit):
            real = box if settings.systems.email.adapter == "imap" else _mailbox_for(
                settings, msg, box)
            key = ho.dedup_key(msg, real["address"])
            if key in seen:
                continue
            seen.add(key)
            msg.extra = msg.extra or {}
            out.append(Inbound(dedup_key=key, mailbox=real, msg=msg, via="imap"))
    return out


def save_inbound_attachments(settings: Settings, inbound: Inbound) -> None:
    """Write attachment bytes to data/attachments/<dedup_key>/ (never on --dry-run)."""
    if settings.dry_run or not any(a.data for a in inbound.msg.attachments):
        return
    dest = sub_data_dir("attachments") / inbound.dedup_key
    save_attachments(inbound.msg.attachments, dest, relative_to=settings.root)


def _msg_from_handoff(h: ho.Handoff) -> EmailMessage:
    e = h.email
    atts = [Attachment(filename=a.get("filename", ""), content_type=a.get("content_type", ""),
                       size_bytes=int(a.get("size_bytes", 0) or 0), sha256=a.get("sha256", ""),
                       path=a.get("path", "")) for a in e.get("attachments", []) or []]
    return EmailMessage(
        id=h.dedup_key, thread_id=e.get("thread_id", ""),
        message_id_header=e.get("message_id_header", ""), references=e.get("references", ""),
        from_email=e.get("from_email", ""), from_name=e.get("from_name", ""),
        to=list(e.get("to", [])), cc=list(e.get("cc", [])), subject=e.get("subject", ""),
        body_text=redact(e.get("body_text", "")) or "", received_at=e.get("received_at", ""),
        in_reply_to=e.get("in_reply_to", ""), attachments=atts,
        extra={"language": e.get("language", ""), "auto_submitted": e.get("auto_submitted", False)})


def fetch_handoff(settings: Settings, limit: int | None = None) -> list[Inbound]:
    """Claim queue/changes/* (a peek on --dry-run) and wrap each file as an `Inbound`."""
    out = []
    waiting = [] if settings.dry_run else ho.list_claimed(ho.CODE)   # a paused pass resumes
    for h in waiting + ho.claim_next(ho.CODE, limit=limit):
        out.append(Inbound(dedup_key=h.dedup_key or ho.dedup_key(_msg_from_handoff(h),
                                                                  h.mailbox.get("address", "")),
                           mailbox=dict(h.mailbox), msg=_msg_from_handoff(h), via="handoff",
                           handoff=h, route=dict(h.route)))
    return out
