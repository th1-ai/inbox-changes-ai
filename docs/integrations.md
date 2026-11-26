# Connecting your systems

Every connector in this repo is one of three things, and the table says which.
We will not tell you an integration exists when it does not.

| Badge | Means |
|---|---|
| **built** | Written against the real API and tested against it. |
| **universal** | Works with any system through a common protocol: IMAP/SMTP, CSV, a webhook. |
| **stub** | Interface only. Calling it raises a clear error with a recipe for adding it. |

Check what is actually working on your machine at any time:

```bash
make doctor
```

## What this agent uses

Inbox Changes AI reads a mailbox and your PMS data. It does not use chat, a POS, accounting or payments.

| System | Adapter | Status for this agent | Reads | Writes |
|---|---|---|---|---|
| Email | `imap` (IMAP read + SMTP send) | **universal** (works with any provider) | the mailboxes in `mailboxes:`, read-only | the reply, from the mailbox the email arrived on, only after approval |
| Email | `mock` | universal | `fixtures/inbound/` | `data/exports/sent_email.jsonl` |
| PMS | `csv` | **universal** (works with any PMS) | `reservations.csv`, `rates.csv`, `rooms.csv` in `data/imports/` | `data/exports/pms_writes.csv`, for a person to key in |
| PMS | `mock` | universal | `fixtures/hotel/*.json` | `data/exports/pms_writes.csv` |
| PMS | `cloudbeds`, `cli` | **stub** for this agent (the core adapter exists; this agent's flow is not tested against it) | | |
| Email | `gmail` | **stub** for this agent (same note) | | |
| Handoff folder | local filesystem, `tools/handoff.py` | universal | `queue/changes/` | claims, done, returned, threads, heartbeat |
| Policy | `knowledge/change-policy.yaml` | required | your rules | none |
| Everything else (`messaging`, `pos`, `accounting`, `reviews`, `calendar`, `payments`, `procurement`, `locks`) | | **stub**, not used here | | |

Check what works on your machine at any time:

```bash
make doctor
```

### PMS - `systems.pms.adapter: csv`

Export from your PMS and drop the files in `data/imports/`. Samples are in `fixtures/hotel/csv/`.

- `reservations.csv` - `id, external_ref, status, check_in, check_out, room_type_id, room_type_name, adults,
  children, source, total, balance, currency, rate_plan, guest_email, guest_first_name, guest_last_name, guest_phone`
- `rooms.csv` - `id, name, max_occupancy, count, rank` (`rank` 1 is the entry room; the agent offers other types in rank order)
- `rates.csv` - `date, room_type_id, price, currency, min_los, available, closed` (one row per night and room type, for the next 12 months)

Two columns matter more than the rest:

- `rate_plan` must match a key under `rate_plans:` in `knowledge/change-policy.yaml` (`flexible`, `non_refundable`, ...).
- `source` is compared with `ota_sources:` in the policy. A source that matches is never edited by the agent.

Headers are matched loosely (`checkIn`, `check_in` and `Check In` all work). Dates are `YYYY-MM-DD`.

In CSV mode the agent cannot write to your PMS. Every approved change is appended to `data/exports/pms_writes.csv`
with the reservation, the field and the new value, for a person to key in. That is how you check its judgement before
you give it write access.

### Email - `systems.email.adapter: imap`

In `.env`:

```
EMAIL_ADDRESS=reservations@example.com
EMAIL_PASSWORD=            # an APP password, never your login password
IMAP_HOST=imap.example.com
SMTP_HOST=smtp.example.com
SMTP_PORT=587              # 587 STARTTLS, 465 implicit TLS
```

**Several mailboxes.** List each one under `mailboxes:` in `config/agent.yaml` with an `env_prefix`. A mailbox with
`env_prefix: "RES_"` reads `RES_EMAIL_PASSWORD`, `RES_IMAP_HOST` and so on, and never falls back to the plain
variables. An empty prefix reads the plain ones. The reply goes out from the mailbox the email arrived on.

**Read-only.** The agent fetches with `BODY.PEEK` on a read-only folder. It never marks mail as read, moves it or deletes it.
**Attachments** are saved to `data/attachments/<dedup_key>/` (the router's folder in handoff mode), up to 15 MB each
(`EMAIL_ATTACHMENT_MAX_BYTES`), and are never opened or run.
**Threading.** Replies carry `In-Reply-To` and `References` of the guest's message and `knowledge/signature.md`.

### The handoff folder (optional)

`handoff.dir` in `config/agent.yaml` points at the folder `inbox-router-ai` writes. The contract is `inbox-handoff/1`;
`tools/handoff.py` is the only code that touches it. With `intake.mode: auto` the agent uses the folder while
`router.heartbeat.json` is younger than `router_stale_minutes` and its own mailbox otherwise. The agent
writes `agents/changes.heartbeat.json` on every pass, so the router knows it is alive.

## Implement your own

<a id="implement-your-own"></a>

The interface is small on purpose, and your Claude Code session can do this with
you in an afternoon. Open `claude` in this folder and paste:

> Read `docs/integrations.md#implement-your-own` and `core/adapters/base.py`.
> I need a PMS adapter for **<your system>**. Its API docs are at **<url>** and
> I have credentials in `.env` as `<VAR names>`. Copy `core/adapters/pms_csv.py`
> as the shape, implement `ping`, `capabilities` and the read methods first,
> register it in `core/adapters/__init__.py`, and stop before the write methods
> so I can check the reads with `make doctor`.

### The five steps

**1. Copy the closest existing adapter.**
`core/adapters/pms_csv.py` for a PMS, `email_imap.py` for a mailbox,
`messaging_webhook.py` for a chat channel. They are short and heavily commented.

**2. Implement `ping()` and `capabilities()` first.**

```python
def ping(self) -> HealthCheck:
    """Never raises. Returns ok=False with a fix_hint a hotel can act on."""

def capabilities(self) -> set[str]:
    """The method names that actually do something on this adapter."""
```

`make doctor` reads both. Getting them right first means the rest of the work has
a feedback loop.

**3. Implement the reads.** Map the vendor's fields onto the dataclasses in
`core/adapters/base.py` (`Reservation`, `Guest`, `RoomType`, `RateRow`,
`EmailMessage`, `ChatMessage`). Put anything you do not map into `.extra` rather
than dropping it. Dates are ISO `YYYY-MM-DD`. Money is a float in the hotel's
currency.

**4. Implement the writes, each with the guard.**

```python
from core.adapters.base import guarded_write

@guarded_write("pms_write")
def add_note(self, reservation_id: str, text: str) -> dict:
    ...
```

The decorator is not optional. Without it your adapter can write while the agent
is in shadow mode, which defeats the entire safety model. The action name should
be one of the values in `review.require_approval_for`.

**5. Register it.** One line in `core/adapters/__init__.py`:

```python
REGISTRY["pms"]["yoursystem"] = "core.adapters.pms_yoursystem:YourSystemPMS"
```

Then set `systems.pms.adapter: yoursystem` in `config/hotel.yaml` and run
`make doctor`.

### Rules that matter

- **`ping()` never raises.** It returns `HealthCheck(ok=False, ...)` with a hint.
  A broken adapter must still produce a readable doctor table.
- **Every write is decorated.** No exceptions.
- **Rate limits belong in the adapter.** Use `core/adapters/_http.py:RateLimiter`.
  Retry 429 and 5xx with backoff; never retry a 4xx.
- **Never log a credential.** `core/log.py` masks anything whose key looks like a
  secret, but do not rely on it.
- **Redact on ingestion.** Any guest-written text goes through
  `core.redact.redact()` before it is stored or shown to a model.
- **Write a test.** Copy `tests/test_core_adapters_mock_csv.py`. It should run
  with no network: feed your parser a fixture, check the dataclass that comes out.

### `core/` is shared

`core/` is identical in all 28 agents in this family. If you change something in
`core/`, keep it generic - a hotel-specific tweak belongs in `tools/` or in your
own adapter file, not in the shared runtime.
