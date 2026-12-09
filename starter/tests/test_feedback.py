"""反馈接口：落盘、trace 关联、幂等、缺 trace 时的降级。"""

from __future__ import annotations

import json
import os
from pathlib import Path


def _feedback_root() -> Path:
    return Path(os.environ["FEEDBACK_DIR"])


def _chat(client, question: str = "7月S02的净营业额是多少") -> dict:
    response = client.post("/api/chat", json={"session_id": "feedback-test", "question": question})
    assert response.status_code == 200
    return response.json()


def test_feedback_saved_under_unreviewed(client):
    chat = _chat(client)
    response = client.post(
        "/api/feedback",
        json={
            "trace_id": chat["trace_id"],
            "session_id": "feedback-test",
            "message": "这个数字和我在收银台看到的不一样",
            "client_request_id": "req-normal-1",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "unreviewed"
    assert body["trace_available"] is True
    assert body["created"] is True

    folder = _feedback_root() / "unreviewed" / body["feedback_id"]
    assert folder.is_dir()
    record = json.loads((folder / "feedback.json").read_text(encoding="utf-8"))
    assert record["trace_id"] == chat["trace_id"]
    assert record["question"] == "7月S02的净营业额是多少"
    assert record["answer"] == chat["answer"]
    assert record["answer_type"] == chat["answer_type"]
    assert record["feedback"] == "这个数字和我在收银台看到的不一样"
    assert "status" not in record

    trace = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
    assert trace["trace_id"] == chat["trace_id"]
    assert trace["steps"][-1]["step"] == "response"


def test_feedback_allows_empty_message_when_trace_exists(client):
    chat = _chat(client, "6月净营业额是多少")
    response = client.post(
        "/api/feedback",
        json={"trace_id": chat["trace_id"], "message": ""},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "unreviewed"
    folder = _feedback_root() / "unreviewed" / body["feedback_id"]
    record = json.loads((folder / "feedback.json").read_text(encoding="utf-8"))
    assert record["feedback"] == ""


def test_feedback_rejects_empty_request(client):
    response = client.post("/api/feedback", json={})
    assert response.status_code == 400
    assert "trace_id" in response.json()["error"]


def test_feedback_is_idempotent_for_same_request_id(client):
    chat = _chat(client, "8月1日到8月7日每天的净营业额")
    payload = {
        "trace_id": chat["trace_id"],
        "message": "表格里少了一天",
        "client_request_id": "req-same-1",
    }
    before = {path.name for path in (_feedback_root() / "unreviewed").glob("fb-*")}
    first = client.post("/api/feedback", json=payload)
    second = client.post("/api/feedback", json=payload)
    after = {path.name for path in (_feedback_root() / "unreviewed").glob("fb-*")}
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["feedback_id"] == second.json()["feedback_id"]
    assert first.json()["created"] is True
    assert second.json()["created"] is False
    assert len(after - before) == 1


def test_feedback_survives_missing_trace(client):
    response = client.post(
        "/api/feedback",
        json={
            "trace_id": "t-20260901-9999",
            "message": "这条 trace 已经不在内存里了",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "unreviewed"
    assert body["trace_available"] is False
    folder = _feedback_root() / "unreviewed" / body["feedback_id"]
    record = json.loads((folder / "feedback.json").read_text(encoding="utf-8"))
    assert record["trace_available"] is False
    assert record["question"] is None
    trace = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
    assert trace["available"] is False


def test_feedback_limit(client):
    response = client.post(
        "/api/feedback",
        json={"trace_id": "t-20260901-9999", "message": "x" * 4001},
    )
    assert response.status_code == 400
    assert "不能超过" in response.json()["error"]


def test_ui_has_feedback_entry(client):
    response = client.get("/ui")
    assert response.status_code == 200
    assert "data-feedback" in response.text
