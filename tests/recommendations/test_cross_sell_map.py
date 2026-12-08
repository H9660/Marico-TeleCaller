"""The cross-sell mapping must cover the workbook and point at the right catalogue SKUs."""

import re

import pytest

from app.ingestion.workbook import read_workbook
from app.recommendations.cross_sell import (
    BasketRule,
    CrossSellRule,
    OpportunityType,
    load_cross_sell_map,
)

from ..ingestion.conftest import WORKBOOK_PATH


@pytest.fixture(scope="module")
def products():
    return {p["sku_id"]: p for p in read_workbook(WORKBOOK_PATH).products}


@pytest.fixture(scope="module")
def mapping():
    return load_cross_sell_map()


def test_every_workbook_value_is_mapped(mapping):
    values = {p["cross_sell_opportunity"] for p in read_workbook(WORKBOOK_PATH).preferences}
    assert values == set(mapping.opportunities)


def test_all_mapped_skus_exist(mapping, products):
    assert mapping.all_sku_ids() <= set(products)


def test_parachute_trade_up_is_200ml_to_500ml(mapping, products):
    rule = mapping.opportunities["Parachute 200 ml to 500 ml trade-up"]
    assert rule.type == OpportunityType.UPSELL
    (source,), (target,) = rule.from_sku_ids, rule.sku_ids
    assert products[source]["product_name"] == products[target]["product_name"]
    assert (products[source]["pack_size"], products[target]["pack_size"]) == ("200 ml", "500 ml")


@pytest.mark.parametrize(
    ("opportunity", "product_names"),
    [
        ("Saffola Gold replenishment", {"Saffola Gold"}),
        ("Saffola Oats cross-sell", {"Saffola Oats"}),
    ],
)
def test_named_product_opportunities(mapping, products, opportunity, product_names):
    rule = mapping.opportunities[opportunity]
    assert {products[s]["product_name"] for s in rule.sku_ids} == product_names


def test_personal_care_cross_sell_is_livon_and_set_wet(mapping, products):
    rule = mapping.opportunities["Livon / Set Wet personal care cross-sell"]
    assert {products[s]["brand"] for s in rule.sku_ids} == {"Livon", "Set Wet"}


def test_no_clear_opportunity_maps_to_nothing(mapping):
    assert mapping.opportunities["No clear opportunity"].type == OpportunityType.NONE
    assert mapping.opportunities["No clear opportunity"].sku_ids == []


@pytest.mark.parametrize(
    "rule",
    [
        {"type": "NONE", "sku_ids": ["P001"]},
        {"type": "CROSS_SELL", "sku_ids": []},
        {"type": "UPSELL", "sku_ids": ["P001"]},
    ],
)
def test_inconsistent_rules_are_rejected(rule):
    with pytest.raises(ValueError):
        CrossSellRule.model_validate(rule)


# --- basket rules and substitutes ---------------------------------------------------------

_PACK = re.compile(r"^(\d+(?:\.\d+)?)\s*(ml|litre|g|kg)$")
_TO_BASE = {"ml": 1, "litre": 1000, "g": 1, "kg": 1000}


def _pack_base_quantity(pack_size: str) -> float:
    """'500 ml' -> 500, '1 litre' -> 1000, '1 kg' -> 1000 (ml or g)."""
    number, unit = _PACK.match(pack_size.strip().lower()).groups()
    return float(number) * _TO_BASE[unit]


def test_upsell_basket_rules_are_same_product_in_a_bigger_pack(mapping, products):
    upsells = [r for r in mapping.basket_rules if r.type == OpportunityType.UPSELL]
    assert upsells
    for rule in upsells:
        for source in rule.trigger_sku_ids:
            for target in rule.sku_ids:
                assert products[source]["product_name"] == products[target]["product_name"], rule.id
                assert _pack_base_quantity(products[target]["pack_size"]) > _pack_base_quantity(
                    products[source]["pack_size"]
                ), rule.id


def test_cross_sell_basket_rules_suggest_a_different_product(mapping, products):
    for rule in mapping.basket_rules:
        if rule.type != OpportunityType.CROSS_SELL:
            continue
        trigger_names = {products[s]["product_name"] for s in rule.trigger_sku_ids}
        suggested_names = {products[s]["product_name"] for s in rule.sku_ids}
        assert not trigger_names & suggested_names, f"{rule.id} is a pack change, not a cross-sell"


def test_basket_rules_have_speakable_reasons(mapping):
    for rule in mapping.basket_rules:
        assert 10 <= len(rule.reason) <= 140, rule.id


def test_eligible_segments_exist_in_workbook(mapping):
    segments = {r["retailer_segment"] for r in read_workbook(WORKBOOK_PATH).retailers}
    for rule in mapping.basket_rules:
        assert set(rule.eligible_segments) <= segments, rule.id


def test_segment_filter(mapping):
    trade_up = next(r for r in mapping.basket_rules if r.id == "SAFFOLA_GOLD_1L_TO_5L")
    assert trade_up.applies_to_segment("High")
    assert not trade_up.applies_to_segment("Low")
    any_segment = next(r for r in mapping.basket_rules if r.id == "OATS_BREAKFAST_TOPPINGS")
    assert any_segment.applies_to_segment("Rural / Semi-urban")


def test_substitutes_share_a_category_and_differ_in_product(mapping, products):
    for group in mapping.substitutes:
        assert len({products[s]["category"] for s in group.sku_ids}) == 1, group.id
        assert len({products[s]["product_name"] for s in group.sku_ids}) == len(group.sku_ids)


def test_substitutes_for_lookup(mapping):
    assert mapping.substitutes_for("P002") == ["P017"]
    assert mapping.substitutes_for("P017") == ["P002"]
    assert mapping.substitutes_for("P020") == []


def test_basket_rule_cannot_suggest_its_trigger():
    with pytest.raises(ValueError, match="suggests its own trigger"):
        BasketRule.model_validate(
            {
                "id": "X",
                "type": "CROSS_SELL",
                "trigger_sku_ids": ["P001"],
                "sku_ids": ["P001"],
                "reason": "self",
            }
        )


def test_basket_rule_type_is_cross_sell_or_upsell():
    with pytest.raises(ValueError):
        BasketRule.model_validate(
            {
                "id": "X",
                "type": "REPLENISHMENT",
                "trigger_sku_ids": ["P001"],
                "sku_ids": ["P002"],
                "reason": "not a basket rule",
            }
        )
