"""The handoff contract inbox-handoff/1: keys, claims, queue -> claimed -> done, quotes."""

from __future__ import annotations

import json
import os

import pytest

from changes_helpers import BOX, make_settings, stage_handoff
import handoff as ho
from core.adapters.base import EmailMessage


def test_dedup_key_is_the_contract_hash():
    import hashlib
    msg = EmailMessage(message_id_header="<A1B2@Mail.Example.com>")
    want = hashlib.sha256(b"reservations@example.com\na1b2@mail.example.com").hexdigest()[:16]
    assert ho.dedup_key(msg, "Reservations@Example.com") == want
    # no Message-ID: from + subject + received_at + body[:500]
    bare = EmailMessage(from_email="X@Example.com", subject="Hi", received_at="2026-06-02T08:00:00Z",
                        body_text="b" * 900)
    raw = "x@example.com\nHi\n2026-06-02T08:00:00Z\n" + "b" * 500
    assert ho.dedup_key(bare, BOX) == hashlib.sha256(raw.encode()).hexdigest()[:16]
    assert ho.handoff_id_for("abc", 2) == "ho_abc_2"


def test_auto_picks_handoff_only_when_the_router_is_fresh(tmp_path):
    settings = make_settings(tmp_path, intake="auto")
    assert ho.resolve_intake(settings) == "imap"            # no folder at all
    stage_handoff(tmp_path)
    assert ho.resolve_intake(settings) == "handoff"
    beat = tmp_path / "inbox-handoff" / "router.heartbeat.json"
    beat.write_text(json.dumps({"at": "2026-01-01T00:00:00Z"}))
    mode, why = ho.intake_choice(settings)
    assert mode == "imap" and "last seen" in why


def test_handoff_mode_without_a_folder_is_one_readable_line(tmp_path):
    settings = make_settings(tmp_path, intake="handoff")
    with pytest.raises(ho.HandoffError) as exc:
        ho.resolve_intake(settings)
    assert str(exc.value) == ("handoff folder " + str(settings.agent["handoff"]["dir"])
                              + " not found: run inbox-router-ai setup or set intake.mode: imap")


def test_claim_next_renames_and_a_second_claim_finds_nothing(tmp_path):
    make_settings(tmp_path, intake="handoff")
    folder = stage_handoff(tmp_path)
    first = ho.claim_next("changes")
    assert len(first) == 2 and all(h.status == "claimed" for h in first)
    assert not list((folder / "queue" / "changes").glob("*.json"))
    assert len(list((folder / "claimed" / "changes").glob("*.json"))) == 2
    assert ho.claim_next("changes") == []


def test_finish_moves_to_done_and_rewrites_in_place(tmp_path):
    make_settings(tmp_path, intake="handoff")
    folder = stage_handoff(tmp_path)
    h = ho.claim_next("changes")[0]
    path = ho.finish(h, {"outcome": "drafted", "item_id": "i1", "summary": "ok"})
    assert path.parent.parent == folder / "done" / "changes"
    assert not (folder / "claimed" / "changes" / path.name).exists()
    ho.finish(ho.load_handoff(h.handoff_id), {"outcome": "sent", "item_id": "i1", "summary": "sent"})
    data = json.loads(path.read_text())
    assert data["status"] == "done" and data["result"]["outcome"] == "sent"
    assert len(data["history"]) >= 3
    assert not list((folder / "tmp").glob("*"))              # atomic: nothing left staged


def test_return_to_router_and_foreign_contract_left_alone(tmp_path):
    make_settings(tmp_path, intake="handoff")
    folder = stage_handoff(tmp_path)
    odd = folder / "queue" / "changes" / "ho_zzzz_1.json"
    odd.write_text(json.dumps({"contract": "inbox-handoff/9", "handoff_id": "ho_zzzz_1"}))
    got = ho.claim_next("changes")
    assert len(got) == 2 and odd.exists()                    # untouched
    out = ho.return_to_router(got[0], "not a change request")
    data = json.loads(out.read_text())
    assert out.parent == folder / "returned" and data["status"] == "returned"
    assert data["result"]["outcome"] == "skipped"


def test_claims_are_exclusive(tmp_path):
    make_settings(tmp_path)
    assert ho.claim_email("abc123", "inbox-changes-ai", "ho_abc123_1") is True
    assert ho.claim_email("abc123", "inbox-changes-ai", "ho_abc123_1") is True     # same owner
    assert ho.claim_email("abc123", "inbox-enquiry-ai", "ho_abc123_1") is False
    assert ho.claim_owner("abc123") == "inbox-changes-ai"
    claim = tmp_path / "inbox-handoff" / "claims" / "abc123.json"
    assert json.loads(claim.read_text())["owner"] == "inbox-changes-ai"
    # the file is created with O_EXCL: a raw second create must fail
    with pytest.raises(FileExistsError):
        os.close(os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY))


def test_dry_run_writes_nothing_to_the_folder(tmp_path):
    settings = make_settings(tmp_path, intake="handoff", dry_run=True)
    folder = stage_handoff(tmp_path)
    before = sorted(str(p) for p in folder.rglob("*"))
    peek = ho.claim_next("changes")
    assert len(peek) == 2 and all(h.peeked for h in peek)
    assert ho.claim_email("k1", "inbox-changes-ai") is True
    assert ho.write_heartbeat() is None
    assert ho.finish(peek[0], {"outcome": "drafted"}) is None
    assert ho.register_thread("<m@example.com>", "changes", "i1") is None
    assert sorted(str(p) for p in folder.rglob("*")) == before and settings.dry_run


def test_heartbeat_and_thread_registry(tmp_path):
    make_settings(tmp_path)
    stage_handoff(tmp_path)
    path = ho.write_heartbeat("changes")
    beat = json.loads(path.read_text())
    assert beat["slug"] == "inbox-changes-ai" and beat["mode"] == "shadow" and beat["at"]
    ho.register_thread("<sent-1@mail.example.com>", "changes", "item-9")
    found = ho.thread_lookup("<other@x>", "<sent-1@mail.example.com>")
    assert found["agent"] == "changes" and found["item_id"] == "item-9"


def test_quote_functions_follow_the_contract(tmp_path):
    make_settings(tmp_path)
    stage_handoff(tmp_path)
    ho.write_quote({"quote_id": "Q-ENQ-20260602-0007", "agent": "enquiry", "guest_email": "g@example.com"})
    ho.write_quote({"quote_id": "Q-GRP-20260602-0008", "agent": "groups", "status": "booked"})
    assert [q["quote_id"] for q in ho.read_quotes()] == ["Q-ENQ-20260602-0007"]
    assert len(ho.read_quotes(None)) == 2
    new = ho.update_quote("Q-ENQ-20260602-0007", status="replied")
    assert new["status"] == "replied" and ho.read_quotes() == []
    with pytest.raises(ho.HandoffError):
        ho.write_quote({"quote_id": "bad"})
