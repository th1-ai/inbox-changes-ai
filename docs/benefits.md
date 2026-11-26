# The business case

Change requests are small and they pile up. A guest asks to move two days, to leave later, to cancel.
Before anyone can answer, a person must find the booking, read the rate rules, check the new dates
in the PMS and work out the price. That is three lookups for an answer that is usually simple.

Inbox Changes AI does the three lookups before your team opens the email. The team gets a ready reply and
the exact PMS change written down. They read it, fix it if needed and click.

**What the roster promises.** "Every change request checked against policy and availability, with a ready reply and the
exact PMS change written down for one click by your team."

## What to measure

`make report` reads `data/agent.db` and shows:

- **Volume**: emails seen, change requests checked, and how many were skipped (not a change request).
- **Outcomes**: how many were `free`, `fee`, `not_allowed`, `redirect`, `no_availability` or `unmatched`.
- **Edit rate**: the share of decisions your team edited before sending. A falling rate over weeks is the sign that the
  policy file and the knowledge notes are right. It is also the main input to `workflows/90-go-live.md`.
- **Time to a decision**: the time between the draft being ready and your team deciding.
- **Model use**: calls and tokens recorded for each model task.

Measure the time to answer a change request **today**, before you start, from your own mailbox. Put the number next to
the median from `make report` after a month. That comparison is your own case. We do not quote one for you.

## Honest caveats

- The agent is only as good as `knowledge/change-policy.yaml` and the PMS export. A wrong `rate_plan` column or stale
  `rates.csv` gives a wrong check. `make doctor` checks that the files exist, not that the numbers are right.
- It does not know how busy the day is. A late check-out is always "subject to the day" and your team confirms it.
- With the CSV adapter a person keys in each approved PMS change. The saving is the lookups and the writing, not the keying.
- Drafts in a language other than the hotel's are held for a person on purpose.
