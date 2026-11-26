# Workflow: first-run setup

Objective: get Inbox Changes AI from a fresh clone to a working demo, then to your
real policy, your PMS export and your mailbox, in one sitting.

## Steps

1. **Install and check.**
   ```bash
   make setup
   make doctor
   ```
   `make setup` creates the virtualenv, installs `requirements.txt`, and copies
   `.env.example` to `.env` and every `config/*.example.yaml` to `config/*.yaml`
   (never over a file you already edited). `make doctor` shows a `FAIL` on
   "change policy" until step 3, and a `FAIL` on "hotel identity" until step 4 (the property name is still the sample).
   Both are expected on a fresh clone.

2. **Run the demo.** No credentials needed.
   ```bash
   make demo
   ```
   Expect nine sample emails: seven change requests drafted, two skipped (an auto-reply and a
   rate question), then the two handoff-mode drafts, and the line
   `DEMO OK — 7 items processed, 7 drafted, 0 sent (shadow)`. If you do not see it, read
   `workflows/99-troubleshooting.md` first.

3. **Write your change policy.** This file is required. The agent checks it before
   anything else.
   ```bash
   cp knowledge/change-policy.example.yaml knowledge/change-policy.yaml
   ```
   Open it with the hotel and change every number to match the real rules: free change
   and free cancellation windows per rate plan, the late check-out and early check-in
   bands and fees, which booking sources are OTAs, and whether name changes are allowed.
   The rate plan names must match the `rate_plan` column of your PMS export.
   Run `make doctor`: "change policy" must be `PASS`.

4. **Fill in the property.** Edit `config/hotel.yaml` (name, time zone, currency,
   languages). Then:
   ```bash
   cp knowledge/property.example.md knowledge/property.md
   cp knowledge/faq.example.md      knowledge/faq.md
   cp knowledge/signature.example.md knowledge/signature.md
   ```
   Replace the sample content. `knowledge/signature.md` is added to every reply.

5. **Connect the PMS data.** Start with the CSV adapter, which works with any PMS.
   Export `reservations.csv`, `rates.csv` and `rooms.csv` into `data/imports/`
   (the columns are in `docs/integrations.md`; samples are in `fixtures/hotel/csv/`).
   Add a `rate_plan` column to the reservations export. Set `systems.pms.adapter: csv`.
   Run `make doctor`.

6. **Connect the mailbox.** Set `systems.email.adapter: imap`, list the mailbox under
   `mailboxes:` in `config/agent.yaml`, and put its credentials in `.env`
   (`docs/integrations.md`). Use an app password. The agent reads the mailbox read-only:
   it never marks, moves or deletes mail.

7. **Pick how the agent thinks.** `llm.provider` starts as `interactive`: the agent asks
   this Claude Code session and exits with code 3 until you answer
   (`CLAUDE.md` explains the loop). Move to `claude-code` or `anthropic` when you are happy.

8. **Optional: the router.** If `inbox-router-ai` runs on this machine, set `handoff.dir`
   in `config/agent.yaml` to its shared folder. With `intake.mode: auto` the agent
   then takes its work from the router while the router is alive and from its own
   mailbox when it is not.

9. **Re-check.**
   ```bash
   make doctor
   ```
   Then move to `workflows/10-change.md`.
