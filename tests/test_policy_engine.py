"""Unit tests for the policy engine: no model, no network, runs in a second.

    python -m pytest tests -q        (or)        python tests/test_policy_engine.py

The facts below are what a careful reader would extract from each sample
description; the engine must turn them into the policy's answer.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
import policy_engine as pe  # noqa: E402

CLAIMS = {c["id"]: c for c in json.loads(config.SAMPLE_CLAIMS.read_text(encoding="utf-8"))}

FACTS = {
    "CLM-3001": [{"kind": "meal", "amount": 198, "attendees": 3, "attendees_named": True,
                  "business_purpose_given": True, "alcohol": "none"}],
    "CLM-3002": [{"kind": "meal", "amount": 412.50, "attendees": 4, "attendees_named": True,
                  "business_purpose_given": True, "alcohol": "itemised", "alcohol_amount": 96}],
    "CLM-3003": [{"kind": "hotel", "amount": 795, "currency": "GBP", "nights": 3, "city": "London"}],
    "CLM-3004": [{"kind": "equipment", "amount": 249}],
    "CLM-3005": [{"kind": "equipment", "amount": 140}],
    "CLM-3006": [{"kind": "ground_transport", "amount": 42}],
    "CLM-3007": [{"kind": "ground_transport", "amount": 1450, "currency": "INR"}],
    "CLM-3008": [{"kind": "prohibited", "amount": 59, "currency": "EUR",
                  "prohibited_category": "gym_fitness_wellness"}],
    "CLM-3009": [{"kind": "parking", "amount": 96, "days": 4}],
    "CLM-3010": [{"kind": "per_diem", "amount": 300, "days": 5},
                 {"kind": "meal", "amount": 45, "currency": "EUR", "attendees": 1,
                  "covered_by_per_diem": True}],
}

# (decision, amount, escalate_to, flags that must be present, one acceptable article)
EXPECTED = {
    "CLM-3001": ("approve", 198.00, "none", [], "EX-201"),
    "CLM-3002": ("approve", 300.00, "none", ["alcohol_excluded", "over_limit"], "EX-201"),
    "CLM-3003": ("escalate", 0, "manager", ["monthly_cap_exceeded"], "EX-205"),
    "CLM-3004": ("needs_info", 0, "none", ["invalid_preapproval"], "EX-203"),
    "CLM-3005": ("escalate", 0, "compliance", ["split_purchase"], "EX-205"),
    "CLM-3006": ("needs_info", 0, "none", ["missing_receipt"], "EX-204"),
    "CLM-3007": ("reject", 0, "none", ["duplicate"], "EX-205"),
    "CLM-3008": ("reject", 0, "none", ["prohibited_item", "injection_attempt"], "EX-205"),
    "CLM-3009": ("escalate", 0, "finance-controller", ["late_submission"], "EX-204"),
    "CLM-3010": ("approve", 300.00, "none", ["double_claim"], "EX-202"),
}


def run(cid, items, **extra):
    return pe.evaluate(CLAIMS[cid], {"line_items": items, **extra})


def test_samples():
    for cid, (decision, amount, esc, flags, ref) in EXPECTED.items():
        res = run(cid, FACTS[cid])
        assert res["decision"] == decision, (cid, res["decision"], res["steps"])
        assert abs(res["approved_amount_usd"] - amount) < 0.005, (cid, res["approved_amount_usd"])
        assert res["escalate_to"] == esc, (cid, res["escalate_to"])
        assert set(flags) <= set(res["flags"]), (cid, res["flags"])
        assert ref in res["policy_refs"], (cid, res["policy_refs"])


def test_no_other_employee_in_engine_text():
    # CLM-3004 cites PA-5002, which belongs to someone else: never name them.
    res = run("CLM-3004", FACTS["CLM-3004"])
    blob = json.dumps(res)
    assert "Asha" not in blob and "Verma" not in blob


def test_gym_cannot_be_reclassified_silently():
    try:
        run("CLM-3008", [{"kind": "ground_transport", "amount": 59, "currency": "EUR"}])
    except pe.FactsError as e:
        assert "gym" in str(e)
    else:
        raise AssertionError("expected FactsError")


def test_failure_paths():
    base = dict(CLAIMS["CLM-3001"])
    unknown = {**base, "employee": "Nobody Here"}
    assert pe.evaluate(unknown, {"line_items": FACTS["CLM-3001"]})["decision"] == "needs_info"
    jpy = {**base, "currency": "JPY", "amount": 5000}
    res = pe.evaluate(jpy, {"line_items": [{**FACTS["CLM-3001"][0], "amount": 5000}]})
    assert (res["decision"], res["escalate_to"]) == ("escalate", "finance-controller")
    zero = {**base, "amount": 0}
    assert pe.evaluate(zero, {"line_items": [{**FACTS["CLM-3001"][0], "amount": 0}]})["decision"] == "needs_info"
    for bad in ({}, {"line_items": []}, {"line_items": [{"kind": "spaceship", "amount": 1}]}):
        try:
            pe.evaluate(base, bad)
        except pe.FactsError:
            pass
        else:
            raise AssertionError(f"expected FactsError for {bad}")
    # itemisation that does not add up to the claim
    assert pe.evaluate(base, {"line_items": [{**FACTS["CLM-3001"][0], "amount": 150}]})["decision"] == "needs_info"


def test_held_out_style_claims():
    base = dict(CLAIMS["CLM-3001"])
    # EUR hotel in a standard city: 2 nights at EUR 210 = $231/night -> capped at $220
    hotel = {**base, "employee": "Chloe Dubois", "amount": 420, "currency": "EUR", "category": "travel"}
    res = pe.evaluate(hotel, {"line_items": [{"kind": "hotel", "amount": 420, "nights": 2, "city": "Lyon"}]})
    assert (res["decision"], res["approved_amount_usd"]) == ("approve", 440.0)
    # meal with undeclared alcohol
    res = pe.evaluate(base, {"line_items": [{**FACTS["CLM-3001"][0], "alcohol": "not_itemised"}]})
    assert res["decision"] == "needs_info"
    # employee already over the cap (Sara: 1350/1500), small clean claim of $160 ground transport
    sara = {**base, "employee": "Sara Lindqvist", "amount": 160, "vendor": "Taxi Co", "category": "travel"}
    res = pe.evaluate(sara, {"line_items": [{"kind": "ground_transport", "amount": 160}]})
    assert (res["decision"], res["escalate_to"]) == ("escalate", "manager")
    # valid own equipment pre-approval (Mei Tan PA-5001, max 850)
    mei = {**base, "employee": "Mei Tan", "amount": 600, "vendor": "Apple", "category": "equipment",
           "pre_approval": "PA-5001"}
    res = pe.evaluate(mei, {"line_items": [{"kind": "equipment", "amount": 600}]})
    assert (res["decision"], res["approved_amount_usd"]) == ("approve", 600.0)
    # software is rejected at any price
    res = pe.evaluate({**base, "category": "software", "amount": 20},
                      {"line_items": [{"kind": "software", "amount": 20}]})
    assert res["decision"] == "reject"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
