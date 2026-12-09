"""成长型知识库命中：只读、已审、未过期、问题 + 关键槽位都匹配。

这里不写文件，也不做清扫。清扫在审核台；读取可用性由 ``growth_kb`` 保证。
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .config import PROJECT_DIR
from .planner import Plan
from .schemas import Answer

SHAN_DIR = PROJECT_DIR.parent.parent / "搬山"
if str(SHAN_DIR) not in sys.path:
    sys.path.insert(0, str(SHAN_DIR))

try:  # 没有成长库目录时，主服务照常启动，只是不命中
    from growth_kb import GrowthKB
except Exception:  # noqa: BLE001
    GrowthKB = None  # type: ignore[assignment]

DEFAULT_GROWTH_DIR = SHAN_DIR / "data" / "growth_kb"
DEFAULT_FEEDBACK_DIR = SHAN_DIR / "data" / "feedback"

_REFUSAL_MARKERS = (
    "不回答",
    "无法回答",
    "不能回答",
    "不在服务范围",
    "不属于服务范围",
    "请理解",
    "抱歉",
    "对不起",
)
_PUNCTUATION = re.compile(r"[\s，。！？、；：,.!?;:（）()\[\]【】“”\"'‘’《》<>]+")
_POLITE_PREFIXES = ("请问", "麻烦问一下", "麻烦", "帮我", "我想问", "想问一下", "问一下")


@dataclass
class GrowthHit:
    answer: Answer
    trace: dict


class GrowthMatcher:
    def __init__(
        self,
        planner,
        growth_dir: Optional[Path] = None,
        feedback_dir: Optional[Path] = None,
    ) -> None:
        self.planner = planner
        self.enabled = os.environ.get("GROWTH_KB_ENABLED", "1").strip().lower() not in (
            "0",
            "false",
            "no",
            "off",
        )
        self.growth_dir = Path(
            growth_dir or os.environ.get("GROWTH_DIR") or DEFAULT_GROWTH_DIR
        ).resolve()
        self.feedback_dir = Path(
            feedback_dir or os.environ.get("FEEDBACK_DIR") or DEFAULT_FEEDBACK_DIR
        ).resolve()
        self._plans: dict[str, Optional[Plan]] = {}
        self._feedbacks: dict[str, dict] = {}
        self.kb = GrowthKB(self.growth_dir) if GrowthKB is not None else None

    def match(self, plan: Plan) -> Optional[GrowthHit]:
        if not self.enabled or self.kb is None:
            return None
        query = normalize_question(plan.standalone)
        if not query:
            return None
        query_slots = slot_signature(plan)
        for entry in self.kb.read_usable():
            entry_plan = self._plan_for(entry.get("question") or "")
            if entry_plan is None:
                continue
            if normalize_question(entry_plan.standalone) != query:
                continue
            if slot_signature(entry_plan) != query_slots:
                continue
            answer_type = self._answer_type(entry)
            feedback = self._feedback(str(entry.get("feedback_id") or ""))
            citations = feedback.get("citations") if answer_type in ("doc", "hybrid") else []
            evidence = feedback.get("data_evidence") if answer_type in ("data", "hybrid") else []
            return GrowthHit(
                answer=Answer(
                    answer=entry.get("answer") or "",
                    answer_type=answer_type,
                    citations=citations if isinstance(citations, list) else [],
                    data_evidence=evidence if isinstance(evidence, list) else [],
                    notes=["命中成长库：%s" % (entry.get("entry_id") or "")],
                ),
                trace={
                    "entry_id": entry.get("entry_id"),
                    "feedback_id": entry.get("feedback_id"),
                    "question": entry.get("question"),
                    "matched_question": plan.standalone,
                    "answer_type": answer_type,
                    "expiry_mode": entry.get("expiry_mode"),
                    "expires_at": entry.get("expires_at"),
                    "source_trace_id": entry.get("source_trace_id"),
                    "slots": query_slots,
                },
            )
        return None

    def _plan_for(self, question: str) -> Optional[Plan]:
        if not question:
            return None
        if question not in self._plans:
            try:
                self._plans[question] = self.planner.plan(question, [])
            except Exception:  # noqa: BLE001 - 成长库条目坏了不能拖垮主链路
                self._plans[question] = None
        return self._plans[question]

    def _answer_type(self, entry: dict) -> str:
        if any(marker in str(entry.get("answer") or "") for marker in _REFUSAL_MARKERS):
            return "refusal"
        raw = str(entry.get("answer_type") or "").strip()
        if raw in ("data", "doc", "hybrid", "refusal", "clarify"):
            return raw
        feedback_id = str(entry.get("feedback_id") or "")
        if feedback_id:
            feedback_type = str(self._feedback(feedback_id).get("answer_type") or "")
            if feedback_type in ("data", "doc", "hybrid", "refusal", "clarify"):
                return feedback_type
        return "doc"

    def _feedback(self, feedback_id: str) -> dict:
        if not feedback_id:
            return {}
        if feedback_id in self._feedbacks:
            return self._feedbacks[feedback_id]
        payload: dict = {}
        for status in ("reviewed", "unreviewed"):
            path = self.feedback_dir / status / feedback_id / "feedback.json"
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                payload = data
                break
        self._feedbacks[feedback_id] = payload
        return payload


def normalize_question(text: str) -> str:
    value = _PUNCTUATION.sub("", str(text or "").strip().lower())
    for prefix in _POLITE_PREFIXES:
        if value.startswith(prefix):
            value = value[len(prefix) :]
            break
    return value.rstrip("的了吗呢呀啊")


def slot_signature(plan: Plan) -> dict:
    """只比较对答案有影响的关键槽位，不比较措辞。"""
    signature = {
        "intent": plan.intent,
        "kind": plan.kind,
        "store_id": plan.store_id,
        "product_id": plan.product_id,
    }
    if plan.needs_data or plan.intent in ("data", "hybrid"):
        signature.update(
            {
                "metric": plan.metric,
                "window": list(plan.window) if plan.window else None,
                "compare_window": list(plan.compare_window) if plan.compare_window else None,
                "as_of": plan.as_of.isoformat() if plan.as_of else None,
            }
        )
    return signature
