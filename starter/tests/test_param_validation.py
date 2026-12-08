# -*- coding: utf-8 -*-
"""脏参数与边界入参：不得 500，按契约返回 400/422 或空结果。"""

from __future__ import annotations


def test_invalid_date_returns_400(client):
    resp = client.get(
        "/api/metrics/summary", params={"start": "2026/06/01", "end": "2026-06-30"}
    )
    assert resp.status_code == 400


def test_reversed_range_does_not_500(client):
    resp = client.get(
        "/api/metrics/summary", params={"start": "2026-06-30", "end": "2026-06-01"}
    )
    assert resp.status_code != 500


def test_missing_required_param_returns_422(client):
    resp = client.get("/api/metrics/summary", params={"start": "2026-06-01"})
    assert resp.status_code == 422


def test_retrieve_rejects_non_positive_top_k(client):
    zero = client.post("/api/retrieve", json={"query": "退款", "top_k": 0})
    assert zero.status_code == 422
    negative = client.post("/api/retrieve", json={"query": "退款", "top_k": -3})
    assert negative.status_code == 422


def test_retrieve_huge_top_k_does_not_500(client):
    resp = client.post("/api/retrieve", json={"query": "退款", "top_k": 1000})
    assert resp.status_code == 200
    assert isinstance(resp.json()["results"], list)
