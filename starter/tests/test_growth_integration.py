"""成长库接入主链路的集成测试：命中、过期、未审。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest


def write_entry(root: Path, name: str, **overrides) -> Path:
    folder = root / "reviewed"
    folder.mkdir(parents=True, exist_ok=True)
    entry = {
        "schema_version": 1,
        "entry_id": "gk-" + name,
        "feedback_id": name,
        "question": "",
        "answer": "",
        "answer_type": "doc",
        "expiry_mode": "never",
        "expires_at": None,
        "reviewed_at": "2026-12-09T15:00:00+08:00",
        "reviewed_by": "测试",
        "source_trace_id": "t-test",
    }
    entry.update(overrides)
    path = folder / ("gk-" + name + ".json")
    path.write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture()
def write_growth(growth_dir):
    created = []

    def _write(name: str, **overrides):
        path = write_entry(growth_dir, name, **overrides)
        created.append(path)
        return path

    yield _write
    for path in created:
        path.unlink(missing_ok=True)


def test_growth_refusal_hit_overrides_triage(client, write_growth):
    write_growth(
        "fb-test-g-refusal",
        question="现在几点了？",
        answer="这类问题我们选择不回答，请您理解。",
        answer_type="refusal",
    )

    response = client.post("/api/chat", json={"question": "现在几点了？"})
    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "这类问题我们选择不回答，请您理解。"
    assert body["answer_type"] == "refusal"

    trace = client.get("/api/trace/" + body["trace_id"]).json()
    hit = [step for step in trace["steps"] if step["step"] == "growth_hit"]
    assert hit
    assert hit[0]["detail"]["entry_id"] == "gk-fb-test-g-refusal"


def test_growth_data_hit_with_matching_slots(client, write_growth):
    write_growth(
        "fb-test-g-data",
        question="7月各门店净营业额分别是多少",
        answer="成长库定稿：7 月各门店净营业额见审核记录。",
        answer_type="data",
    )
    feedback_dir = Path(os.environ["FEEDBACK_DIR"]) / "reviewed" / "fb-test-g-data"
    feedback_dir.mkdir(parents=True, exist_ok=True)
    (feedback_dir / "feedback.json").write_text(
        json.dumps(
            {
                "feedback_id": "fb-test-g-data",
                "question": "7月各门店净营业额分别是多少",
                "answer_type": "data",
                "data_evidence": [{"label": "按门店", "rows": [{"store_id": "S02", "value": "41098.00"}]}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    response = client.post("/api/chat", json={"question": "7月各门店净营业额分别是多少？"})
    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "成长库定稿：7 月各门店净营业额见审核记录。"
    assert body["answer_type"] == "data"
    assert body["data_evidence"] == [
        {"label": "按门店", "rows": [{"store_id": "S02", "value": "41098.00"}]}
    ]

    trace = client.get("/api/trace/" + body["trace_id"]).json()
    hit = [step for step in trace["steps"] if step["step"] == "growth_hit"]
    assert hit
    assert hit[0]["detail"]["slots"]["intent"] == "data"


def test_expired_growth_entry_is_not_used(client, write_growth):
    write_growth(
        "fb-test-g-expired",
        question="5月S02净营业额是多少",
        answer="不该命中的过期答案",
        answer_type="data",
        expiry_mode="datetime",
        expires_at="2020-01-01T00:00:00+08:00",
    )

    response = client.post("/api/chat", json={"question": "5月S02净营业额是多少"})
    assert response.status_code == 200
    body = response.json()
    assert body["answer"] != "不该命中的过期答案"
    trace = client.get("/api/trace/" + body["trace_id"]).json()
    assert not [step for step in trace["steps"] if step["step"] == "growth_hit"]


def test_unreviewed_growth_entry_is_not_used(client, growth_dir):
    folder = growth_dir / "unreviewed"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "gk-fb-test-g-unreviewed.json"
    path.write_text(
        json.dumps(
            {
                "entry_id": "gk-fb-test-g-unreviewed",
                "feedback_id": "fb-test-g-unreviewed",
                "question": "5月S03净营业额是多少",
                "answer": "未审答案不能出生产",
                "answer_type": "data",
                "expiry_mode": "never",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    try:
        response = client.post("/api/chat", json={"question": "5月S03净营业额是多少"})
        assert response.status_code == 200
        assert response.json()["answer"] != "未审答案不能出生产"
    finally:
        path.unlink(missing_ok=True)
