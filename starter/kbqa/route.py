"""确定性路由：一句话先决定走哪条路，再决定要不要模型解释。

不调模型、不看置信度模型，只用规划层已经算出来的东西：
intent / kind / 槽位是否显式 / 有没有落到具体门店或商品。

路径只有五条，回答类型直接等于 intent：
    fast_refusal  拒答（越界、写操作、注入、缺指标）—— 不调模型
    fast_clarify  澄清（空问题、实体不明、日期不全）—— 不调模型
    fast_data     取数 —— 事实层直出 + 解释层
    fast_doc      查文档 —— 事实层直出 + 解释层
    fast_hybrid   数字 + 规定 —— 事实层直出 + 解释层

`confidence` 只用于诊断：低于阈值时说明这句话的槽位没落全，
留给后续「低置信补判」用，不改变本次路径。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .planner import Plan

#: 需要解释层的路径
EXPLAIN_PATHS = ("fast_data", "fast_doc", "fast_hybrid")

#: 结构清晰的取数方式（路由器对这一类更有底）
CONFIDENT_KINDS = {
    "summary",
    "by_store",
    "daily",
    "top_products",
    "category",
    "payment",
    "compare",
    "doc",
}


@dataclass
class Route:
    path: str
    answer_type: str
    explain: bool
    confidence: float
    reason: str
    signals: dict = field(default_factory=dict)

    @property
    def low_confidence(self) -> bool:
        return self.explain and self.confidence < 0.7

    def as_trace(self) -> dict:
        return {
            "path": self.path,
            "answer_type": self.answer_type,
            "explain": self.explain,
            "confidence": round(self.confidence, 3),
            "low_confidence": self.low_confidence,
            "reason": self.reason,
            "signals": self.signals,
        }


def route(plan: Plan) -> Route:
    intent = plan.intent if plan.intent in ("data", "doc", "hybrid", "refusal", "clarify") else "data"
    if intent == "refusal":
        return Route(
            path="fast_refusal",
            answer_type="refusal",
            explain=False,
            confidence=1.0,
            reason="规划层判定拒答（%s）" % plan.kind,
            signals={"kind": plan.kind},
        )
    if intent == "clarify":
        return Route(
            path="fast_clarify",
            answer_type="clarify",
            explain=False,
            confidence=1.0,
            reason="规划层判定澄清（%s）" % plan.kind,
            signals={"kind": plan.kind},
        )

    signals = {
        "intent": intent,
        "kind": plan.kind,
        "metric_explicit": bool(plan.slots.get("metric_explicit")),
        "time_explicit": bool(plan.slots.get("time_explicit")),
        "store": plan.store_id,
        "product": plan.product_id,
        "window": plan.window,
    }
    confidence = 0.55
    reasons = ["intent=%s" % intent]
    if plan.slots.get("metric_explicit"):
        confidence += 0.15
        reasons.append("指标显式")
    if plan.slots.get("time_explicit"):
        confidence += 0.10
        reasons.append("时间显式")
    if plan.store_id or plan.product_id:
        confidence += 0.10
        reasons.append("落到门店/商品")
    if plan.kind in CONFIDENT_KINDS:
        confidence += 0.05
        reasons.append("结构清晰(%s)" % plan.kind)
    confidence = min(confidence, 0.95)

    path = "fast_%s" % intent
    return Route(
        path=path,
        answer_type=intent,
        explain=True,
        confidence=confidence,
        reason="；".join(reasons),
        signals=signals,
    )
