"""数字守卫的回归测试：受保护片段不被改写，数字只按值比对。"""

from __future__ import annotations

import pytest

from kbqa import numbers as N


# ---------------------------------------------------------------- 保护片段
@pytest.mark.parametrize(
    "raw",
    [
        "14:00",
        "14:00-16:00",
        "2026-07-24",
        "2026/7/24",
        "2026年7月24日",
        "KB-001",
        "[KB-013]",
        "S02",
        "P06",
        "SKU-12",
    ],
)
def test_protected_fragments_survive_normalise(raw):
    """时间/日期/编号/门店商品码：过一遍数字格式化必须逐字不变。"""
    text = "口径 %s 见原文，金额 1,234.5 元。" % raw
    out = N.normalise(text, money={1234.5}, counts=set())
    assert raw in out
    assert "1234.50" in out  # 真正的金额照常统一


def test_time_range_is_not_rewritten():
    out = N.normalise("14:00-16:00 停业，净营业额 842 元", money={842.0}, counts=set())
    assert "14:00-16:00" in out
    assert "842.00" in out


def test_date_with_zero_padded_parts_is_not_rewritten():
    out = N.normalise("2026-07-24 当天净营业额 1717 元", money={1717.0}, counts=set())
    assert "2026-07-24" in out
    assert "1717.00" in out


def test_kb_ref_inside_sentence_is_not_rewritten():
    out = N.normalise("退款行计入净营业额（KB-001），退款 711 元", money={711.0}, counts=set())
    assert "KB-001" in out
    assert "711.00" in out


@pytest.mark.parametrize("raw", ["14:00", "14:00-16:00", "2026-07-24", "2026年7月24日", "KB-001", "S02", "P06"])
def test_protected_fragments_are_not_numbers(raw):
    """受保护片段不进数字令牌，避免 14:00 被拆成 14 和 0、KB-001 被读成 -1。"""
    assert N.tokens(raw) == []


def test_time_is_not_checked_as_number():
    assert N.unmatched("14:00 开始营业", {1.0}) == []
    assert N.unmatched("2026-07-24 营业", {1.0}) == []


def test_plain_numbers_are_still_checked():
    bad = N.unmatched("净营业额 999 元", {1.0})
    assert [token.value for token in bad] == [999.0]


# ---------------------------------------------------------------- 数值比对
def test_value_equality_not_substring():
    """150 里不能匹配出 50；1500 里不能匹配出 500。"""
    assert N.matches(50, {150.0}) is False
    assert N.matches(150, {150.0}) is True
    assert N.matches(500, {1500.0}) is False
    assert N.matches(1500, {1500.0}) is True


def test_thousands_separator_matches_by_value():
    assert [token.value for token in N.tokens("157,717.00 元")] == [157717.0]
    assert N.matches(157717.0, {157717.0}) is True
    assert N.matches(157717.00, {157717}) is True


def test_decimal_places_match_by_value():
    assert N.matches(36.8, {36.80}) is True
    assert N.matches(36.80, {36.8}) is True
    # 容差只为吸收两位小数四舍五入，不是「差不多就行」
    assert N.matches(36.9, {36.80}) is False


def test_derived_values_are_allowed_but_random_ones_are_not():
    allowed = N.allowed_values([{"result": {"net_revenue": 157717.0, "orders": 4286}}])
    assert N.matches(157717.0, allowed) is True
    assert N.matches(4286, allowed) is True
    assert N.matches(50, allowed) is False
