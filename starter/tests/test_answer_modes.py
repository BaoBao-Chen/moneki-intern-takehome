"""降级语义的回归：无 Key、解释层超时都必须显式 degraded，不许静默回模板。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from kbqa.config import PROJECT_DIR, Settings
from kbqa.layered import ExplanationLayer
from kbqa.llm import LLMError
from kbqa.planner import Plan
from kbqa.route import route
from kbqa.schemas import Answer
from kbqa.service import Service


def _settings(var_dir: Path, **overrides) -> Settings:
    base = dict(
        data_dir=PROJECT_DIR.parent / "data",
        kb_dir=PROJECT_DIR.parent / "knowledge_base",
        var_dir=var_dir,
        today=date(2026, 9, 1),
        llm_base_url="",
        llm_api_key="",
        llm_model="",
        llm_timeout=120,
        chat_budget=150,
    )
    base.update(overrides)
    return Settings(**base)


@pytest.fixture(scope="module")
def no_key_service(tmp_path_factory):
    return Service(_settings(tmp_path_factory.mktemp("no-key-var")))


def test_no_key_marks_degraded_without_explicit_mock_mode(no_key_service):
    """没配 Key 自动落 mock 时，必须显式标注，而不是悄悄回模板。"""
    response = no_key_service.chat("degrade-no-key", "6月净营业额是多少")
    assert response["degraded"] is True
    assert "Key" in response["degrade_reason"]
    assert response["answer_type"] == "data"


def test_explicit_mock_mode_stays_clean(tmp_path_factory):
    """显式 ANSWER_MODE=mock 是有意的基线，不该被标成降级。"""
    service = Service(
        _settings(tmp_path_factory.mktemp("explicit-mock"), answer_mode="mock")
    )
    response = service.chat("degrade-explicit-mock", "6月净营业额是多少")
    assert response["degraded"] is False


class _TimeoutClient:
    """假装模型 8 秒没回：只测降级语义，不真的等。"""

    def __init__(self) -> None:
        self.calls = 0

    def chat(self, messages, tools=None, timeout=None, on_call=None):
        self.calls += 1
        assert timeout is not None and timeout <= 8.0 + 1e-6
        raise LLMError("timeout", "等待模型响应超时")


class _Trace:
    def __init__(self) -> None:
        self.steps = []

    def step(self, name, payload=None, started=None):
        self.steps.append(name)

    def llm(self, record):
        pass

    def error(self, where, exc):
        self.steps.append("error:" + where)


def test_explanation_timeout_returns_fact_card_and_degrades():
    plan = Plan(question="6月净营业额是多少", standalone="6月净营业额是多少", search_query="6月净营业额是多少")
    fast = Answer(
        answer="2026 年 6 月（全部门店）：净营业额 157717.00 元。",
        answer_type="data",
        data_evidence=[{"tool": "query_metrics", "result": {"net_revenue": 157717.0}}],
    )
    trace = _Trace()
    client = _TimeoutClient()
    layer = ExplanationLayer(client, None, "2026-09-01", {"start": "2026-05-01", "end": "2026-08-31"}, deadline=8.0)

    result = layer.explain(plan, fast, trace)

    assert client.calls == 1, "超时只许调一次，不重试"
    assert result.degraded is True
    assert "8.0s" in result.degrade_reason or "8" in result.degrade_reason
    assert result.answer.startswith("2026 年 6 月（全部门店）：净营业额 157717.00 元")
    assert "explanation_timeout" in trace.steps


def test_route_confidence_gates_live_engine():
    """简单 hybrid 置信足够、不该交给 live；低置信 doc 才交给 live。"""
    simple = Plan(
        question="今年618牛肉poke卖多少钱",
        standalone="今年618牛肉poke卖多少钱",
        search_query="618 牛肉poke 活动价",
        intent="hybrid",
        kind="price",
        slots={"metric_explicit": True, "time_explicit": True},
        product_id="P06",
    )
    fuzzy = Plan(
        question="发票怎么开",
        standalone="发票怎么开",
        search_query="发票",
        intent="doc",
        kind="doc",
    )
    assert route(simple).low_confidence is False
    assert route(fuzzy).low_confidence is True
