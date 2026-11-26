#!/usr/bin/env python3
"""tools/doctor.py - is Inbox Changes AI configured and reachable right now?

    make doctor
    python3 tools/doctor.py

Runs the generic core checks, then the ones this agent adds: the change policy
file (the same loader the run loop uses), the prompt files, the locked-to-draft
config rule, the mailboxes, and the handoff folder. Exits 0 when nothing FAILs.
A config problem is a FAIL row, never a traceback.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import handoff as ho  # noqa: E402
import intake  # noqa: E402
import policy_engine as pe  # noqa: E402
from core.config import ConfigError, Settings, load_settings  # noqa: E402
from core.doctor import FAIL, PASS, WARN, Check, print_table, run_checks  # noqa: E402
from engine import check_config  # noqa: E402

PROMPTS = ["prompts/gate.md", "prompts/extract.md", "prompts/reply.md",
           "prompts/schemas/gate.json", "prompts/schemas/extract.json", "prompts/schemas/reply.json"]


def check_policy(settings: Settings) -> Check:
    rel = str(settings.agent_get("policy_file", "knowledge/change-policy.yaml"))
    try:
        policy = pe.load_policy(settings.root, rel)
    except pe.PolicyError as exc:
        return Check("change policy", FAIL, str(exc),
                     "cp knowledge/change-policy.example.yaml knowledge/change-policy.yaml, then edit it.")
    plans = ", ".join(policy["rate_plans"])
    return Check("change policy", PASS, f"{rel}: rate plans {plans}")


def check_prompts(settings: Settings) -> Check:
    missing = [p for p in PROMPTS if not (settings.root / p).is_file()]
    if missing:
        return Check("prompts", FAIL, f"missing {', '.join(missing)}",
                     "These ship with the repo - restore them from git.")
    return Check("prompts", PASS, "gate, extract and reply prompts + schemas present")


def check_locked_draft(settings: Settings) -> Check:
    try:
        check_config(settings)
    except ConfigError as exc:
        return Check("guest sends locked to draft", FAIL, str(exc))
    return Check("guest sends locked to draft", PASS, "autonomy: draft (the pack never sends on its own)")


def check_mailboxes(settings: Settings) -> list[Check]:
    out = []
    boxes = intake.configured_mailboxes(settings)
    for box in boxes:
        prefix = box["env_prefix"]
        if settings.systems.email.adapter != "imap":
            out.append(Check(f"mailbox {box['name']}", PASS,
                             f"{box['address']} (email adapter is {settings.systems.email.adapter})"))
            continue
        needed = [f"{prefix}EMAIL_PASSWORD", f"{prefix}IMAP_HOST"]
        missing = [v for v in needed if not os.environ.get(v)]
        if missing:
            out.append(Check(f"mailbox {box['name']}", FAIL, f"{box['address']}: missing {', '.join(missing)}",
                             "Add them to .env (see .env.example)."))
        else:
            out.append(Check(f"mailbox {box['name']}", PASS, f"{box['address']}: credentials present"))
    return out


def check_intake(settings: Settings) -> Check:
    ho.configure(settings)
    try:
        mode, why = ho.intake_choice(settings)
    except (ho.HandoffError, ConfigError) as exc:
        return Check("intake", FAIL, str(exc))
    return Check("intake", PASS, why)


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        checks = run_checks(None) + [Check("config", FAIL, str(exc),
                                           "Fix config/hotel.yaml or config/agent.yaml.")]
        return print_table(checks, title="Inbox Changes AI - doctor")
    checks = run_checks(settings, extra=[check_policy, check_prompts, check_locked_draft,
                                         check_mailboxes, check_intake])
    return print_table(checks, title="Inbox Changes AI - doctor")


if __name__ == "__main__":
    raise SystemExit(main())
