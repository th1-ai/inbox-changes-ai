"""The deterministic engine: booking match, policy first, availability, price, gate."""

from __future__ import annotations

import pytest

from changes_helpers import POLICY, decide, rates, res, TYPES  # noqa: F401
import policy_engine as pe


def test_match_order_reference_beats_email():
    a, b = res(rid="R1", ref="MH-1"), res(rid="R2", ref="MH-2", ci="2026-08-01", co="2026-08-03")
    d = decide({"reservation_ref": "mh-2"}, [a, b])
    assert d.reservation["id"] == "R2"


def test_two_stays_on_one_email_is_ambiguous():
    a, b = res(rid="R1", ref="MH-1"), res(rid="R2", ref="MH-2", ci="2026-08-01", co="2026-08-03")
    d = decide({}, [a, b])
    assert d.outcome == "unmatched" and d.needs_human
    assert d.candidates == ["R1", "R2"]
    assert "2 candidates" in d.reasons[0]
    assert d.missing == ["booking number"]


def test_match_on_last_name_and_arrival_when_email_differs():
    a = res(rid="R1", ref="MH-1", email="other@example.com", last="Okafor")
    d = decide({"guest_name": "Ada Okafor", "current_check_in": "2026-06-22",
                "new_check_in": "2026-06-23", "new_check_out": "2026-06-26"}, [a])
    assert d.reservation and d.reservation["id"] == "R1"


def test_free_window_boundary_in_hotel_timezone():
    r = res(ci="2026-06-22", co="2026-06-25")
    # 23:30 on 20 June in New York is already 21 June in UTC: local date wins.
    d = decide({"new_check_in": "2026-06-22", "new_check_out": "2026-06-26"}, [r],
               received="2026-06-20T23:30:00-04:00")
    assert d.days_before == 2 and d.outcome == "free"
    d = decide({"new_check_in": "2026-06-22", "new_check_out": "2026-06-26"}, [r],
               received="2026-06-21T08:00:00-04:00")
    assert d.days_before == 1 and d.outcome == "fee"
    assert d.fee == 200.0                      # first night at today's rate


def test_non_refundable_cannot_change_or_cancel():
    r = res(plan="non_refundable")
    for req in ({"request_type": "cancellation"},
                {"new_check_in": "2026-06-23", "new_check_out": "2026-06-26"}):
        d = decide(req, [r])
        assert d.outcome == "not_allowed" and d.needs_human and d.stance == "no"


def test_advance_purchase_flat_fee_inside_14_days_free_before():
    r = res(plan="advance_purchase", ci="2026-06-10", co="2026-06-12", total=400.0)
    d = decide({"new_check_in": "2026-06-11", "new_check_out": "2026-06-13"}, [r])
    assert d.outcome == "fee" and d.fee == 25.0
    r2 = res(plan="advance_purchase", ci="2026-07-20", co="2026-07-22", total=400.0)
    d2 = decide({"new_check_in": "2026-07-21", "new_check_out": "2026-07-23"}, [r2])
    assert d2.outcome == "free"
    d3 = decide({"request_type": "cancellation"}, [r2])
    assert d3.outcome == "not_allowed"          # never free to cancel


def test_ota_redirect_or_human_and_service_requests_stay_ours():
    r = res(source="Booking.com")
    assert decide({}, [r]).outcome == "redirect" and not decide({}, [r]).needs_human
    human = dict(POLICY, ota_bookings="human")
    d = decide({}, [r], policy=human)
    assert d.outcome == "redirect" and d.needs_human
    late = decide({"request_type": "late_checkout", "time_wanted": "12:00"}, [r])
    assert late.outcome == "free" and late.stance == "yes"


def test_availability_checks_only_the_added_nights():
    r = res(ci="2026-06-22", co="2026-06-25")
    rows = rates(sold_out={("std", "2026-06-23")})      # a night the booking already holds
    d = decide({"new_check_in": "2026-06-22", "new_check_out": "2026-06-26"}, [r], rows=rows)
    assert d.outcome == "free"
    rows = rates(sold_out={("std", "2026-06-25")})      # the added night
    d = decide({"new_check_in": "2026-06-22", "new_check_out": "2026-06-26"}, [r], rows=rows)
    assert d.outcome == "no_availability"


def test_price_difference_and_lower_total_goes_to_a_person():
    r = res(ci="2026-06-22", co="2026-06-25", total=600.0)
    d = decide({"new_check_in": "2026-06-22", "new_check_out": "2026-06-26"}, [r])
    assert d.new_total == 800.0 and d.difference == 200.0 and not d.needs_human
    shorter = decide({"new_check_in": "2026-06-22", "new_check_out": "2026-06-24"}, [r])
    assert shorter.difference == -200.0 and shorter.needs_human and shorter.stance == "team_check"


def test_no_availability_offers_other_room_type_and_two_shifted_stays():
    r = res(ci="2026-06-22", co="2026-06-25", rt="std")
    sold = {("std", f"2026-07-{d:02d}") for d in (10, 11)} | {("dlx", "2026-07-10")}
    d = decide({"new_check_in": "2026-07-09", "new_check_out": "2026-07-12"}, [r],
               rows=rates(sold_out=sold))
    kinds = [a["kind"] for a in d.alternatives]
    assert d.outcome == "no_availability" and d.pms_patch is None
    assert kinds.count("room_type") == 1 and d.alternatives[0]["room_type_id"] == "ste"
    shifts = [a for a in d.alternatives if a["kind"] == "shifted_stay"]
    assert 1 <= len(shifts) <= 2


def test_late_checkout_and_early_checkin_bands():
    r = res()
    out = {t: decide({"request_type": "late_checkout", "time_wanted": t}, [r])
           for t in ("11:30", "12:00", "13:00", "14:00", "15:30")}
    assert [out[t].outcome for t in out] == ["free", "free", "fee", "fee", "not_allowed"]
    assert out["13:00"].fee == 30.0 and out["15:30"].needs_human
    early = {t: decide({"request_type": "early_checkin", "time_wanted": t}, [r])
             for t in ("14:00", "11:00", "08:00")}
    assert [early[t].outcome for t in early] == ["free", "fee", "not_allowed"]
    assert decide({"request_type": "late_checkout"}, [r]).outcome == "unmatched"


def test_cancellation_is_never_an_applied_change():
    r = res()
    d = decide({"request_type": "cancellation"}, [r])
    assert d.outcome == "free" and d.pms_patch["manual"] is True
    assert d.pms_patch["action"] == "cancel_reservation"
    late = decide({"request_type": "cancellation"}, [r], received="2026-06-21T09:00:00-04:00")
    assert late.outcome == "fee" and late.fee == 200.0


def test_gate_rules_refund_router_language_and_confidence():
    r = res()
    assert decide({"request_type": "late_checkout", "time_wanted": "12:00"}, [r]).needs_human is False
    assert decide({"request_type": "late_checkout", "time_wanted": "12:00"}, [r],
                  email_text="please refund me").needs_human
    assert decide({"request_type": "late_checkout", "time_wanted": "12:00"}, [r], router=True).needs_human
    d = decide({"request_type": "late_checkout", "time_wanted": "12:00", "language": "fr"}, [r])
    assert d.needs_human and "not in hotel.languages" in " ".join(d.reasons)
    d = decide({"request_type": "late_checkout", "time_wanted": "12:00", "confidence": 0.5}, [r])
    assert d.needs_human


def test_room_change_and_name_change():
    r = res()
    d = decide({"request_type": "room_change", "new_room_type": "deluxe king"}, [r])
    assert d.outcome == "free" and d.new_room_type_id == "dlx" and d.difference == 183.0
    assert d.pms_patch["patch"] == {"room_type_id": "dlx"}
    assert decide({"request_type": "room_change", "new_room_type": "penthouse"}, [r]).outcome == "unmatched"
    n = decide({"request_type": "name_change", "new_guest_name": "B Guest"}, [r])
    assert n.outcome == "free" and n.pms_patch["action"] == "add_note"
    human = decide({"request_type": "name_change", "new_guest_name": "B"}, [r],
                   policy=dict(POLICY, name_change="human"))
    assert human.needs_human


def test_unknown_rate_plan_goes_to_a_person():
    d = decide({"new_check_in": "2026-06-23", "new_check_out": "2026-06-26"}, [res(plan="corporate")])
    assert d.outcome == "not_allowed" and d.needs_human and "no rule" in d.policy_line


@pytest.mark.parametrize("cur,expected", [("USD", "$1,245.00"), ("GBP", "£1,245.00"),
                                          ("NOK", "NOK 1,245.00")])
def test_money_uses_the_hotel_currency(cur, expected):
    assert pe.money(1245, cur) == expected


def test_amount_check_finds_amounts_the_engine_did_not_compute():
    assert pe.unexpected_amounts("The total is $607.00 and the fee is $30.00.", {607.0, 30.0}) == []
    assert pe.unexpected_amounts("We can do it for $500.", {607.0}) == [500.0]
    assert pe.unexpected_amounts("Dates 24 to 27 June, check-out 13:00", set()) == []
