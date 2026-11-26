# Workflow: handle change requests

Objective: run one pass over new change requests and see what the agent decided.

## Inputs

- A working `knowledge/change-policy.yaml` (`make doctor` shows it).
- PMS data: `systems.pms.adapter` is `mock` (sample), `csv` (your exports) or `cloudbeds`.
- Intake: the router's handoff folder, or the agent's own mailboxes (`intake.mode`).

## Steps

1. **Run one pass.**
   ```bash
   make run
   make run ARGS="--limit 5"       # at most 5 emails per mailbox
   make run ARGS="--dry-run"       # compute everything, write nothing
   ```
   The first line says how work arrived, for example
   `intake: handoff (router seen 3 min ago)` or `intake: imap (no router folder at ../inbox-handoff)`.

2. **Per email, in this order** (`docs/how-it-works.md` has the diagram):
   1. Prefilter (imap only): auto mail, our own mail and newsletters are skipped.
   2. Gate (imap only): the model says whether this is a change request. Not ours: skipped.
   3. Extract: the model reads the request type, booking number, dates, time and language.
   4. Find the booking: booking number, then the sender email, then last name + arrival date.
      Zero or several matches: the item is `needs_human` and the draft asks for the booking number.
   5. Policy first: free, fee, not allowed or redirect (OTA booking).
   6. Availability of the new nights and the price difference at today's rates.
   7. Reply: the model writes it from the facts. The amount check refuses any amount the engine did not compute.
   8. Queue: `pending_review` or `needs_human`.

3. **If `llm.provider` is `interactive`,** the pass stops with exit code 3 and parks a prompt in
   `data/pending/`. Answer it (the schema is next to it), then run the same command again.
   Each stage is cached, so the retry resumes where it stopped.

4. **See what happened.**
   ```bash
   make review
   python3 tools/review.py show <id>
   ```
   `show` prints the draft, the policy line, the stored PMS change and the audit trail.

5. **Work the queue** with `workflows/80-review.md`.

6. **Keep it running.** The schedule is in `config/agent.yaml` under `schedule:` (one job, every 2 minutes):
   ```bash
   make schedule ARGS="--all"
   ```

## Which items need a person (`needs_human`)

Outside policy, a non-refundable rate, a booking that could not be matched, an unknown rate plan, a lower new total
(any credit is a money decision), a refund or compensation word in the email, a router flag, an extract confidence under
`confidence_threshold`, a guest language the hotel does not serve, a late check-out or early check-in outside the paid
window, and any draft that names an amount the engine did not compute.

## Edge cases

- **The same email arrives twice** (router and own mailbox): one item. The key is `source=email`, `external_id=dedup_key`.
- **Another agent already claimed the email** (`claims/<dedup_key>.json`): skipped with `claimed by <owner>`.
- **A change that is not for us** (handoff mode): the file goes to `returned/` and the router tries the next agent.
- **A reply in a thread this agent wrote** (`thread_reply`): `needs_human`, with the earlier item linked.
- **`--dry-run`** uses a copy of the database in memory. It writes no claim, no heartbeat and no file in the handoff folder.
