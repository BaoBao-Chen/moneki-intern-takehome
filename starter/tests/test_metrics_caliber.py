# -*- coding: utf-8 -*-
"""指标口径数值断言。

期望值由独立参考实现（`caliber_reference.py`）从原始 `data/pos.db` 按
KB-001 v3 §2/§3/§4 现算，不在断言里写死金标常量；换库 rebuild 后这些测试依然成立。
"""

from __future__ import annotations

import pytest

import caliber_reference as ref


def _assert_summary(actual: dict, expected: dict) -> None:
    assert actual["orders"] == expected["orders"]
    assert actual["qty"] == expected["qty"]
    assert abs(actual["net_revenue"] - expected["net_revenue"]) <= 0.01
    assert abs(actual["refund_amount"] - expected["refund_amount"]) <= 0.01
    if expected["aov"] is None:
        assert actual["aov"] is None
    else:
        assert abs(actual["aov"] - expected["aov"]) <= 0.01


SUMMARY_CASES = [
    ("2026-06-01", "2026-06-30", None, None),
    ("2026-07-01", "2026-07-31", "S02", None),
    ("2026-08-01", "2026-08-31", None, "P21"),
    ("2026-06-18", "2026-06-18", "S02", "P06"),
]


@pytest.mark.parametrize("start,end,store,product", SUMMARY_CASES)
def test_summary_matches_reference(client, clean_rows, start, end, store, product):
    resp = client.get(
        "/api/metrics/summary",
        params={"start": start, "end": end, "store_id": store, "product_id": product},
    )
    assert resp.status_code == 200
    expected = ref.summary_from_rows(clean_rows, start, end, store, product)
    _assert_summary(resp.json(), expected)


def test_daily_matches_reference_and_closes_to_summary(client, clean_rows):
    start, end = "2026-06-01", "2026-06-30"
    resp = client.get("/api/metrics/daily", params={"start": start, "end": end})
    assert resp.status_code == 200
    days = resp.json()["days"]
    expected_days = ref.daily_from_rows(clean_rows, start, end)["days"]

    assert [d["date"] for d in days] == [d["date"] for d in expected_days]
    for got, exp in zip(days, expected_days):
        assert got["orders"] == exp["orders"]
        assert abs(got["net_revenue"] - exp["net_revenue"]) <= 0.01
        if exp["aov"] is None:
            assert got["aov"] is None
        else:
            assert abs(got["aov"] - exp["aov"]) <= 0.01

    # 同一区间：daily 各日净额之和必须与 summary 净额闭合。
    summary = client.get(
        "/api/metrics/summary", params={"start": start, "end": end}
    ).json()
    daily_sum = round(sum(d["net_revenue"] for d in days), 2)
    assert abs(daily_sum - summary["net_revenue"]) <= 0.01


def test_empty_range_returns_zero_and_null_aov(client):
    resp = client.get(
        "/api/metrics/summary", params={"start": "2026-09-01", "end": "2026-09-30"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["net_revenue"] == 0
    assert body["refund_amount"] == 0
    assert body["orders"] == 0
    assert body["qty"] == 0
    assert body["aov"] is None

    daily = client.get(
        "/api/metrics/daily", params={"start": "2026-09-01", "end": "2026-09-30"}
    ).json()
    assert daily["days"], "空区间也要补齐每一天"
    assert all(
        d["net_revenue"] == 0 and d["orders"] == 0 and d["aov"] is None
        for d in daily["days"]
    )


def test_gold_constant_guarded_by_dataset_fingerprint(clean_rows):
    """极小的金标记账测试：仅当源库指纹与本数据集一致时才比对常量，否则 skip。"""
    fp = ref.dataset_fingerprint()
    if fp["sales_rows"] != 18506 or fp["amount_sum"] != "643311.0":
        pytest.skip("数据集已替换，金标常量断言不适用")
    expected = ref.summary_from_rows(clean_rows, "2026-06-01", "2026-06-30")
    assert expected["net_revenue"] == 157717.0
    assert expected["refund_amount"] == 711.0
    assert expected["orders"] == 4286
    assert expected["aov"] == 36.80
    assert expected["qty"] == 6572
