"""tools/handoff.py - the Inbox Engine handoff contract `inbox-handoff/1`.

One module, the same public functions in all nine Inbox Engine repos:

    dedup_key(msg, mailbox_address)         the key of one email
    resolve_intake(settings)                "handoff" or "imap"
    write_heartbeat(code)                   agents/<code>.heartbeat.json
    claim_email(dedup_key, owner, handoff_id)   exclusive claim (O_EXCL)
    claim_next(code)                        rename queue/<code>/* into claimed/<code>/
    finish(handoff, result)                 done/<code>/<date>/ (rewritten on later decisions)
    return_to_router(handoff, reason)       returned/
    register_thread(message_id, agent, item_id, quote_id)
    write_quote(quote) / read_quotes(status="open") / update_quote(quote_id, **fields)

Rules kept here and nowhere else:

- Every write is atomic: a file in `tmp/`, flush, fsync, then `os.replace`.
- A claim is `os.rename`; `FileNotFoundError` means another process took it.
- A `--dry-run` pass writes nothing: no claim, no rename, no heartbeat.
- A file with another `contract` value is left untouched (one warning line).
- Handoff files are internal state, not sends, so they are written in shadow mode too.

Call `configure(settings)` once per process. Without it the module loads the
settings itself.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, Settings, load_settings  # noqa: E402
from core.log import get_logger  # noqa: E402

CONTRACT = "inbox-handoff/1"
CODE = "changes"
SLUG = "inbox-changes-ai"
VERSION = "0.1.0"

DEFAULTS = {
    "dir": "../inbox-handoff", "router_stale_minutes": 15, "agent_stale_minutes": 60,
    "claim_timeout_minutes": 30, "ttl_hours": 4, "max_hops": 2, "retention_days": 30,
}

log = get_logger("handoff")


class HandoffError(RuntimeError):
    """A readable, one-line problem with the shared folder."""


# --------------------------------------------------------------------------
# the `result` object (spec 12.5). This block is byte-identical in all 9 repos.
# --------------------------------------------------------------------------
RESULT_KEYS = ("outcome", "by", "item_id", "review_status", "summary", "quote_id", "at")
OUTCOMES = ("drafted", "sent", "needs_human", "skipped", "failed")


def normalize_result(result: dict | None, by: str, at: str) -> dict:
    """Every key of spec 12.5 present; `item_id` is the core.store id as a string ("" = none).

    Unknown extra keys are kept. `at` is the time of this result.
    """
    out = {"outcome": "drafted", "by": by, "item_id": "", "review_status": "",
           "summary": "", "quote_id": "", **dict(result or {})}
    out["by"] = str(out.get("by") or by)
    out["item_id"] = "" if out.get("item_id") is None else str(out["item_id"])
    out["review_status"] = str(out.get("review_status") or "")
    out["summary"] = str(out.get("summary") or "")
    out["quote_id"] = str(out.get("quote_id") or "")
    out["at"] = at
    return out


def returned_result(reason: str, by: str, at: str) -> dict:
    """The `result` of a returned file: outcome `skipped`, the reason in `summary`."""
    return normalize_result({"outcome": "skipped", "review_status": "skipped",
                             "summary": reason[:300]}, by, at)


def forced_dir(settings: Any) -> str:
    """`INBOX_HANDOFF_DIR` from the environment wins over `handoff.dir`; ignored in `make demo`."""
    if getattr(settings, "demo", False):
        return ""
    return os.environ.get("INBOX_HANDOFF_DIR", "").strip()


_SETTINGS: Settings | None = None


def configure(settings: Settings) -> None:
    """Tell the module which settings (folder, dry-run, time zone) to use."""
    global _SETTINGS
    _SETTINGS = settings


def _settings() -> Settings:
    global _SETTINGS
    if _SETTINGS is None:
        _SETTINGS = load_settings()
    return _SETTINGS


def _cfg(key: str) -> Any:
    block = _settings().agent_get("handoff", {}) or {}
    return block.get(key, DEFAULTS[key])


def handoff_dir() -> Path:
    raw = Path(forced_dir(_settings()) or str(_cfg("dir"))).expanduser()
    return raw if raw.is_absolute() else (_settings().root / raw).resolve()


def _dry() -> bool:
    return bool(_settings().dry_run)


def _tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(_settings().hotel.timezone)
    except Exception:  # noqa: BLE001 - an unknown zone must not stop a pass
        return timezone.utc


def now_iso(offset: timedelta | None = None) -> str:
    when = datetime.now(timezone.utc) + (offset or timedelta())
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------
# keys (12.4)
# --------------------------------------------------------------------------
def _attr(msg: Any, name: str, default: Any = "") -> Any:
    if isinstance(msg, dict):
        return msg.get(name, default)
    return getattr(msg, name, default)


def _strip_id(value: str) -> str:
    return str(value or "").strip().strip("<>").strip().lower()


def dedup_key(msg: Any, mailbox_address: str) -> str:
    """First 16 hex chars of sha256(lower(mailbox) + LF + lower(message id without < >)).

    No Message-ID header: sha256(lower(from) + LF + subject + LF + received_at + LF + body[:500]).
    """
    message_id = _strip_id(_attr(msg, "message_id_header") or _attr(msg, "message_id"))
    if message_id:
        raw = str(mailbox_address or "").lower() + "\n" + message_id
    else:
        raw = "\n".join([str(_attr(msg, "from_email")).lower(), str(_attr(msg, "subject")),
                         str(_attr(msg, "received_at")), str(_attr(msg, "body_text"))[:500]])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def thread_key(message_id: str) -> str:
    return hashlib.sha256(_strip_id(message_id).encode("utf-8")).hexdigest()[:16]


def handoff_id_for(key: str, hop: int = 1) -> str:
    return f"ho_{key}_{hop}"


# --------------------------------------------------------------------------
# atomic files
# --------------------------------------------------------------------------
def _atomic_write(path: Path, data: dict) -> None:
    """tmp/<name>.<pid>.tmp -> flush -> fsync -> os.replace."""
    root = handoff_dir()
    tmp_dir = root / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"{path.name}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _ours(data: dict, path: Path) -> bool:
    """False (with one warning line) for a file of another contract version."""
    if data.get("contract") != CONTRACT:
        log.warn(f"{path.name}: contract {data.get('contract')!r} is not {CONTRACT}; left untouched")
        return False
    return True


# --------------------------------------------------------------------------
# the handoff object
# --------------------------------------------------------------------------
@dataclass
class Handoff:
    """One handoff file in memory. Unknown keys are kept on rewrite."""

    data: dict
    path: Path | None = None
    peeked: bool = False          # dry-run: listed but not claimed

    @property
    def handoff_id(self) -> str:
        return str(self.data.get("handoff_id", ""))

    @property
    def dedup_key(self) -> str:
        return str(self.data.get("dedup_key", ""))

    @property
    def status(self) -> str:
        return str(self.data.get("status", ""))

    @property
    def email(self) -> dict:
        return self.data.get("email") or {}

    @property
    def mailbox(self) -> dict:
        return self.data.get("mailbox") or {}

    @property
    def route(self) -> dict:
        return self.data.get("route") or {}

    def add_history(self, by: str, status: str, note: str) -> None:
        self.data.setdefault("history", []).append(
            {"at": now_iso(), "by": by, "status": status, "note": note})
        self.data["updated_at"] = now_iso()


# --------------------------------------------------------------------------
# intake mode (12.1)
# --------------------------------------------------------------------------
def intake_choice(settings: Settings | None = None) -> tuple[str, str]:
    """(mode, why). ``mode`` is "handoff" or "imap"; ``why`` is the log line."""
    if settings is not None:
        configure(settings)
    mode = str((_settings().agent_get("intake.mode", "auto")) or "auto").lower()
    if mode not in ("auto", "handoff", "imap"):
        raise ConfigError("intake.mode must be auto, handoff or imap (config/agent.yaml)")
    root = handoff_dir()
    if mode == "imap":
        return "imap", "intake: imap (intake.mode is imap)"
    if mode == "handoff":
        if not root.is_dir():
            raise HandoffError(f"handoff folder {_cfg('dir')} not found: run inbox-router-ai "
                               f"setup or set intake.mode: imap")
        return "handoff", "intake: handoff (intake.mode is handoff)"
    # auto
    contract = root / "CONTRACT"
    try:
        said = contract.read_text(encoding="utf-8").strip()
    except OSError:
        return "imap", f"intake: imap (no router folder at {_cfg('dir')})"
    if said != CONTRACT:
        return "imap", f"intake: imap (folder contract is {said!r}, not {CONTRACT})"
    beat = _read_json(root / "router.heartbeat.json") or {}
    when = _parse_iso(beat.get("at", ""))
    if when is None:
        return "imap", "intake: imap (router has not written a heartbeat)"
    age = (datetime.now(timezone.utc) - when).total_seconds() / 60
    if age > float(_cfg("router_stale_minutes")):
        return "imap", f"intake: imap (router last seen {int(age)} min ago)"
    return "handoff", f"intake: handoff (router seen {int(age)} min ago)"


def resolve_intake(settings: Settings) -> str:
    """"handoff" or "imap". Raises HandoffError for `handoff` with no folder."""
    return intake_choice(settings)[0]


def write_heartbeat(code: str = CODE) -> Path | None:
    """agents/<code>.heartbeat.json {at, slug, version, mode}. Nothing on --dry-run."""
    if _dry():
        return None
    path = handoff_dir() / "agents" / f"{code}.heartbeat.json"
    if not handoff_dir().is_dir():
        return None          # no shared folder: standalone, nothing to tell
    _atomic_write(path, {"at": now_iso(), "slug": SLUG, "version": VERSION,
                         "mode": _settings().mode})
    return path


# --------------------------------------------------------------------------
# claims (12.7)
# --------------------------------------------------------------------------
def claim_email(dedup_key: str, owner: str, handoff_id: str = "") -> bool:
    """Create claims/<dedup_key>.json with O_EXCL. True when ``owner`` now owns the email.

    An existing claim by the same owner counts as ours. Another owner: False.
    On --dry-run nothing is created; the answer says what would happen.
    """
    path = handoff_dir() / "claims" / f"{dedup_key}.json"
    existing = _read_json(path)
    if existing is not None:
        return existing.get("owner") == owner
    if _dry():
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"dedup_key": dedup_key, "owner": owner, "handoff_id": handoff_id,
                       "at": now_iso()}, ensure_ascii=False)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        other = _read_json(path) or {}
        return other.get("owner") == owner
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())
    return True


def claim_owner(dedup_key: str) -> str:
    """Who owns the claim for this email ("" when nobody)."""
    return str((_read_json(handoff_dir() / "claims" / f"{dedup_key}.json") or {}).get("owner", ""))


# --------------------------------------------------------------------------
# queue -> claimed -> done / returned (12.5, 12.6)
# --------------------------------------------------------------------------
def claim_next(code: str = CODE, limit: int | None = None) -> list[Handoff]:
    """Claim every file in queue/<code>/ by renaming it into claimed/<code>/.

    Oldest first. A lost race (FileNotFoundError) is skipped silently. A file of
    another contract is left in place. On --dry-run files are read, not moved.
    """
    queue = handoff_dir() / "queue" / code
    if not queue.is_dir():
        return []
    claimed_dir = handoff_dir() / "claimed" / code
    out: list[Handoff] = []
    for path in sorted(p for p in queue.iterdir() if p.suffix == ".json" and p.is_file()):
        if limit is not None and len(out) >= limit:
            break
        data = _read_json(path)
        if data is None or not _ours(data, path):
            continue
        if _dry():
            out.append(Handoff(copy.deepcopy(data), path, peeked=True))
            continue
        target = claimed_dir / path.name
        claimed_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(path, target)
        except FileNotFoundError:
            continue
        handoff = Handoff(data, target)
        handoff.data["status"] = "claimed"
        handoff.data["attempts"] = int(data.get("attempts", 0))
        handoff.add_history(SLUG, "claimed", "claimed by the agent")
        _atomic_write(target, handoff.data)
        out.append(handoff)
    return out


def list_claimed(code: str = CODE) -> list[Handoff]:
    """Files this agent already claimed and has not finished (a pass that paused resumes them)."""
    base = handoff_dir() / "claimed" / code
    if not base.is_dir():
        return []
    out = []
    for path in sorted(p for p in base.iterdir() if p.suffix == ".json" and p.is_file()):
        data = _read_json(path)
        if data is not None and _ours(data, path):
            out.append(Handoff(data, path))
    return out


def _local_date() -> str:
    return datetime.now(_tz()).strftime("%Y-%m-%d")


def find_done(handoff_id: str, code: str = CODE) -> Path | None:
    base = handoff_dir() / "done" / code
    if not base.is_dir():
        return None
    for path in sorted(base.glob(f"*/{handoff_id}.json")):
        return path
    return None


def finish(handoff: Handoff, result: dict) -> Path | None:
    """Write ``result`` and move the file to done/<code>/<date>/<handoff_id>.json.

    A handoff that is already done is rewritten in place, so the done file is
    always the latest truth (the team approved, edited, rejected or sent).
    ``result`` keys: outcome, item_id, review_status, summary, quote_id.
    """
    if _dry() or handoff.peeked:
        return None
    result = normalize_result(result, SLUG, now_iso())
    handoff.data["result"] = result
    already_done = handoff.status == "done"
    handoff.data["status"] = "done"
    handoff.add_history(SLUG, "done", f"{result['outcome']}: {result['summary']}"[:200])
    if already_done and handoff.path is not None and handoff.path.exists():
        target = handoff.path
    else:
        target = handoff_dir() / "done" / CODE / _local_date() / f"{handoff.handoff_id}.json"
    _atomic_write(target, handoff.data)
    old = handoff.path
    handoff.path = target
    if old is not None and old != target:
        try:
            old.unlink()
        except FileNotFoundError:
            pass
    return target


def return_to_router(handoff: Handoff, reason: str) -> Path | None:
    """Not mine or cannot do: returned/<handoff_id>.json, outcome skipped."""
    if _dry() or handoff.peeked:
        return None
    handoff.data["status"] = "returned"
    handoff.data["result"] = returned_result(reason, SLUG, now_iso())
    handoff.add_history(SLUG, "returned", reason[:200])
    target = handoff_dir() / "returned" / f"{handoff.handoff_id}.json"
    _atomic_write(target, handoff.data)
    old = handoff.path
    handoff.path = target
    if old is not None and old != target:
        try:
            old.unlink()
        except FileNotFoundError:
            pass
    return target


def load_handoff(handoff_id: str, code: str = CODE) -> Handoff | None:
    """Find a handoff file we own (done or claimed) by its id."""
    done = find_done(handoff_id, code)
    path = done or (handoff_dir() / "claimed" / code / f"{handoff_id}.json")
    data = _read_json(path) if path.exists() else None
    return Handoff(data, path) if data and _ours(data, path) else None


# --------------------------------------------------------------------------
# threads (12.7)
# --------------------------------------------------------------------------
def register_thread(message_id: str, agent: str, item_id: str, quote_id: str = "") -> Path | None:
    """threads/<thread_key>.json: a Message-ID we SENT. Call right after a real send."""
    if _dry() or not message_id or not handoff_dir().is_dir():
        return None
    path = handoff_dir() / "threads" / f"{thread_key(message_id)}.json"
    _atomic_write(path, {"message_id": message_id, "agent": agent, "item_id": str(item_id),
                         "quote_id": quote_id, "at": now_iso()})
    return path


def thread_lookup(*message_ids: str) -> dict | None:
    """The thread record for the first known Message-ID, else None."""
    for raw in message_ids:
        for part in re.findall(r"<[^<>]+>|\S+", str(raw or "")):
            data = _read_json(handoff_dir() / "threads" / f"{thread_key(part)}.json")
            if data:
                return data
    return None


# --------------------------------------------------------------------------
# quotes (12.7): written by enquiry, groups, events; kept here so every repo has the same module
# --------------------------------------------------------------------------
def _quote_path(quote_id: str) -> Path:
    if not re.fullmatch(r"Q-(ENQ|GRP|EVT)-\d{8}-\d{4}", str(quote_id)):
        raise HandoffError(f"bad quote id {quote_id!r}: expected Q-<ENQ|GRP|EVT>-<YYYYMMDD>-<NNNN>")
    return handoff_dir() / "quotes" / f"{quote_id}.json"


def write_quote(quote: dict) -> Path | None:
    """quotes/<quote_id>.json. Fills contract, status=open and updated_at when absent."""
    if _dry():
        return None
    body = {"contract": CONTRACT, "status": "open", "shadow": False, "chases": [],
            "closed_reason": "", **quote}
    body["updated_at"] = now_iso()
    path = _quote_path(str(body.get("quote_id", "")))
    _atomic_write(path, body)
    return path


def read_quotes(status: str | None = "open") -> list[dict]:
    """Every quote with this status (None = all), oldest first."""
    base = handoff_dir() / "quotes"
    if not base.is_dir():
        return []
    out = []
    for path in sorted(base.glob("*.json")):
        data = _read_json(path)
        if data is None or not _ours(data, path):
            continue
        if status is None or data.get("status") == status:
            out.append(data)
    return out


def update_quote(quote_id: str, **fields: Any) -> dict | None:
    """Merge ``fields`` into one quote file. Returns the new content, None when absent."""
    path = _quote_path(quote_id)
    data = _read_json(path)
    if data is None or not _ours(data, path):
        return None
    data.update(fields)
    data["updated_at"] = now_iso()
    if not _dry():
        _atomic_write(path, data)
    return data
