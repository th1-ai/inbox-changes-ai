# Workflow: shadow to live

Objective: decide, with the hotel, when approved drafts may really go out and when approved PMS changes may be applied.

Going live is the hotel's decision. Never switch `mode` yourself.

## Checklist (all must be true)

- [ ] At least 30 real change requests reviewed in shadow mode (`make review`, `make report`).
- [ ] The edit rate is under 20 % (`make report`), and you read what the team changed.
- [ ] `knowledge/change-policy.yaml` was checked by the person who owns your cancellation policy.
- [ ] The amount check never fired on a draft you approved (look for "names an amount" in `draft.reasons`).
- [ ] `systems.email.adapter` is `imap` (or `gmail`) and `make doctor` shows every mailbox as `PASS`.
- [ ] `systems.pms.adapter` is your real PMS or `csv`, and `make doctor` is `PASS`.
- [ ] `knowledge/signature.md` and its AI disclosure line exist and read well (see `docs/safety.md`).
- [ ] Your team knows a cancellation is still a manual PMS action.
- [ ] `autonomy: draft` is still set. The agent never sends on its own, even in live mode.

## Steps

1. Clear the shadow-era queue, so nothing old goes out by surprise:
   ```bash
   python3 tools/review.py stale
   ```
2. Set `mode: live` in `config/hotel.yaml`.
3. Run one pass with the hotel watching:
   ```bash
   make run
   python3 tools/review.py list
   ```
4. Approve one item, then run `python3 tools/review.py send`. Check the sent email in the mailbox and the PMS note or the row in `data/exports/pms_writes.csv`.
5. Keep reviewing every draft. Live mode removes the shadow block. It does not remove the review.

## Kill switch

Set `mode: shadow` again. The next `send` is blocked and every approval is kept.
