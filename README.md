# Inbox Changes AI — "The Rebooker"

Handles date changes, cancellations, late check-outs, early check-ins and room changes that arrive by email.

Part of the Inbox Engine pack: 1 router and 8 agents that share one handoff folder. This repo works on its own too.

## 2. What it does, what it won't do, why it matters, what to expect

**What it does.** Handles date changes, cancellations, late check-outs, early check-ins and room changes that arrive by email. It finds the reservation, checks your change and cancellation policy first, checks that the new dates are free and what they cost, and drafts the reply: yes and the new total, yes with the fee, or a kind no with the reason and an option.

**What it won't do.** Never changes or cancels a booking in your PMS by itself, never refunds and never waives a fee. Bookings made through an OTA, changes outside policy and anything about money go to your team with the policy check already done. Never sends without your team's OK.

**Why it matters.** Change requests need three lookups (booking, policy, availability) before anyone can answer, so they wait. The answer is usually simple once those are done.

**What to expect.** Every change request checked against policy and availability, with a ready reply and the exact PMS change written down for one click by your team.

How much time this saves is for you to measure, not for us to promise. Section 15 shows how.

## 3. Who it's for

- Hotels of any size that get change requests by email and answer them by hand: a guest wants to move two days,
  cancel, check out later or arrive earlier, and someone has to look the booking up first.
- A reservations or front office team that already has a written change and cancellation policy, even a short one.
- Properties whose PMS can export reservations, rates and room types as CSV. Any PMS can.
- It replaces the lookup work, not the person. Your team still reads each draft and clicks.

It is not for group quotes, event enquiries, new bookings or OTA payment notices. Other agents in the pack take those.

## 4. How it works

```mermaid
flowchart TD
    A[Email: router handoff or your own mailbox] --> B{Is it a change request?}
    B -- no --> X[skipped, or returned to the router]
    B -- yes --> C[Read the facts: type, booking number, dates, time]
    C --> D[Find the booking]
    D -- none or several --> N[Ask for the booking number: needs your team]
    D -- one --> E[Policy first]
    E -- OTA booking --> R[Redirect to the OTA]
    E -- outside policy --> NA[Kind no: needs your team]
    E -- free or fee --> F[Are the new nights free? What do they cost?]
    F --> G[Draft the reply + the exact PMS change]
    R --> G
    NA --> G
    N --> G
    G --> H[Your team approves, edits or rejects]
    H --> I[Live mode only: PMS change, then the email]
```

**Rules decide, the model writes.** The booking match, the policy check, the availability check and the price
are plain code (`tools/policy_engine.py`). The model reads the email and writes the reply. It does not decide a
price, a fee or an outcome. A draft that names an amount the code did not compute is held for a person.

**Modes.** The agent starts in `mode: shadow`. It reads, checks and drafts. It never sends and never changes the PMS.
Approving a draft in shadow records your decision only. `mode: live` (section 10) lets approved items go out.
Even then, the agent never sends on its own: guest-facing sends are locked to `draft` in the whole pack.

**Two ways to get work.** On its own, the agent reads its own mailboxes (read-only), drops auto mail, newsletters and
its own mail, and asks the model whether each email is a change request. Fed by `inbox-router-ai`, it claims
files the router already sorted. `intake.mode: auto` uses the router while the router is alive and the mailbox when it is not.
Both ways give the same item for the same email.

**What runs when**

| Workflow | Cadence (from `config/agent.yaml`, `schedule:`) | Model provider |
|---|---|---|
| `workflows/10-change.md` (`tools/run.py --once`, job `main`) | every 2 minutes | `llm.provider` |
| `workflows/80-review.md` (`tools/review.py`) | when your team opens the queue | none |

**What decides each outcome**

| Outcome | Meaning | Goes to |
|---|---|---|
| `free` | inside the free window of the rate, or a free late check-out or early check-in | `pending_review` |
| `fee` | outside it, with a fee rule (first night, flat fee, or the time band fee) | `pending_review` |
| `redirect` | the booking came through an OTA: the change goes through them | `pending_review` (or `needs_human` with `ota_bookings: human`) |
| `no_availability` | the new dates are not free: options offered (another room type, up to two shifted stays) | `pending_review` |
| `not_allowed` | non-refundable rate, no free window and no fee rule, or no rule for the rate plan | `needs_human` |
| `unmatched` | the booking could not be found, or a detail is missing | `needs_human` |

`needs_human` also covers a lower new total, a refund word in the email, a router flag, a low extract confidence,
and a language your hotel does not serve. `docs/how-it-works.md` has the full order and the design decisions.

## 5. What you need

- [ ] A computer that can run Python 3.11 or newer, and Claude Code opened in this folder.
- [ ] A Claude Code subscription, or your own `ANTHROPIC_API_KEY` (section 9 explains the difference).
- [ ] Your change and cancellation policy, written down. You turn it into `knowledge/change-policy.yaml` in about 10 minutes.
- [ ] A PMS export as three CSV files (reservations, rates and rooms). Any PMS can export them. Add a `rate_plan` column.
- [ ] A mailbox that speaks IMAP and SMTP (any provider) with an app password. Not needed for the demo.
- [ ] Optional: `inbox-router-ai` running next to this repo, if you use the whole pack.

Time: about 5 minutes for the demo, about an hour to connect your own policy, PMS export and mailbox.

## 6. Quick start (5 minutes, no credentials)

```bash
git clone <this repo> inbox-changes-ai
cd inbox-changes-ai
make setup
make demo
```

`make demo` forces the mock model, shadow mode and sample data. It reads nine invented emails for an invented
hotel ("The Marlow House", 120 rooms, USD), then runs the same two emails again the way the router would hand them over.
You should see this (the order of the nine lines can differ by a line):

```text
Inbox Changes AI demo - sample emails from fixtures/inbound/ (The Marlow House)

intake: imap (intake.mode is imap)

What the agent did with each email (mode: shadow, nothing sent):
  Change of dates, booking MH-48101            -> date_change: free [flexible: free change until 2 days] status=pending_review
  Cancel my stay                               -> cancellation: not_allowed [non_refundable: non-refundable] status=needs_human
  Late check-out on 8 June?                    -> late_checkout: fee [late_checkout: fee until 14:00] status=pending_review
  Move my reservation by one day               -> date_change: redirect [ota_booking] status=pending_review
  Add a night to my stay                       -> date_change: unmatched [no_booking_match] status=needs_human
  Entrada temprana el 20 de agosto             -> early_checkin: fee [early_checkin: fee from 10:00] status=pending_review
  Different dates for booking MH-48108         -> date_change: no_availability [no_availability] status=pending_review
  Out of office: Re: your reservation          -> skipped (prefilter: auto mail (auto-reply, bounce or bulk))
  Rooms for mid August?                        -> skipped (gate: not a change request (other, confidence 0.95))

2 of 7 need a person to decide first (outside policy, no booking match, a lower total, or a language the hotel does not serve).
Nothing was sent and no PMS change was made: mode is shadow, and the demo never calls send().
intake: handoff (intake.mode is handoff)

Handoff mode (files the router would have written to queue/changes/):
  Change of dates, booking MH-48101            -> date_change: free [flexible: free change until 2 days] status=pending_review
  Late check-out on 8 June?                    -> late_checkout: fee [late_checkout: fee until 14:00] status=pending_review
  2 claimed and drafted, 2 done file(s) in done/changes/
  dedup keys of the done files: b08a7f1339abd0ee, dd022a65f956dc0e (the same keys the imap stage used)

Next: `make review` to see the drafts, or read workflows/10-change.md.

DEMO OK — 7 items processed, 7 drafted, 0 sent (shadow)
```

Read it like this. Seven emails were change requests. Two were not (an out-of-office reply and a rate question) and
were skipped. Five drafts wait for your team, two need a person to decide first. The sample guest who booked through
Booking.com is told to change it there. The sample guest on a non-refundable rate gets a kind no, and your team
decides what to offer. Nothing was sent.

To look at the drafts, run `make run` once (it needs `knowledge/change-policy.yaml`, step 3 of section 7), then:

```bash
make review
python3 tools/review.py show <id>
```

## 7. Set up with Claude Code

Open `claude` in this folder. Claude reads `CLAUDE.md` and the workflow for each phase. Paste one prompt at a time.

**Phase 1: install and demo** (`workflows/00-setup.md`, steps 1 and 2)

> Read workflows/00-setup.md. Run make setup, make doctor and make demo. Tell me in plain words what the demo showed
> and which doctor lines are still red.

**Phase 2: your policy** (`workflows/00-setup.md`, step 3)

> Walk me through knowledge/change-policy.example.yaml one rule at a time. Ask me what our real rule is for each rate
> plan, the late check-out and early check-in times and fees, our OTA sources and name changes. Write
> knowledge/change-policy.yaml and make doctor must show "change policy" as PASS.

**Phase 3: your property** (`workflows/00-setup.md`, step 4)

> Help me fill config/hotel.yaml (name, time zone, currency, languages) and knowledge/property.md, faq.md and
> signature.md. The signature must keep the AI disclosure line.

**Phase 4: your PMS data** (`workflows/00-setup.md`, step 5; `docs/integrations.md`)

> I will export reservations, rates and rooms from our PMS as CSV. Tell me the columns this agent needs, check my
> files in data/imports, and set systems.pms.adapter to csv. Run make doctor.

**Phase 5: your mailbox** (`workflows/00-setup.md`, step 6)

> Connect our reservations mailbox over IMAP. List it under mailboxes in config/agent.yaml, put the credentials in
> .env (never in a chat or a config file) and run make doctor. Remember the agent only reads the mailbox.

**Phase 6: the first real pass** (`workflows/10-change.md`)

> Run make run with --dry-run first, then for real, and explain every decision to me in plain words: which booking
> it matched, which policy rule applied and what it drafted.

**Phase 7: working the queue** (`workflows/80-review.md`)

> Show me what is waiting. For each draft tell me who wrote, what they ask, what the policy says and what the draft
> says. I will tell you to approve, edit or reject.

**Phase 8: going live** (`workflows/90-go-live.md`)

> Walk me through the go-live checklist. Do not switch to live mode yourself. Tell me what is still missing.

If `llm.provider` is `interactive`, a run can stop with exit code 3 and a parked prompt in `data/pending/`. That is not
an error. Claude reads the prompt, writes the answer file next to it and runs the same command again.

## 8. Connect your systems

Status words used here: **universal** means it works with any system through a common protocol. **stub** means the
interface exists and nothing is built. We do not say an integration exists when it does not. `make doctor` shows what
works on your machine.

| System | Adapter | Status | Environment variables |
|---|---|---|---|
| Email | `imap` (IMAP read + SMTP send) | **universal**, works with any mail provider | `EMAIL_ADDRESS`, `EMAIL_PASSWORD`, `IMAP_HOST`, `SMTP_HOST`, `SMTP_PORT` |
| PMS | `csv` | **universal**, works with any PMS | none: files in `data/imports/` |
| PMS | `cloudbeds`, `cli` | **stub** for this agent | not used here |
| Email | `gmail` | **stub** for this agent | not used here |
| Everything else | chat, POS, accounting, reviews, calendar, payments | **stub**, not used by this agent | |

The `mock` adapters (email, PMS) are for the demo and the tests. The core library carries adapters for Cloudbeds
and Gmail, but this agent's flow is not tested against them, so we call them stubs here. If you need one, ask your
Claude session to follow the recipe in `docs/integrations.md`.

### Email: `imap`

Set `systems.email.adapter: imap` in `config/hotel.yaml`. Put this in `.env`:

```text
EMAIL_ADDRESS=reservations@example.com
EMAIL_PASSWORD=             # an app password, never your login password
IMAP_HOST=imap.example.com
SMTP_HOST=smtp.example.com
SMTP_PORT=587
```

List the mailbox in `config/agent.yaml`:

```yaml
mailboxes:
  - name: reservations
    address: reservations@example.com
    env_prefix: ""
```

You can list several mailboxes. A mailbox with `env_prefix: "RES_"` reads `RES_EMAIL_PASSWORD`, `RES_IMAP_HOST`
and so on, and never the plain variables. Each reply goes out from the mailbox the email arrived on, threaded to the
guest's message, with your signature.

The agent reads mail read-only. It never marks mail as read, moves it or deletes it. Attachments are saved to
`data/attachments/` (15 MB per file at most), never opened and never run. Test with `make doctor`.

### PMS: `csv`

Export three files and save them in `data/imports/`. Samples are in `fixtures/hotel/csv/`.

| File | Columns that matter |
|---|---|
| `data/imports/reservations.csv` | `id`, `external_ref` (the confirmation number), `status`, `check_in`, `check_out`, `room_type_id`, `source`, `total`, `currency`, `rate_plan`, `guest_email`, `guest_last_name` |
| `data/imports/rates.csv` | `date`, `room_type_id`, `price`, `min_los`, `available`, `closed` (one row per night and room type, 12 months ahead) |
| `data/imports/rooms.csv` | `id`, `name`, `max_occupancy`, `count`, `rank` |

`rate_plan` must match a key in your policy file. `source` is compared with `ota_sources`. In CSV mode the agent cannot
write to your PMS. An approved change is appended to `data/exports/pms_writes.csv` for a person to key in. Test with `make doctor`.

### The change policy: `knowledge/change-policy.yaml`

Required. Copy the example and edit it:

```bash
cp knowledge/change-policy.example.yaml knowledge/change-policy.yaml
```

```yaml
rate_plans:
  flexible:         {free_change_until_days: 2, free_cancel_until_days: 2, late_fee: first_night}
  non_refundable:   {changes: false, cancellation_refund: false}
  advance_purchase: {free_change_until_days: 14, change_fee: 25, free_cancel_until_days: null}
ota_sources: [booking.com, expedia]
ota_bookings: redirect          # redirect | human
late_checkout: {free_until: "12:00", paid_until: "14:00", fee: 30, later: human}
early_checkin: {free_from: "13:00", paid_from: "10:00", fee: 30, earlier: human}
name_change: allowed            # allowed | human
```

`days before arrival` = the arrival date minus the date the email arrived, both in your hotel's time zone.
`free_change_until_days: 2` means free when 2 or more days remain. No policy file: the run stops with one line that names it.

### The handoff folder (optional)

If you run `inbox-router-ai`, set `handoff.dir` in `config/agent.yaml` to the folder it writes (default: next to this
repo, in a folder called `inbox-handoff`). The agent claims its files from the changes queue inside it,
writes its own heartbeat so the router knows it is alive, and reports each result in its done folder.
Everything else about the folder is in `docs/how-it-works.md`.

## 9. Run it

```bash
make run                         # one pass over new change requests
make run ARGS="--limit 5"        # at most 5 emails per mailbox
make run ARGS="--dry-run"        # compute everything, write nothing
make watch                       # keep running every 2 minutes
make review                      # what is waiting for your team
make report                      # what the agent did
make schedule ARGS="--all"       # print the cron / launchd / systemd snippet
```

**The first line of a pass says where work came from**, for example `intake: handoff (router seen 3 min ago)` or
`intake: imap (no router folder at ../inbox-handoff)`.

**The review queue.**

```bash
python3 tools/review.py list
python3 tools/review.py show <id>
python3 tools/review.py approve <id> --by "Dana"
python3 tools/review.py edit <id> --body-file my-version.txt --by "Dana"
python3 tools/review.py reject <id> --reason "guest called instead"
python3 tools/review.py send     # live mode only
```

`show` prints the draft, why it needs a person, the policy rule, the totals, and the exact PMS change. `--by` puts
your name in the PMS note ("Late check-out 13:00 approved by Dana"). `send` applies the PMS change first and then sends the reply.
A cancellation is never applied: `show` gives you the line to do in the PMS.

**What `--dry-run` writes.** It uses a copy of the database in memory. It writes no claim, no heartbeat and no file in
the handoff folder. The only trace is the log file in `data/logs/`.

**Scheduling.** `config/agent.yaml` has one job, `main`, every 2 minutes. `make schedule ARGS="--all"` prints the snippet for it.
The same snippets are in `scheduler/` for cron, launchd (a Mac) and systemd (a Linux box or a VPS).

**Subscription or API.** `llm.provider: interactive` uses your open Claude Code session: no extra cost, and you see how
the agent thinks, but a person must answer. `claude-code` runs the `claude` command on your own login from a scheduler:
automated use of a personal Pro or Max subscription is subject to Anthropic's usage policy and rate limits. For steady
volume use `anthropic` with your own `ANTHROPIC_API_KEY`. Each pass makes at most three small model calls per email.

## 10. Go live

Going live is your decision. `workflows/90-go-live.md` has the full checklist. In short:

- [ ] At least 30 real change requests reviewed in shadow mode, and an edit rate under 20 %.
- [ ] Your cancellation policy owner checked `knowledge/change-policy.yaml`.
- [ ] IMAP and your PMS data pass `make doctor`.
- [ ] `knowledge/signature.md` exists, with the AI disclosure line.
- [ ] Your team knows a cancellation stays a manual PMS action.

Then:

```bash
python3 tools/review.py stale     # clear the shadow-era queue
# set mode: live in config/hotel.yaml
make run
```

What changes in live mode: `tools/review.py send` applies the approved PMS change and sends the approved reply. What does not
change: every draft still waits for a person, `autonomy: draft` is still enforced, and a cancellation is still yours to do.
Kill switch: set `mode: shadow` again.

## 11. Guardrails and safety

**The agent never**

- changes or cancels a booking in your PMS by itself,
- refunds, credits or waives a fee,
- edits a booking made through an OTA,
- says a change is done, or that a late check-out or an early check-in is "guaranteed",
- sends anything without a person's approval (config validation refuses `send` with one readable line),
- marks, moves or deletes your mail.

**It hands over to a person** for a non-refundable rate, a change outside policy, an unknown rate plan, a booking it
cannot match, a lower new total, a refund word in the email, a router flag, low confidence, a late check-out or early
check-in outside the paid window, a language your hotel does not serve, and any draft with an amount the code did not compute.

**Data.** Card numbers are masked on the way in. Attachments are stored with owner-only permissions. The handoff folder
holds redacted email text: keep it on the same machine and the same disk protection as `data/`.
`retention_days` in `config/hotel.yaml` says how long processed items stay in `data/agent.db`.

**Telling guests they talk to AI (EU AI Act, Article 50).** Guests in the EU must be able to tell that part of a reply
was prepared by AI. `knowledge/signature.md` is appended to every reply. Keep the disclosure line in it. The example reads:
"This reply was prepared with AI assistance and checked by our team. If anything looks wrong, reply to this email and a
person will help you." Translate it into your guests' languages. `make doctor` and the go-live checklist check the file exists.
Nothing here is legal advice. Ask your own adviser.

More: `docs/safety.md`.

## 12. Sub-agents in this repo

None. Inbox Changes AI is one agent with one job. It has no coach layer.
The other agents of the Inbox Engine pack are separate repos (section 16).

## 13. Customising

- **Your rules.** `knowledge/change-policy.yaml`. Change a number, run `make test` and `make demo`, and see the effect.
- **Your facts and tone.** `knowledge/property.md`, `knowledge/faq.md`, `knowledge/signature.md`.
- **How it is asked to think.** `prompts/gate.md`, `prompts/extract.md`, `prompts/reply.md`. Plain markdown. The tone line
  in `prompts/reply.md` is the place to change the voice. Do not remove the hard rules in it.
- **Thresholds.** `confidence_threshold` and `intake.gate_confidence` in `config/agent.yaml`.
- **Alternatives offered when dates are full.** `alternatives:` in `config/agent.yaml` (shift order and maximum).
- **Another language.** Add its two-letter code to `hotel.languages` in `config/hotel.yaml`. The reply is written in the
  guest's language when it is in that list. Otherwise the draft is in your first language and the item waits for a person.
- **Another mailbox.** Add it under `mailboxes:` with its own `env_prefix`.

## 14. Troubleshooting and FAQ

`workflows/99-troubleshooting.md` has the table. The common ones:

| You see | Do this |
|---|---|
| `policy file knowledge/change-policy.yaml not found` | `cp knowledge/change-policy.example.yaml knowledge/change-policy.yaml` |
| `autonomy: send is not allowed.` | set `autonomy: draft` in `config/agent.yaml` |
| exit code 3 and a parked prompt | `llm.provider` is `interactive`: answer it, run again |
| a draft is `needs_human` and you do not see why | `python3 tools/review.py show <id>` and read `draft.reasons` |
| `could not match the booking: 0 candidates` | your PMS export is old, or lacks `external_ref` or `guest_email` |
| `no rule for the rate plan` | add the plan to `rate_plans:` or fix the `rate_plan` column |
| `blocked: send_email` | shadow mode, as designed. See section 10 |

**Can it cancel a booking for me?** No. It tells you whether the policy allows it and writes the reply. You cancel in the PMS.

**Does it work without the router?** Yes. Set `intake.mode: imap` or leave `auto`. It reads its own mailbox.

**Can I use it with Cloudbeds, Mews or Opera?** Through CSV exports today. A live connection is a stub for this agent.

**What if two agents answer the same email?** They cannot. The first to claim an email owns it (a claim file in the handoff folder),
and a double feed makes one item.

## 15. Measuring the benefit

Before you start, note how long a change request waits for an answer today. Use your own mailbox for a typical week.

```bash
make report
python3 tools/report.py --days 7
```

`make report` shows emails seen and skipped, change requests checked, outcomes (`free`, `fee`, `not_allowed`, `redirect`,
`no_availability`, `unmatched`), the share your team edited before sending, the median time from draft ready to your team's
decision, and the model calls and tokens used. Compare that median with the time you noted. That gap is your result.
A falling edit rate over several weeks tells you the policy file and the notes are right and that live mode is close.
`docs/benefits.md` lists the caveats.

## 16. About

Built by [TH1](https://th1.ai). Licensed under the MIT licence (`LICENSE`). Want it set up and run for you? See th1.ai.

### Other agents in the pack

This repo is part of the Inbox Engine pack: 1 router and 8 agents that share one handoff folder
(contract inbox-handoff/1, implemented in `tools/handoff.py`). Each repo also works on its own.

| Repo | Job |
|---|---|
| [inbox-router-ai](https://github.com/th1-ai/inbox-router-ai) | reads every mailbox and hands each email to the right agent |
| [inbox-enquiry-ai](https://github.com/th1-ai/inbox-enquiry-ai) | answers rate and availability emails with a priced quote draft |
| [inbox-groups-ai](https://github.com/th1-ai/inbox-groups-ai) | turns group and corporate requests into priced group quotes |
| [inbox-events-ai](https://github.com/th1-ai/inbox-events-ai) | drafts wedding and meeting proposals |
| [inbox-ota-ai](https://github.com/th1-ai/inbox-ota-ai) | matches Booking.com and Expedia notification emails to the PMS |
| [inbox-concierge-ai](https://github.com/th1-ai/inbox-concierge-ai) | pre-arrival requests: transfers, tables, special occasions |
| [inbox-follow-up-ai](https://github.com/th1-ai/inbox-follow-up-ai) | follows up quotes nobody answered, on day 2 and day 5 |
| [inbox-invoices-ai](https://github.com/th1-ai/inbox-invoices-ai) | routes supplier bills to accounts |

**How they connect.** Clone the repos side by side in one parent folder, so that
inbox-router-ai, inbox-enquiry-ai and the others sit next to each other. They all default to the
same shared folder, inbox-handoff next to them (`handoff.dir` in `config/agent.yaml`), which the
router creates with its own handoff-init step. The router writes work there and each agent takes its
own share. When the router is not running, an agent falls back to its own intake (`intake.mode: auto`).

Changelog: 0.1.0, first release of the agent. Handoff contract inbox-handoff/1.
