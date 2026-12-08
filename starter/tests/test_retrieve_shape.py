# -*- coding: utf-8 -*-
"""/api/retrieve 返回结构保护：字段齐备、按 score 降序、条数不超过 top_k。"""

from __future__ import annotations


def test_retrieve_shape_and_score_order(client):
    resp = client.post("/api/retrieve", json={"query": "退款政策", "top_k": 5})
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert len(results) <= 5

    scores = [item["score"] for item in results]
    assert scores == sorted(scores, reverse=True)

    for item in results:
        assert item["doc_id"]
        assert item["chunk_id"]
        assert item["text"]
        assert isinstance(item["score"], (int, float))


def test_retrieve_single_result_shape(client):
    resp = client.post("/api/retrieve", json={"query": "会员充值", "top_k": 1})
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert len(results) <= 1
