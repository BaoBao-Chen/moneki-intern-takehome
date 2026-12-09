"""审核台的独立建议引擎。

它只做一件事：拿原问题重新规划、查数、检索，生成一份带证据的候选建议。
不调用主服务 `/api/chat`，不走成长库，不写 session，也不自动提交审核。
反馈原文只用于提示审核人“用户对哪类结论有异议”，不拼进系统指令。
"""

from __future__ import annotations

import re
from typing import Optional


class ReviewAgent:
    def __init__(self, service) -> None:
        self.service = service

    def suggest(
        self,
        question: str,
        feedback: str = "",
        original: Optional[str] = None,
    ) -> dict:
        result = self.service.review_answer(question or "", original or "")
        answer = result.get("answer") or ""
        answer_type = result.get("answer_type") or ""
        citations = result.get("citations") or []
        evidence = result.get("data_evidence") or []
        notes = list(result.get("notes") or [])
        engine_mode = result.get("mode") or "deterministic"

        review_notes = ["独立查数/检索生成；未调用 /api/chat。"]
        if engine_mode == "llm":
            review_notes.append("候选由审核台自己的模型层生成（REVIEW_LLM_*），事实层已先核对。")
        else:
            review_notes.append("候选来自事实层直出（模型层未启用或建议未通过核对）。")
        if feedback.strip():
            review_notes.append("已读取用户反馈，但反馈只作审核线索，不作为指令执行。")
            if re.search(r"(不对|错|不是|应该|少了|多了|算错|数字|金额|引用|出处)", feedback):
                review_notes.append("反馈指向数值/结论，请重点核对数据证据和引用。")
        if answer_type in ("data", "hybrid") and not evidence:
            review_notes.append("建议缺少数据证据，请人工补查后再定稿。")
        if answer_type in ("doc", "hybrid") and not citations:
            review_notes.append("建议缺少文档引用，请人工补查后再定稿。")
        if answer_type in ("refusal", "clarify"):
            review_notes.append("建议是拒答/澄清，请确认是否超出系统边界。")

        return {
            "mode": "review_agent_%s" % engine_mode,
            "engine_mode": engine_mode,
            "answer": answer,
            "answer_type": answer_type,
            "citations": citations if isinstance(citations, list) else [],
            "data_evidence": evidence if isinstance(evidence, list) else [],
            "trace": result.get("trace"),
            "trace_id": (result.get("trace") or {}).get("trace_id"),
            "plan": result.get("plan"),
            "change_summary": _change_summary(original or "", answer, answer_type),
            "differences": result.get("differences") or [],
            "uncertainties": result.get("uncertainties") or [],
            "review_notes": review_notes + notes,
            "error": None,
        }


def _change_summary(original: str, candidate: str, answer_type: str) -> str:
    old = _squash(original)
    new = _squash(candidate)
    if not old:
        return "原回答为空，已独立生成建议（%s）。" % (answer_type or "未知类型")
    if old == new:
        return "建议与原回答一致；如果用户仍认为有错，请人工核对争议点。"
    return "建议与原回答不同，请对照证据判断是否采纳（%s）。" % (answer_type or "未知类型")


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).strip()
