"""tools/policy_engine.py - the deterministic part of Inbox Changes AI.

Plain functions over plain data: no model, no network, no file writes. The
booking match, the policy check, the availability check and the price are all
decided here, so every answer can be explained in one log line. The model only
reads the email (extract) and writes the words (reply).

    decide(policy, req, ...) -> Decision
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from core.adapters.base import RateRow, Reservation, RoomType

CHANGE_KINDS = ("date_change", "room_change")
OTA_KINDS = ("date_change", "cancellation", "room_change", "name_change")
OUTCOMES = ("free", "fee", "not_allowed", "redirect", "no_availability", "unmatched")
SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£"}
REFUND_WORDS = re.compile(
    r"\b(refund\w*|reimburs\w*|money back|chargeback|reembols\w*|devoluci[oó]n|waive\w*|"
    r"compensat\w*)\b", re.I)


class PolicyError(RuntimeError):
    """The policy file is missing or unreadable. The message is one readable line."""


# --------------------------------------------------------------------------
# policy file
# --------------------------------------------------------------------------
def load_policy(root: Path, relative: str = "knowledge/change-policy.yaml",
                *, allow_example: bool = False) -> dict:
    """Read the change policy. ``allow_example`` (demo only) falls back to the .example file."""
    import yaml
    path = Path(relative)
    path = path if path.is_absolute() else root / path
    if not path.exists() and allow_example:
        path = path.with_name(path.stem + ".example" + path.suffix)
    if not path.exists():
        raise PolicyError(
            f"policy file {relative} not found. Copy knowledge/change-policy.example.yaml "
            f"to {relative} and edit it.")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise PolicyError(f"{relative} is not valid YAML: {str(exc).splitlines()[0]}") from None
    if not isinstance(data, dict) or not isinstance(data.get("rate_plans"), dict):
        raise PolicyError(f"{relative} needs a `rate_plans:` mapping. "
                          f"Compare it with knowledge/change-policy.example.yaml.")
    return data


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def money(amount: float | None, currency: str) -> str:
    """Format in the hotel currency: ``$1,245.00``, or ``NOK 1,245.00`` without a symbol."""
    if amount is None:
        return ""
    sign = "-" if amount < 0 else ""
    text = f"{abs(amount):,.2f}"
    symbol = SYMBOLS.get(currency.upper())
    return f"{sign}{symbol}{text}" if symbol else f"{sign}{currency.upper()} {text}"


def received_date(received_at: str, tz_name: str) -> date:
    """The date the email arrived, in the hotel time zone."""
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(tz_name)
    except Exception:  # noqa: BLE001
        tz = timezone.utc
    try:
        when = datetime.fromisoformat(str(received_at).replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(tz).date()
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(tz).date()


def parse_date(text: str) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except ValueError:
        return None


def minutes(hhmm: str) -> int | None:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(hhmm or ""))
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    return h * 60 + mi if h < 24 and mi < 60 else None


def stay_nights(check_in: str, check_out: str) -> list[str]:
    a, b = parse_date(check_in), parse_date(check_out)
    if a is None or b is None or b <= a:
        return []
    return [(a + timedelta(days=i)).isoformat() for i in range((b - a).days)]


def mentions_refund(text: str) -> bool:
    return bool(REFUND_WORDS.search(text or ""))


_AMOUNT = re.compile(
    r"(?:[$€£]|\bUSD|\bEUR|\bGBP|\bNOK|\bSEK|\bCHF)\s?(\d[\d,]*(?:\.\d{1,2})?)"
    r"|(\d[\d,]*(?:\.\d{1,2})?)\s?(?:[$€£]|USD\b|EUR\b|GBP\b|NOK\b|SEK\b|CHF\b|"
    r"dollars?\b|euros?\b|pounds?\b|dólares\b)", re.I)


def amounts_in(text: str) -> list[float]:
    out = []
    for m in _AMOUNT.finditer(text or ""):
        raw = (m.group(1) or m.group(2) or "").replace(",", "")
        try:
            out.append(float(raw))
        except ValueError:
            pass
    return out


def unexpected_amounts(text: str, allowed: set[float]) -> list[float]:
    """Amounts in ``text`` the engine never computed (the amount check)."""
    return [a for a in amounts_in(text)
            if not any(abs(a - ok) < 0.005 for ok in allowed)]


# --------------------------------------------------------------------------
# the decision
# --------------------------------------------------------------------------
@dataclass
class Decision:
    request_type: str = ""
    outcome: str = "unmatched"
    stance: str = "ask_info"
    rule: str = ""
    policy_line: str = ""
    needs_human: bool = False
    reasons: list[str] = field(default_factory=list)
    reservation: dict | None = None
    days_before: int | None = None
    fee: float | None = None
    old_total: float | None = None
    new_total: float | None = None
    difference: float | None = None
    new_check_in: str = ""
    new_check_out: str = ""
    new_room_type_id: str = ""
    alternatives: list[dict] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)
    pms_patch: dict | None = None
    time_wanted: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    def log_line(self) -> str:
        bits = [f"{self.request_type}", f"outcome={self.outcome}", f"rule={self.rule or '-'}"]
        if self.days_before is not None:
            bits.append(f"days_before={self.days_before}")
        if self.fee is not None:
            bits.append(f"fee={self.fee:.2f}")
        if self.difference is not None:
            bits.append(f"difference={self.difference:+.2f}")
        return " ".join(bits)

    def allowed_amounts(self) -> set[float]:
        values = {self.fee, self.old_total, self.new_total,
                  abs(self.difference) if self.difference is not None else None}
        if self.reservation:
            values.add(self.reservation.get("total"))
        for alt in self.alternatives:
            for key in ("new_total", "difference"):
                v = alt.get(key)
                values.add(abs(v) if isinstance(v, (int, float)) else None)
        return {float(v) for v in values if isinstance(v, (int, float))}


def reservation_summary(res: Reservation, plan: str) -> dict:
    return {"id": res.id, "external_ref": res.external_ref, "status": res.status,
            "guest_name": res.guest.full_name, "guest_email": res.guest.email,
            "check_in": res.check_in, "check_out": res.check_out,
            "room_type_id": res.room_type_id, "room_type_name": res.room_type_name,
            "source": res.source, "rate_plan": plan, "total": res.total,
            "currency": res.currency}


def rate_plan_of(res: Reservation) -> str:
    return str(res.extra.get("rate_plan", "") or "").strip().lower().replace(" ", "_")


def is_ota(res: Reservation, policy: dict) -> bool:
    sources = [str(s).lower() for s in (policy.get("ota_sources") or [])]
    return str(res.source or "").strip().lower() in sources


# --------------------------------------------------------------------------
# find the reservation (spec step 3)
# --------------------------------------------------------------------------
def find_reservation(reservations: list[Reservation], req: dict, from_email: str,
                     today: date) -> tuple[Reservation | None, str, list[str]]:
    """Booking match order: reference, then sender email, then last name + arrival date.

    Returns ``(reservation, reason, candidate_ids)``. ``reservation`` is None for
    zero or several matches and ``reason`` says which ("could not match the
    booking: 2 candidates").
    """
    ref = str(req.get("reservation_ref") or "").strip().lower()
    if ref:
        for r in reservations:
            if ref in (r.id.lower(), r.external_ref.lower()):
                return r, f"matched on booking number {ref}", [r.id]
    live = [r for r in reservations if r.status == "confirmed"
            and (parse_date(r.check_out) or date.min) >= today]
    email = (from_email or "").strip().lower()
    if email:
        mine = [r for r in live if r.guest.email.lower() == email]
        if len(mine) == 1:
            return mine[0], "matched on the sender email", [mine[0].id]
        if len(mine) > 1:
            ids = [r.id for r in mine]
            return None, f"could not match the booking: {len(mine)} candidates", ids
    last = str(req.get("guest_name") or "").strip().split(" ")[-1].lower()
    arrival = str(req.get("current_check_in") or "")[:10]
    if last and arrival:
        named = [r for r in live if r.guest.last_name.lower() == last and r.check_in == arrival]
        if len(named) == 1:
            return named[0], "matched on last name and arrival date", [named[0].id]
        if len(named) > 1:
            return None, f"could not match the booking: {len(named)} candidates", \
                [r.id for r in named]
    return None, "could not match the booking: 0 candidates", []


# --------------------------------------------------------------------------
# policy first (spec step 4)
# --------------------------------------------------------------------------
@dataclass
class PolicyResult:
    outcome: str
    rule: str
    stance: str
    policy_line: str
    fee: float | None = None
    human: bool = False


def _no_rule(plan: str) -> PolicyResult:
    return PolicyResult("not_allowed", "no_rule_for_plan", "team_check",
                        f"There is no rule for the rate plan '{plan or 'unknown'}' in the policy file.",
                        human=True)


def check_change(policy: dict, res: Reservation, days: int, first_night: float) -> PolicyResult:
    plan = rate_plan_of(res)
    rules = (policy.get("rate_plans") or {}).get(plan)
    if not isinstance(rules, dict):
        return _no_rule(plan)
    if rules.get("changes") is False:
        return PolicyResult("not_allowed", f"{plan}: no changes", "no",
                            "This rate does not allow changes to the booking.", human=True)
    free_days = rules.get("free_change_until_days")
    if free_days is not None and days >= int(free_days):
        return PolicyResult("free", f"{plan}: free change until {free_days} days before arrival",
                            "yes", f"Changes are free until {free_days} days before arrival "
                                   f"({days} days remain).")
    if rules.get("change_fee") is not None:
        fee = float(rules["change_fee"])
        return PolicyResult("fee", f"{plan}: change fee inside {free_days} days", "yes_fee",
                            f"Inside {free_days} days before arrival a change costs a flat fee.", fee)
    if rules.get("late_fee") == "first_night":
        return PolicyResult("fee", f"{plan}: first night fee inside {free_days} days", "yes_fee",
                            f"Inside {free_days} days before arrival a change costs the first night.",
                            first_night)
    return PolicyResult("not_allowed", f"{plan}: outside the free window", "no",
                        "The free change window has passed and the rate has no fee rule.", human=True)


def check_cancel(policy: dict, res: Reservation, days: int, first_night: float) -> PolicyResult:
    plan = rate_plan_of(res)
    rules = (policy.get("rate_plans") or {}).get(plan)
    if not isinstance(rules, dict):
        return _no_rule(plan)
    free_days = rules.get("free_cancel_until_days")
    if rules.get("cancellation_refund") is False:
        return PolicyResult("not_allowed", f"{plan}: non-refundable", "no",
                            "This rate is non-refundable.", human=True)
    if free_days is not None and days >= int(free_days):
        return PolicyResult("free", f"{plan}: free cancellation until {free_days} days before arrival",
                            "yes", f"Cancellation is free until {free_days} days before arrival "
                                   f"({days} days remain).")
    if free_days is not None and rules.get("late_fee") == "first_night":
        return PolicyResult("fee", f"{plan}: first night fee inside {free_days} days", "yes_fee",
                            f"Inside {free_days} days before arrival a cancellation costs the first night.",
                            first_night)
    return PolicyResult("not_allowed", f"{plan}: no free cancellation", "no",
                        "This rate has no free cancellation and no fee rule for it.", human=True)


def check_time(policy: dict, kind: str, wanted: str) -> PolicyResult:
    """Late check-out (`late_checkout`) or early check-in (`early_checkin`)."""
    block = policy.get(kind) or {}
    t = minutes(wanted)
    fee = float(block.get("fee", 0) or 0)
    if kind == "late_checkout":
        free, paid = minutes(block.get("free_until", "")), minutes(block.get("paid_until", ""))
        if t is None or free is None or paid is None:
            return PolicyResult("unmatched", "no_time", "ask_info", "No time was stated.")
        if t <= free:
            return PolicyResult("free", f"late_checkout: free until {block.get('free_until')}",
                                "yes", f"Check-out up to {block.get('free_until')} is free, subject to the day.")
        if t <= paid:
            return PolicyResult("fee", f"late_checkout: fee until {block.get('paid_until')}",
                                "yes_fee", f"Check-out up to {block.get('paid_until')} has a fee, "
                                           f"subject to the day.", fee)
        return PolicyResult("not_allowed", "late_checkout: later than paid window", "team_check",
                            f"A check-out after {block.get('paid_until')} is a decision for the team.",
                            human=True)
    free, paid = minutes(block.get("free_from", "")), minutes(block.get("paid_from", ""))
    if t is None or free is None or paid is None:
        return PolicyResult("unmatched", "no_time", "ask_info", "No time was stated.")
    if t >= free:
        return PolicyResult("free", f"early_checkin: free from {block.get('free_from')}", "yes",
                            f"Check-in from {block.get('free_from')} is free, subject to the day.")
    if t >= paid:
        return PolicyResult("fee", f"early_checkin: fee from {block.get('paid_from')}", "yes_fee",
                            f"Check-in from {block.get('paid_from')} has a fee, subject to the day.", fee)
    return PolicyResult("not_allowed", "early_checkin: earlier than paid window", "team_check",
                        f"A check-in before {block.get('paid_from')} is a decision for the team.",
                        human=True)


# --------------------------------------------------------------------------
# availability and price (spec steps 5 and 6)
# --------------------------------------------------------------------------
def rate_index(rows: list[RateRow]) -> dict[tuple[str, str], RateRow]:
    return {(r.date, r.room_type_id): r for r in rows}


def nights_free(index: dict, room_type_id: str, nights: list[str], min_los_from: int | None = None) -> bool:
    for n in nights:
        row = index.get((n, room_type_id))
        if row is None or row.closed or row.available < 1:
            return False
    if min_los_from is not None and nights:
        arrival = index.get((nights[0], room_type_id))
        if arrival is not None and min_los_from < arrival.min_los:
            return False
    return True


def stay_total(index: dict, room_type_id: str, nights: list[str], fallback_per_night: float) -> float:
    """Sum of today's nightly prices; a night with no rate row uses ``fallback_per_night``."""
    total = 0.0
    for n in nights:
        row = index.get((n, room_type_id))
        total += row.price if row is not None else fallback_per_night
    return round(total, 2)


def _shift(day: str, delta: int) -> str:
    return (parse_date(day) + timedelta(days=delta)).isoformat()


def first_night_price(res: Reservation, index: dict) -> float:
    row = index.get((res.check_in, res.room_type_id))
    if row is not None:
        return round(row.price, 2)
    n = max(res.nights, 1)
    return round(res.total / n, 2)


# --------------------------------------------------------------------------
# decide: the whole deterministic pipeline for one request
# --------------------------------------------------------------------------
def _alternatives(index: dict, res: Reservation, new_in: str, new_out: str, old_nights: list[str],
                  room_types: list[RoomType], cfg: dict, today: date) -> tuple[list[dict], list[dict]]:
    """(other room types free on every new night, shifted stays of the same type)."""
    new_nights = stay_nights(new_in, new_out)
    fallback = res.total / max(res.nights, 1)
    types = []
    for rt in sorted(room_types, key=lambda r: (r.rank, r.id)):
        if rt.id == res.room_type_id:
            continue
        if nights_free(index, rt.id, new_nights):
            total = stay_total(index, rt.id, new_nights, fallback)
            types.append({"kind": "room_type", "room_type_id": rt.id, "room_type_name": rt.name,
                          "check_in": new_in, "check_out": new_out, "new_total": total,
                          "difference": round(total - res.total, 2)})
            break
    shifts = []
    for delta in cfg.get("shifts", [-1, 1, -2, 2]):
        s_in, s_out = _shift(new_in, delta), _shift(new_out, delta)
        if (parse_date(s_in) or today) <= today:
            continue
        s_nights = stay_nights(s_in, s_out)
        added = [n for n in s_nights if n not in old_nights]
        if s_nights and nights_free(index, res.room_type_id, added, len(s_nights)):
            total = stay_total(index, res.room_type_id, s_nights, fallback)
            shifts.append({"kind": "shifted_stay", "check_in": s_in, "check_out": s_out,
                           "new_total": total, "difference": round(total - res.total, 2)})
        if len(shifts) >= int(cfg.get("max", 2)):
            break
    return types, shifts


def decide(policy: dict, req: dict, *, reservations: list[Reservation], from_email: str,
           received_at: str, tz_name: str, room_types: list[RoomType],
           rates_for: Callable[[str, str], list[RateRow]], alt_cfg: dict | None = None,
           router_needs_person: bool = False, email_text: str = "",
           hotel_languages: list[str] | None = None, confidence_threshold: float = 0.80
           ) -> Decision:
    """Booking match -> policy -> availability -> price -> PMS proposal -> gate.

    ``rates_for(date_from, date_to)`` returns rate rows (any room type). Nothing
    here sends or writes. The caller stores the result and asks the model for words.
    """
    kind = str(req.get("request_type") or "other")
    d = Decision(request_type=kind, time_wanted=str(req.get("time_wanted") or ""))
    today = received_date(received_at, tz_name)
    res, why, cands = find_reservation(reservations, req, from_email, today)
    d.candidates = cands
    reasons = d.reasons
    if res is None:
        d.outcome, d.stance, d.rule = "unmatched", "ask_info", "no_booking_match"
        d.missing = ["booking number"]
        d.policy_line = "The booking could not be found."
        reasons.append(why)
        return _finish(d, policy, req, router_needs_person, email_text, hotel_languages,
                       confidence_threshold)
    plan = rate_plan_of(res)
    d.reservation = reservation_summary(res, plan)
    d.old_total = res.total
    arrival = parse_date(res.check_in)
    d.days_before = (arrival - today).days if arrival else None
    if res.status != "confirmed":
        d.outcome, d.stance, d.rule = "unmatched", "team_check", "booking_not_confirmed"
        d.policy_line = f"The booking status is {res.status}."
        reasons.append(f"booking {res.id} is {res.status}")
        return _finish(d, policy, req, router_needs_person, email_text, hotel_languages,
                       confidence_threshold)

    old_nights = stay_nights(res.check_in, res.check_out)
    horizon = (arrival or today) + timedelta(days=400)
    rows = rates_for(min(today, arrival or today).isoformat(), horizon.isoformat())
    index = rate_index(rows)
    first_night = first_night_price(res, index)
    days = d.days_before if d.days_before is not None else 0

    # OTA bookings are never edited by the agent.
    if kind in OTA_KINDS and is_ota(res, policy):
        d.outcome, d.stance, d.rule = "redirect", "redirect", "ota_booking"
        d.policy_line = f"The booking came through {res.source}, so the change goes through them."
        if str(policy.get("ota_bookings", "redirect")) == "human":
            d.rule = "ota_human"
            reasons.append("OTA booking: policy says a person decides")
        return _finish(d, policy, req, router_needs_person, email_text, hotel_languages,
                       confidence_threshold, ota_human=str(policy.get("ota_bookings")) == "human")

    if kind in ("late_checkout", "early_checkin"):
        pr = check_time(policy, kind, d.time_wanted)
        _apply(d, pr)
        if pr.outcome == "unmatched":
            d.missing = ["time"]
        elif pr.outcome in ("free", "fee"):
            label = "Late check-out" if kind == "late_checkout" else "Early check-in"
            d.pms_patch = {"action": "add_note", "reservation_id": res.id,
                           "text": f"{label} {d.time_wanted} approved by {{reviewer}}"
                                   + (f" (fee {pr.fee:.2f} {res.currency})" if pr.fee else "")}
        return _finish(d, policy, req, router_needs_person, email_text, hotel_languages,
                       confidence_threshold)

    if kind == "name_change":
        d.new_check_in = ""
        new_name = str(req.get("new_guest_name") or "").strip()
        if str(policy.get("name_change", "human")) == "allowed" and new_name:
            _apply(d, PolicyResult("free", "name_change: allowed", "yes",
                                   "Name changes on a booking are allowed."))
            d.pms_patch = {"action": "add_note", "reservation_id": res.id,
                           "text": f"Name change to {new_name} approved by {{reviewer}}"}
        elif not new_name:
            _apply(d, PolicyResult("unmatched", "no_new_name", "ask_info", "No new name was stated."))
            d.missing = ["new name"]
        else:
            _apply(d, PolicyResult("not_allowed", "name_change: human", "team_check",
                                   "A name change is a decision for the team.", human=True))
        return _finish(d, policy, req, router_needs_person, email_text, hotel_languages,
                       confidence_threshold)

    if kind == "cancellation":
        pr = check_cancel(policy, res, days, first_night)
        _apply(d, pr)
        if pr.outcome in ("free", "fee"):
            d.pms_patch = {"action": "cancel_reservation", "manual": True, "reservation_id": res.id,
                           "text": f"Cancel booking {res.id} (a person does this in the PMS)"
                                   + (f"; fee {pr.fee:.2f} {res.currency}" if pr.fee else "")}
        return _finish(d, policy, req, router_needs_person, email_text, hotel_languages,
                       confidence_threshold)

    if kind in CHANGE_KINDS:
        return _change(d, policy, req, res, days, first_night, index, old_nights, room_types,
                       alt_cfg or {}, today, router_needs_person, email_text, hotel_languages,
                       confidence_threshold)

    d.outcome, d.stance, d.rule = "unmatched", "team_check", f"request_type_{kind}"
    d.policy_line = ("This is a reply in a thread this agent wrote."
                     if kind == "thread_reply" else "This request is not a change this agent handles.")
    reasons.append(f"request type {kind}")
    return _finish(d, policy, req, router_needs_person, email_text, hotel_languages,
                   confidence_threshold)


def _apply(d: Decision, pr: PolicyResult) -> None:
    d.outcome, d.stance, d.rule, d.policy_line, d.fee = pr.outcome, pr.stance, pr.rule, \
        pr.policy_line, pr.fee
    if pr.human:
        d.reasons.append(pr.policy_line)


def _change(d, policy, req, res, days, first_night, index, old_nights, room_types, alt_cfg, today,
            router_needs_person, email_text, hotel_languages, threshold) -> Decision:
    kind = d.request_type
    pr = check_change(policy, res, days, first_night)
    _apply(d, pr)
    done = lambda: _finish(d, policy, req, router_needs_person, email_text,  # noqa: E731
                           hotel_languages, threshold)
    if pr.outcome not in ("free", "fee"):
        return done()                          # policy first: no availability check on a no
    fallback = res.total / max(res.nights, 1)
    if kind == "room_change":
        want = str(req.get("new_room_type") or "").strip().lower()
        target = next((r for r in room_types if want and want in (r.id.lower(), r.name.lower())), None) \
            or next((r for r in room_types if want and want in r.name.lower()), None)
        if target is None:
            d.outcome, d.stance, d.rule, d.missing = "unmatched", "ask_info", "no_room_type", ["room type"]
            d.reasons.append(f"no room type matches '{want}'" if want else "no room type stated")
            d.fee = None
            return done()
        d.new_room_type_id, d.new_check_in, d.new_check_out = target.id, res.check_in, res.check_out
        if target.id == res.room_type_id:
            d.outcome, d.stance, d.rule = "unmatched", "ask_info", "same_room_type"
            d.reasons.append("the booking already has that room type")
            return done()
        if nights_free(index, target.id, old_nights, len(old_nights)):
            d.new_total = stay_total(index, target.id, old_nights, fallback)
            d.difference = round(d.new_total - res.total, 2)
            d.pms_patch = {"action": "update_reservation", "reservation_id": res.id,
                           "patch": {"room_type_id": target.id}}
        else:
            d.outcome, d.stance, d.rule = "no_availability", "options", "no_availability"
            d.alternatives, _ = _alternatives(index, res, res.check_in, res.check_out, [],
                                              [r for r in room_types if r.id != target.id],
                                              alt_cfg, today)
            d.fee = None
            d.policy_line += f" The {target.name} is not free on those nights."
        return done()

    # date_change
    new_in = str(req.get("new_check_in") or "")[:10]
    new_out = str(req.get("new_check_out") or "")[:10]
    if new_in and not new_out and parse_date(new_in):
        new_out = (parse_date(new_in) + timedelta(days=max(res.nights, 1))).isoformat()
    if new_out and not new_in:
        new_in = res.check_in
    new_nights = stay_nights(new_in, new_out)
    if not new_nights:
        d.outcome, d.stance, d.rule, d.missing = "unmatched", "ask_info", "no_new_dates", ["new dates"]
        d.reasons.append("no usable new dates in the email")
        d.fee = None
        return done()
    d.new_check_in, d.new_check_out = new_in, new_out
    added = [n for n in new_nights if n not in old_nights]
    if nights_free(index, res.room_type_id, added, len(new_nights)):
        d.new_total = stay_total(index, res.room_type_id, new_nights, fallback)
        d.difference = round(d.new_total - res.total, 2)
        d.pms_patch = {"action": "update_reservation", "reservation_id": res.id,
                       "patch": {"check_in": new_in, "check_out": new_out,
                                 "room_type_id": res.room_type_id}}
    else:
        d.outcome, d.stance, d.rule = "no_availability", "options", "no_availability"
        types, shifts = _alternatives(index, res, new_in, new_out, old_nights, room_types,
                                      alt_cfg, today)
        d.alternatives = types + shifts
        d.fee = None
        d.policy_line += " The new dates are not free in the same room type."
    return done()


def _finish(d: Decision, policy: dict, req: dict, router_needs_person: bool, email_text: str,
            hotel_languages: list[str] | None, threshold: float, ota_human: bool = False) -> Decision:
    """The gate (spec step 10): which items must be seen by a person first."""
    why = d.reasons
    human = d.outcome in ("not_allowed", "unmatched") or ota_human
    if d.difference is not None and d.difference < 0 and d.outcome in ("free", "fee"):
        human = True
        d.stance = "team_check"
        why.append("the new total is lower: any credit or refund is a decision for the team")
    if mentions_refund(email_text):
        human = True
        why.append("the email mentions a refund or compensation")
    if router_needs_person:
        human = True
        why.append("the router flagged this email for a person")
    conf = float(req.get("confidence") or 0)
    if conf < threshold:
        human = True
        why.append(f"extract confidence {conf:.2f} is under {threshold:.2f}")
    lang = str(req.get("language") or "")
    if hotel_languages and lang and lang not in hotel_languages:
        human = True
        why.append(f"guest wrote in {lang}, not in hotel.languages")
    d.needs_human = human
    return d
