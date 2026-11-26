# Workflow: working the review queue

Objective: turn each queued draft into a decision (approve, edit or reject) and, in live mode,
send it with the exact PMS change.

Nothing reaches a guest without a person. In `mode: shadow` approve, edit and reject are
recorded only: nothing is sent and no PMS change is made.

## Steps

1. **See what is waiting.**
   ```bash
   make review
   ```
   Each line has the short id, the status (`needs_human` first), the request type and the subject.

2. **Read one in full.**
   ```bash
   python3 tools/review.py show <id>
   ```
   You get the guest email, the draft, `draft.reasons` (why it needs a person), `draft.policy_line`
   (the rule that decided), and `change_request` with the old and new values, the totals, the fee and the
   exact PMS change (`pms_patch_json`). Tell the hotel in plain words: who wrote, what they ask, which rule
   applied, what the draft says. Do not paste the raw JSON.

3. **Decide.**
   ```bash
   python3 tools/review.py approve <id> --by "Dana"
   python3 tools/review.py edit <id> --body-file my-version.txt --by "Dana"
   python3 tools/review.py reject <id> --reason "guest rang instead"
   ```
   `--by` is written into the PMS note ("Late check-out 13:00 approved by Dana"). An edit is recorded
   as a before and after pair.

4. **Send what was approved** (live mode only).
   ```bash
   python3 tools/review.py send
   ```
   For each approved item `send` does two things in this order: it applies the stored PMS change
   (a date or room change through `update_reservation`, a note through `add_note`; with the CSV adapter the row
   lands in `data/exports/pms_writes.csv` for a person to key in), then it sends the reply from the mailbox the
   email arrived on, threaded to the guest's message, with `knowledge/signature.md`.
   In `mode: shadow` the guard blocks both. The item returns to `approved` ("approval kept").
   Example of what a live send prints: `sent 3fa1c2d0`.

5. **A cancellation is yours to do.** The agent never cancels a booking. `show` has the line to apply in
   the PMS. The reply to the guest still goes out through `send`.

6. **A failed send.** `send` marks the item `failed` with the error. Fix the cause, then
   `python3 tools/review.py retry <id>`. A PMS change that already succeeded is not applied twice.

## Rules

- Only `tools/review.py` writes `approved`, `edited` and `rejected`.
- Read every `needs_human` draft before you approve it. It is a suggested reply, not a decision.
- A draft never promises a refund, a credit or a waived fee. If you decide to give one, edit the draft first.
