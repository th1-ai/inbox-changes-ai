"""Shared helpers for the Inbox Changes AI tests (not a test module)."""

from __future__ import annotations

import json
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from core.adapters import get_pms  # noqa: E402
from core.adapters.base import Guest, RateRow, Reservation, RoomType  # noqa: E402
from core.config import load_settings, repo_root  # noqa: E402

import handoff as ho  # noqa: E402
import policy_engine as pe  # noqa: E402
from engine import Context, open_store  # noqa: E402

TZ = "America/New_York"
BOX = "reservations@example.com"


def make_settings(tmp_path, *, mode="shadow", provider="mock", intake="imap", dry_run=False,
                  agent_patch=None):
    """Settings on the sandbox (conftest) with the handoff folder in tmp_path."""
    settings = load_settings(provider=provider, mode=mode, dry_run=dry_run)
    settings.agent.setdefault("intake", {})["mode"] = intake
    settings.agent.setdefault("handoff", {})["dir"] = str(tmp_path / "inbox-handoff")
    for key, value in (agent_patch or {}).items():
        settings.agent[key] = value
    ho.configure(settings)
    return settings


def make_ctx(settings, provider="mock"):
    policy = pe.load_policy(settings.root, "knowledge/change-policy.yaml")
    return Context(settings, get_pms(settings), policy, provider=provider)


def make_store(settings, tmp_path, name="t.db"):
    return open_store(settings, path=tmp_path / name)


def stage_handoff(tmp_path, names=None):
    """Copy fixtures/handoff into tmp_path/inbox-handoff with a fresh router heartbeat."""
    dest = tmp_path / "inbox-handoff"
    shutil.copytree(repo_root() / "fixtures" / "handoff", dest)
    beat = {"at": ho.now_iso(), "pass_id": "test", "mailboxes": ["reservations"]}
    (dest / "router.heartbeat.json").write_text(json.dumps(beat), encoding="utf-8")
    return dest


# ---- pure-engine builders -------------------------------------------------
def res(plan="flexible", ci="2026-06-22", co="2026-06-25", source="Direct", rt="std",
        total=567.0, rid="RES-1", ref="MH-1", email="a.guest@example.com", last="Guest",
        status="confirmed") -> Reservation:
    return Reservation(
        id=rid, external_ref=ref, status=status, check_in=ci, check_out=co, room_type_id=rt,
        room_type_name={"std": "Standard Queen", "dlx": "Deluxe King"}.get(rt, rt),
        source=source, total=total, currency="USD",
        guest=Guest(id="G", first_name="A", last_name=last, email=email), extra={"rate_plan": plan})


TYPES = [RoomType(id="std", name="Standard Queen", rank=1), RoomType(id="dlx", name="Deluxe King", rank=2),
         RoomType(id="ste", name="Junior Suite", rank=3)]


def rates(start="2026-06-01", days=60, price=None, sold_out=(), closed=()):
    out = []
    d0 = date.fromisoformat(start)
    for i in range(days):
        iso = (d0 + timedelta(days=i)).isoformat()
        for t in TYPES:
            base = {"std": 200.0, "dlx": 250.0, "ste": 350.0}[t.id]
            out.append(RateRow(date=iso, room_type_id=t.id, price=(price or {}).get(t.id, base),
                               available=0 if (t.id, iso) in sold_out else 3,
                               closed=(t.id, iso) in closed))
    return out


POLICY = pe.load_policy(REPO_ROOT, "knowledge/change-policy.example.yaml")


def decide(req, reservations, *, received="2026-06-02T10:00:00-04:00", policy=None, rows=None,
           email_text="", router=False, languages=("en", "es")):
    full = {"request_type": "date_change", "language": "en", "confidence": 0.95, **req}
    rows = rows if rows is not None else rates()
    return pe.decide(policy or POLICY, full, reservations=reservations,
                     from_email=req.get("_from", "a.guest@example.com"), received_at=received,
                     tz_name=TZ, room_types=TYPES, rates_for=lambda a, b: rows,
                     alt_cfg={"shifts": [-1, 1, -2, 2], "max": 2}, router_needs_person=router,
                     email_text=email_text, hotel_languages=list(languages))
