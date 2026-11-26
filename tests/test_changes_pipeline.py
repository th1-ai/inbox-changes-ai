"""The full loop on the fixtures with provider=mock: both intake modes, shadow, idempotency."""

from __future__ import annotations

import json
import shutil

import pytest

from changes_helpers import make_ctx, make_settings, make_store, stage_handoff
import engine
import handoff as ho
import intake
import policy_engine as pe
import run as run_tool
from core.config import ConfigError, repo_root, sub_data_dir
from core.review import WriteBlocked, approve


def _pass(settings, store, ctx, limit=50):
    return run_tool.one_pass(settings, store, ctx, limit=limit)


def test_imap_mode_outcomes_on_the_fixtures(tmp_path):
    settings = make_settings(tmp_path)
    store, ctx = make_store(settings, tmp_path), None
    ctx = make_ctx(settings)
    code, stats = _pass(settings, store, ctx)
    assert code == 0 and stats["processed"] == 7 and stats["drafted"] == 7
    assert stats["skipped"] == 2 and stats["sent"] == 0
    by = {}
    for item in store.list_items(kind="email", limit=50):
        by[(item.payload or {}).get("subject")] = item
    cancel = by["Cancel my stay"]
    assert cancel.review_status == "needs_human" and cancel.draft["outcome"] == "not_allowed"
    assert by["Add a night to my stay"].review_status == "needs_human"
    assert by["Late check-out on 8 June?"].draft["outcome"] == "fee"
    assert "$30.00" in by["Late check-out on 8 June?"].draft["body"]
    assert by["Change of dates, booking MH-48101"].review_status == "pending_review"
    assert by["Move my reservation by one day"].draft["outcome"] == "redirect"
    assert by["Rooms for mid August?"].review_status == "skipped"
    assert by["Out of office: Re: your reservation"].review_status == "skipped"
    assert by["Entrada temprana el 20 de agosto"].draft["language"] == "es"
    assert store.counts().get("sent", 0) == 0


def test_a_second_pass_does_nothing_new(tmp_path):
    settings = make_settings(tmp_path)
    store, ctx = make_store(settings, tmp_path), make_ctx(settings)
    _pass(settings, store, ctx)
    before = store.counts()
    code, stats = _pass(settings, store, ctx)
    assert code == 0 and stats["processed"] == 0 and store.counts() == before
    n = store.db.execute("SELECT COUNT(*) n FROM change_requests").fetchone()["n"]
    assert n == 7


def test_dry_run_writes_no_rows_and_no_handoff_files_twice(tmp_path):
    live = make_settings(tmp_path)
    live_store = make_store(live, tmp_path)
    live_store.close()
    settings = make_settings(tmp_path, dry_run=True)
    ctx = make_ctx(settings)
    for _ in range(2):
        store = engine.open_store(settings)
        code, stats = _pass(settings, store, ctx)
        assert code == 0 and stats["processed"] == 7
        store.close()
    assert not (tmp_path / "inbox-handoff").exists()
    real = engine.open_store(make_settings(tmp_path))
    n_items = real.db.execute("SELECT COUNT(*) n FROM items").fetchone()["n"]
    real.close()
    assert n_items == 0


def test_imap_and_handoff_make_the_same_item_for_the_same_email(tmp_path):
    s1 = make_settings(tmp_path, intake="imap")
    st1 = make_store(s1, tmp_path, "a.db")
    _pass(s1, st1, make_ctx(s1))
    imap_items = {i.external_id: i for i in st1.list_items(kind="email", limit=50)}

    s2 = make_settings(tmp_path / "second", intake="handoff")
    (tmp_path / "second").mkdir()
    stage_handoff(tmp_path / "second")
    st2 = make_store(s2, tmp_path, "b.db")
    code, stats = _pass(s2, st2, make_ctx(s2))
    assert code == 0 and stats["processed"] == 2
    ho_items = {i.external_id: i for i in st2.list_items(kind="email", limit=50)}
    assert set(ho_items) <= set(imap_items) and len(ho_items) == 2
    for key, item in ho_items.items():
        other = imap_items[key]
        assert (item.source, item.intent, item.review_status) == (other.source, other.intent,
                                                                  other.review_status)
        assert item.draft["outcome"] == other.draft["outcome"]
        assert item.payload["subject"] == other.payload["subject"]
    done = list((tmp_path / "second" / "inbox-handoff" / "done" / "changes").glob("*/*.json"))
    assert len(done) == 2 and json.loads(done[0].read_text())["result"]["outcome"] == "drafted"


def test_the_done_file_follows_the_review_decision(tmp_path):
    settings = make_settings(tmp_path, intake="handoff")
    stage_handoff(tmp_path)
    store = make_store(settings, tmp_path)
    _pass(settings, store, make_ctx(settings))
    item = store.list_items(status="pending_review", limit=5)[0]
    approve(store, item.id)
    engine.sync_handoff(store, store.get_item(item.id))
    f = next((tmp_path / "inbox-handoff" / "done" / "changes").glob(f"*/*{item.external_id}*.json"))
    assert json.loads(f.read_text())["result"]["review_status"] == "approved"


def test_shadow_mode_blocks_the_send_and_keeps_the_approval(tmp_path):
    settings = make_settings(tmp_path)
    store, ctx = make_store(settings, tmp_path), make_ctx(settings)
    _pass(settings, store, ctx)
    item = store.list_items(status="pending_review", limit=1)[0]
    approve(store, item.id)
    claimed = store.claim_for_send()[0]
    with pytest.raises(WriteBlocked):
        intake.mailbox_adapter(settings, claimed.payload["mailbox"]).send(
            claimed.payload["from_email"], "s", "b", item=claimed)
    with pytest.raises(WriteBlocked):
        engine.apply_pms_change(settings, store, claimed, ctx.pms)
    assert not (sub_data_dir("exports") / "sent_email.jsonl").exists()


def test_a_config_that_allows_send_is_refused_with_one_line(tmp_path):
    settings = make_settings(tmp_path, agent_patch={"autonomy": "send"})
    with pytest.raises(ConfigError) as exc:
        engine.check_config(settings)
    assert str(exc.value).startswith("autonomy: send is not allowed.") and "\n" not in str(exc.value)
    settings = make_settings(tmp_path)
    settings.agent["actions"]["pms_change"] = "send"
    with pytest.raises(ConfigError):
        engine.check_config(settings)


def test_missing_policy_file_is_one_readable_line(tmp_path):
    settings = make_settings(tmp_path)
    (settings.root / "knowledge" / "change-policy.yaml").unlink()
    with pytest.raises(pe.PolicyError) as exc:
        pe.load_policy(settings.root, "knowledge/change-policy.yaml")
    assert "knowledge/change-policy.yaml not found" in str(exc.value)
    assert run_tool.main(["--once", "--provider", "mock"]) == 1


def test_a_stray_amount_in_the_draft_sends_it_to_a_person(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    store, ctx = make_store(settings, tmp_path), make_ctx(settings)
    real = engine._ask

    def fake(task, *a, **k):
        data = real(task, *a, **k)
        if task == "reply":
            data = {**data, "body": data["body"] + " We can also give you $500.00 off."}
        return data
    monkeypatch.setattr(engine, "_ask", fake)
    _pass(settings, store, ctx)
    item = next(i for i in store.list_items(kind="email", limit=50)
                if (i.payload or {}).get("subject", "").startswith("Late check-out"))
    assert item.review_status == "needs_human"
    assert "$500.00" in " ".join(item.draft["reasons"])


def test_interactive_pause_resumes_at_the_missing_stage(tmp_path, capsys):
    settings = make_settings(tmp_path, provider="interactive", agent_patch={})
    only = tmp_path / "only-one"
    only.mkdir()
    # one email only, so the answers are easy to supply
    src = repo_root() / "fixtures" / "inbound"
    for f in src.glob("*.json"):
        if f.name != "chg-03.json":
            (repo_root() / "fixtures" / "inbound" / f.name).rename(only / f.name)
    store, ctx = make_store(settings, tmp_path), make_ctx(settings, provider="interactive")
    pending = sub_data_dir("pending")
    expected = repo_root() / "fixtures" / "expected"
    seen = []
    for _ in range(6):
        code, stats = run_tool.one_pass(settings, store, ctx, limit=5)
        if code == 0:
            break
        assert code == 3
        prompt = next(pending.glob("*.prompt.md"))
        task = prompt.name.split("-")[0]
        seen.append(task)
        answer = prompt.with_name(prompt.name.replace(".prompt.md", ".answer.json"))
        answer.write_text((expected / task / "chg-03.json").read_text())
        if len(seen) == 1:      # a pending gate must leave no claim behind
            assert not list((tmp_path / "inbox-handoff" / "claims").glob("*"))
    assert seen == ["gate", "extract", "reply"]
    item = store.list_items(kind="email", limit=5)[0]
    assert item.draft["outcome"] == "fee" and item.review_status == "pending_review"
    assert len(list((tmp_path / "inbox-handoff" / "claims").glob("*.json"))) == 1


def test_csv_pms_gives_the_same_decision_as_the_mock_pms(tmp_path):
    settings = make_settings(tmp_path)
    csv_dir = settings.root / "data" / "imports"
    for f in (repo_root() / "fixtures" / "hotel" / "csv").glob("*.csv"):
        shutil.copy(f, csv_dir / f.name)
    settings.systems.pms.adapter = "csv"
    store, ctx = make_store(settings, tmp_path), make_ctx(settings)
    code, stats = _pass(settings, store, ctx)
    assert code == 0 and stats["processed"] == 7
    d = next(i for i in store.list_items(kind="email", limit=50)
             if i.payload["subject"].startswith("Change of dates")).payload["_decision"]
    assert d["outcome"] == "free" and d["new_total"] == 607.0 and d["difference"] == 40.0


def test_pms_change_applies_only_after_approval_in_live_mode(tmp_path):
    settings = make_settings(tmp_path, mode="live")
    store, ctx = make_store(settings, tmp_path), make_ctx(settings)
    _pass(settings, store, ctx)
    exports = sub_data_dir("exports") / "pms_writes.csv"
    items = {i.payload["subject"]: i for i in store.list_items(kind="email", limit=50)}
    date_item = items["Change of dates, booking MH-48101"]
    with pytest.raises(WriteBlocked):                       # not approved yet
        engine.apply_pms_change(settings, store, date_item, ctx.pms)
    assert not exports.exists()
    approve(store, date_item.id)
    store.set_fields(date_item.id, payload={**store.get_item(date_item.id).payload,
                                            "_approved_by": "Dana"})
    sending = store.claim_for_send()[0]
    assert engine.apply_pms_change(settings, store, sending, ctx.pms) == "applied"
    assert "check_in" in exports.read_text() and "2026-06-24" in exports.read_text()
    assert engine.apply_pms_change(settings, store, sending, ctx.pms) == "none"   # once only
    # a note carries the reviewer's name
    late = items["Late check-out on 8 June?"]
    approve(store, late.id)
    store.set_fields(late.id, payload={**store.get_item(late.id).payload, "_approved_by": "Dana"})
    assert engine.apply_pms_change(settings, store, store.claim_for_send()[0], ctx.pms) == "applied"
    assert "approved by Dana" in exports.read_text()


def test_a_cancellation_is_never_applied_by_the_agent(tmp_path):
    settings = make_settings(tmp_path, mode="live")
    store, ctx = make_store(settings, tmp_path), make_ctx(settings)
    from changes_helpers import res
    item = store.upsert_item("email", "k-cancel", kind="email", payload={"subject": "x"})
    d = pe.Decision(request_type="cancellation", outcome="free",
                    reservation={"id": "RES-1"}, pms_patch={
                        "action": "cancel_reservation", "manual": True, "reservation_id": "RES-1",
                        "text": "Cancel"})
    engine._upsert_change_row(store, item, d)
    store.transition(item.id, "pending_review")
    approve(store, item.id)
    sending = store.claim_for_send()[0]
    assert engine.apply_pms_change(settings, store, sending, ctx.pms) == "manual"
    assert not (sub_data_dir("exports") / "pms_writes.csv").exists()
