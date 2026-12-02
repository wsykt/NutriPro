# -*- coding: utf-8 -*-
from nutrition.calorie_fallback import lookup_calorie
from nutrition.portion_policy import portion_policy_snapshot, resolve_portion


def test_gram_requires_user_weight_and_no_default():
    r = resolve_portion("g", None)
    assert not r.available and r.reason == "weight_missing" and r.needs_user_input
    ok = resolve_portion("克", 120)
    assert ok.available and ok.grams == 120 and ok.weight_source == "stated"


def test_cup_spoon_slice_never_use_global_default():
    for unit in ("杯", "勺", "片", "碗"):
        r = resolve_portion(unit, 1)
        assert not r.available
        assert r.reason == "no_registered_default"
        assert r.needs_user_input
    with_default = resolve_portion("杯", 1, food_default_grams=240)
    assert with_default.available and with_default.grams == 240
    assert with_default.weight_source == "food_default"


def test_unregistered_unit_requires_weight():
    r = resolve_portion("把", 1)
    assert not r.available and r.reason == "unregistered_unit"


def test_policy_snapshot_has_no_slice_fallback():
    snap = portion_policy_snapshot()
    assert "片" in snap["non_scalar_units"]
    assert any("禁止全局" in x for x in snap["rules"])


def _foods():
    return [
        {"food_id": 504, "food_name": "西瓜", "calorie": 30.6,
         "basis_review_status": "confirmed", "food_state": "raw"},
        {"food_id": 505, "food_name": "西瓜子", "calorie": 577,
         "basis_review_status": "confirmed", "food_state": "raw"},
        {"food_id": 897, "food_name": "番茄", "calorie": 20.6,
         "basis_review_status": "confirmed", "food_state": "raw"},
        {"food_id": 360, "food_name": "西红柿", "calorie": 14,
         "basis_review_status": "pending", "food_state": "raw"},
        {"food_id": 900, "food_name": "番茄", "calorie": 20.6,
         "basis_review_status": "confirmed", "food_state": "cooked"},
    ]


def test_watermelon_seed_does_not_match_watermelon_by_substring():
    r = lookup_calorie("西瓜子", _foods())
    assert r.available and r.kcal_per_100g == 577


def test_pending_and_unknown_do_not_show_number():
    pending = lookup_calorie("西红柿", _foods())
    assert not pending.available and pending.reason == "basis_pending"
    unknown = lookup_calorie("西瓜子仁", _foods())
    assert not unknown.available and unknown.reason == "not_found"


def test_state_must_match_raw_or_cooked():
    raw = lookup_calorie("番茄", _foods(), state="raw")
    assert raw.available and raw.matched_food_id == 897
    cooked = lookup_calorie("番茄", _foods(), state="cooked")
    assert cooked.available and cooked.matched_food_id == 900
    mismatch = lookup_calorie("西瓜", _foods(), state="cooked")
    assert not mismatch.available and mismatch.reason == "state_mismatch"


def test_ambiguous_same_name_different_values_is_blocked():
    rows = [
        {"food_name": "豆浆", "calorie": 16, "basis_review_status": "confirmed"},
        {"food_name": "豆浆", "calorie": 31, "basis_review_status": "confirmed"},
    ]
    r = lookup_calorie("豆浆", rows)
    assert not r.available and r.reason == "ambiguous"
