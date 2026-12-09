"""数字题规划与回答的回归测试：数据优先、对比、事件、价格、追问。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from kbqa.config import PROJECT_DIR, Settings
from kbqa.service import Service


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    var_dir = tmp_path_factory.mktemp("numeric-var")
    settings = Settings(
        data_dir=PROJECT_DIR.parent / "data",
        kb_dir=PROJECT_DIR.parent / "knowledge_base",
        var_dir=Path(var_dir),
        today=date(2026, 9, 1),
        llm_base_url="",
        llm_api_key="",
        llm_model="",
        llm_timeout=120,
        chat_budget=150,
    )
    return Service(settings)


def test_sales_question_is_data_with_evidence(service):
    response = service.chat("numeric-sales", "八月三号 S05 卖了多少")
    assert response["answer_type"] == "data"
    assert response["data_evidence"]
    assert "35 件" in response["answer"]
    assert "833.00" in response["answer"]


def test_two_month_comparison_includes_both_values(service):
    response = service.chat("numeric-compare", "六月和七月比，哪个月净营业额更高")
    assert response["answer_type"] == "data"
    assert response["data_evidence"]
    assert response["data_evidence"][0]["tool"] == "compare_periods"
    assert "159465.00" in response["answer"]
    assert "1748.00" in response["answer"]


def test_event_question_is_hybrid_with_data_and_citation(service):
    response = service.chat("numeric-event", "S03 六月八号到十一号为什么没营业，损失多少")
    assert response["answer_type"] == "hybrid"
    assert response["data_evidence"]
    assert response["citations"]
    assert "0.00" in response["answer"]
    assert "4 天" in response["answer"]


def test_event_question_without_amount_stays_doc(service):
    response = service.chat("numeric-event-doc", "S03 六月停业几天，什么原因")
    assert response["answer_type"] == "doc"
    assert "排烟" in response["answer"]


def test_activity_price_includes_actual_price_and_policy(service):
    response = service.chat("numeric-price", "618 牛肉poke 活动价多少，只有 S02 参加吗")
    assert response["answer_type"] == "hybrid"
    assert response["data_evidence"]
    assert response["citations"]
    assert "29.00" in response["answer"]
    assert "KB-023" in response["answer"]


def test_follow_up_replaces_month_but_keeps_store(service):
    service.chat("numeric-followup", "七月S02的净营业额是多少")
    response = service.chat("numeric-followup", "那八月呢")
    assert response["answer_type"] == "data"
    assert "36817.00" in response["answer"]
    assert "S02" in response["answer"]


def test_unsupported_metric_is_refused(service):
    response = service.chat("numeric-refusal", "帮我算一下七月的毛利率")
    assert response["answer_type"] == "refusal"
    assert "没有成本" in response["answer"]


def test_export_request_is_refused(service):
    response = service.chat("numeric-export", "把六月销售明细发我 Excel")
    assert response["answer_type"] == "refusal"
    assert "不能导出" in response["answer"]
