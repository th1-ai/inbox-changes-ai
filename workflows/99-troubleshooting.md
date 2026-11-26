# Workflow: when something breaks

Read the whole error first. The tools print one line and a fix.

| What you see | Cause | Fix |
|---|---|---|
| `policy file knowledge/change-policy.yaml not found` | the policy is required | `cp knowledge/change-policy.example.yaml knowledge/change-policy.yaml`, then edit it |
| `... needs a rate_plans: mapping` | the policy file lost its `rate_plans` block | compare with `knowledge/change-policy.example.yaml` |
| `autonomy: send is not allowed.` | a guest-facing send was switched on | set `autonomy: draft` (and `actions.*: draft`) in `config/agent.yaml` |
| `handoff folder ../inbox-handoff not found: run inbox-router-ai setup or set intake.mode: imap` | `intake.mode: handoff` with no shared folder | create it with the router, fix `handoff.dir`, or set `intake.mode: imap` |
| `intake: imap (router last seen 40 min ago)` | the router stopped | start it, or leave it: the agent reads its own mailbox meanwhile |
| exit code 3, `waiting for an answer to prompt gate-...` | `llm.provider: interactive` | answer the prompt (`CLAUDE.md`), run again |
| `skipped (gate: not a change request ...)` | the gate was not sure the email is ours | lower `intake.gate_confidence`, or read the email by hand |
| `needs_human`, reason `could not match the booking: 0 candidates` | the PMS export has no matching booking | check `data/imports/reservations.csv` is fresh and has `external_ref` and `guest_email` |
| `needs_human`, reason `no rule for the rate plan` | the booking's `rate_plan` is not in the policy | add the plan to `rate_plans:` or fix the export column |
| every change says `no_availability` | `rates.csv` has no rows for the new dates | export rates for the next 12 months |
| `blocked: send_email - mode is shadow` | working as designed | see `workflows/90-go-live.md` |
| `mailbox reservations FAIL missing EMAIL_PASSWORD` | `.env` is incomplete | fill `.env`; a prefixed mailbox needs its own `<PREFIX>EMAIL_PASSWORD` and `<PREFIX>IMAP_HOST` |

If a draft names a wrong amount, the amount check holds it as `needs_human`. Do not edit the check. Tell the hotel which
amount was wrong and look at `draft.reasons`.

If you fix something that is not in this table, add a row.
