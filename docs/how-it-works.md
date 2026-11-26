# How Inbox Changes AI works

Inbox Changes AI ("The Rebooker") reads change requests that arrive by email and
prepares the answer for your team. A change request is a date change, a
cancellation, a late check-out, an early check-in, a room change or a name change.

The rule behind every decision: **rules decide, the model writes.** The policy
check, the booking match, the availability check and the price are plain code.
The model does three jobs only: decide if an email is a change request (gate),
read the facts out of the email (extract), and write the reply (reply).
Every decision prints a log line a person can check.

## The loop

```mermaid
flowchart TD
    A[Intake: router handoff files or own IMAP mailboxes] --> B{Prefilter and gate}
    B -- auto mail, our own mail, newsletter, not a change --> X[skipped or returned to the router]
    B -- a change request --> C[Extract: model reads the facts]
    C --> D[Find the booking: ref, then email, then last name + date]
    D -- none or several --> N[needs_human: ask for the booking number]
    D -- one --> E[Policy first: change-policy.yaml]
    E -- OTA booking --> R[redirect]
    E -- outside policy --> NA[not_allowed: kind no, needs_human]
    E -- free or fee --> F[Availability for the new nights]
    F -- not free --> NV[no_availability: up to 2 shifted stays]
    F -- free --> G[Price difference at today's rates]
    G --> H[Reply: model writes, amount check runs]
    R --> H
    NA --> H
    NV --> H
    N --> H
    H --> Q[Queue: pending_review or needs_human]
    Q --> V[Your team: approve, edit, reject]
    V --> S[review.py send: PMS change, then the email]
```

Nothing leaves in `mode: shadow`. Approving an item in shadow records the decision
only. Nothing is sent and no PMS change is made.

## What runs when

| Workflow | Cadence (from `schedule:` in `config/agent.yaml`) | Provider |
|---|---|---|
| `workflows/10-change.md` (`tools/run.py --once`) | every 2 minutes | `llm.provider` |
| `workflows/80-review.md` (`tools/review.py`) | when your team looks at the queue | none |

## The two ways to get work (handoff contract `inbox-handoff/1`)

The agent works alone or fed by `inbox-router-ai`. `intake.mode` in
`config/agent.yaml` picks the way.

- `imap`: the agent reads its own mailboxes (read-only), applies the shared prefilter,
  then asks its own `gate` task if the email is a change request.
- `handoff`: the agent claims files from `<handoff dir>/queue/changes/`. The router already
  did the prefilter and the routing. The agent never opens a mailbox.
- `auto` (default): `handoff` when the router wrote its heartbeat in the last
  `router_stale_minutes`, else `imap`. The choice is printed on every pass.

Both ways make the same item: `source = email`, `external_id = dedup_key`. The same
email can never become two items. `tools/handoff.py` is the only code that touches the
shared folder. All writes there are atomic (`tmp/` then `os.replace`). Claims use
`O_EXCL`. A `--dry-run` pass writes nothing there.

## Decisions in order

1. **Prefilter** (imap only): auto mail, our own mail and newsletters are skipped.
2. **Gate** (imap only): `is_mine` and `confidence >= intake.gate_confidence`, else skipped.
3. **Extract** (model): request type, booking reference, name, new dates, new room type, time wanted, language.
4. **Find the booking**: reference equals `id` or `external_ref`; else the sender email with exactly one
   confirmed stay that has not ended; else last name + current check-in date. Zero or several: ask for the number.
5. **Policy first** (`knowledge/change-policy.yaml`): `days_before` = check-in date minus the date the email
   arrived, both in the hotel time zone. Outcome: `free`, `fee`, `not_allowed`, `redirect`.
6. **Availability** of the new nights, same room type, only the nights the booking does not already hold.
7. **Price difference** at today's rates in `hotel.currency`.
8. **Reply** (model), then the **amount check**: the draft may only name amounts the engine computed.
9. **PMS change proposal**: the exact change is stored on the item for one click.
10. **Gate and queue**: `pending_review` or `needs_human`.

## Design decisions (where the spec was silent)

- **Fixtures live in `fixtures/inbound/`**, the folder the shared mock mailbox reads. The handoff sample folder is `fixtures/handoff/`.
- **OTA redirect applies to date changes, cancellations, room changes and name changes.** A late check-out or an early check-in is a service of
  your own hotel, so a Booking.com guest gets the same answer as a direct guest.
- **A lower new total goes to your team** (`needs_human`). Any credit is a money decision. The draft says the team will confirm how the difference is handled.
- **A new room type is matched by id or by name** (`room_change`). No match: ask which room type.
- **Only a new check-in** keeps the number of nights. **Only a new check-out** keeps the check-in date.
- **`min_los`** on the arrival night is checked. A shorter stay counts as not free.
- **A different room type that is free** is offered as an option under `no_availability`. No PMS change is stored until the guest agrees.
- **A rate plan with no rule** in the policy file is `not_allowed` with `needs_human` ("no policy for rate plan").
- **`thread_reply`**: a reply to an email this agent sent. The item goes to `needs_human` with the earlier item linked.
- **`name_change`** stores an `add_note` proposal, not a field edit.
- **PMS changes apply in `tools/review.py send`**, right before the email, because the write guard accepts an item only in
  `approved`, `edited` or `sending`. The spec says run.py; the effect is the same: only after approval, only in live mode.
- **A cancellation is never applied.** The stored proposal says `manual: true`.
- **A dry run** uses an in-memory copy of the database and writes nothing to the handoff folder.

## Idempotency

| What | How |
|---|---|
| Same email twice (imap or handoff) | `(source, external_id)` unique key in `core.store`, `external_id = dedup_key` |
| Two agents on one email | `claims/<dedup_key>.json`, created with `O_EXCL`, after the gate has resolved |
| A stage that waits on the `interactive` provider | gate, extract and draft are cached on the item; a retry resumes at the missing stage |
| Two runners sending one item | `store.claim_for_send()` is one atomic UPDATE |
| One change request row per item | `change_requests.item_id` is unique |
