"""M4 mock-data tests: units and packs the supplied workbook does not contain."""

import json
from decimal import Decimal

from app.catalogue.packs import parse_pack_size
from app.catalogue.schemas import ProductInfo
from app.units.interpret import interpret_order_line
from app.units.parsing import NUMERALS_PATH, load_numerals, parse_quantity_phrase
from app.units.resolver import resolve_quantity
from app.units.schemas import ClarificationReason as R


def _product(sku_id, name, pack_size, selling_unit, moq=1, category="Edible oil"):
    pack = parse_pack_size(pack_size)
    return ProductInfo(
        sku_id=sku_id,
        brand="Saffola",
        product_name=name,
        pack_size=pack_size,
        category=category,
        mrp_inr=Decimal("100"),
        distributor_billing_price_inr=Decimal("80"),
        selling_unit=selling_unit,
        moq_units=moq,
        pack_base_quantity=pack.base_quantity,
        pack_dimension=pack.dimension,
    )


def test_mass_measure_packs_convert_like_litres():
    rice_bran = _product("P901", "Saffola Rice Bran", "2 kg", "2-kg pack", category="Foods")
    assert resolve_quantity(rice_bran, "10 kg").canonical_quantity == 5
    assert resolve_quantity(rice_bran, "5 kg").reason_code == R.MEASURE_NOT_DIVISIBLE
    assert resolve_quantity(rice_bran, "4000 g").canonical_quantity == 2


def test_minimum_order_quantity_is_enforced():
    case_pack = _product("P902", "Saffola Tasty", "1 litre", "1-litre pack", moq=6)
    below = resolve_quantity(case_pack, "4")
    assert below.reason_code == R.BELOW_MOQ
    assert below.detail["moq_units"] == 6
    assert resolve_quantity(case_pack, "6").canonical_quantity == 6


def test_sibling_packs_without_a_unit_size_pack():
    """2 L and 5 L packs: '10 litre' fits both (ask); '4 litre' fits only 2 L."""
    two = _product("P903", "Saffola Total", "2 litre", "2-litre pack")
    five = _product("P904", "Saffola Total", "5 litre", "5-litre pack")
    both = interpret_order_line([two, five], "10 litre Saffola Total")
    assert both.reason_code == R.VOLUME_PACK_AMBIGUOUS
    only_two = interpret_order_line([two, five], "4 litre Saffola Total")
    assert (only_two.sku_id, only_two.canonical_quantity) == ("P903", 2)


def test_a_new_language_is_added_as_data(tmp_path):
    """Numbers for another language need only a lexicon file, no code change."""
    raw = json.loads(NUMERALS_PATH.read_text(encoding="utf-8"))
    raw["numbers"].update({"pathu": 10, "anju": 5})  # Tamil (romanised)
    path = tmp_path / "numerals.json"
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    tamil = load_numerals.__wrapped__(path)
    assert [g.value for g in parse_quantity_phrase("pathu piece", tamil).groups] == [10]
