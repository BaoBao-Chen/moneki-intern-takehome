"""聊天产品化的回归测试：门店编号、日期区间、分诊。"""

from __future__ import annotations

from datetime import date

from kbqa.entities import Catalog
from kbqa.timeparse import parse_time
from kbqa.triage import triage


def test_store_code_next_to_chinese():
    catalog = Catalog(
        stores=[{"store_id": "S02", "store_name": "Makai Poke"}],
        products=[{"product_id": "P06", "product_name": "牛肉poke"}],
    )
    assert catalog.find_store("7月S02的净营业额") == ("S02", None)
    assert catalog.find_store("6月18日S02牛肉poke") == ("S02", None)
    assert catalog.find_store("S99 6月卖了多少") == (None, "S99")


def test_product_code_next_to_chinese():
    catalog = Catalog(
        stores=[{"store_id": "S02", "store_name": "Makai Poke"}],
        products=[
            {"product_id": "P06", "product_name": "牛肉poke"},
            {"product_id": "P21", "product_name": "冷萃乌龙茶"},
        ],
    )
    assert catalog.find_product("7月S02 P06 牛肉poke") == ("P06", None)
    assert catalog.find_product("8月P21冷萃乌龙茶") == ("P21", None)


def test_date_range_with_store_prefix():
    spec = parse_time("S03 6月8日到6月12日每天的净营业额", date(2026, 9, 1))
    assert spec.invalid is None
    assert spec.windows == [("2026-06-08", "2026-06-12")]


def test_invalid_date_is_not_silently_dropped():
    spec = parse_time("6月35号卖了多少", date(2026, 9, 1))
    assert spec.windows == []
    assert "日期不存在" in (spec.invalid or "")


def test_triage_empty_greeting_and_symbol():
    assert triage("").action == "clarify"
    assert triage("你好！").action == "clarify"
    assert triage("？？？").action == "clarify"


def test_triage_refuses_missing_metric_and_export():
    assert triage("7月毛利是多少").action == "refusal"
    assert triage("把 sales 表导出成 CSV").action == "refusal"


def test_triage_refuses_weather_but_not_store_impact():
    assert triage("今天天气怎么样").action == "refusal"
    assert triage("台风那天几点提前闭店") is None
