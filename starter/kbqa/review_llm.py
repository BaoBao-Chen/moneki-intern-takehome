"""审核台自己的模型层：只做「把事实讲成一份可定稿的建议」。

和主服务完全解耦：
- 配置走 `REVIEW_LLM_*`（缺省才回落到主服务 `LLM_*`），不读主服务的 mock/live 状态；
- 只拿事实层已经核实过的东西（答案、证据、引用），不调用 `/api/chat`，不碰成长库；
- 输出的数字要再过一次核对，对不上就丢掉模型建议、退回事实层；
- 人工仍然是最终定稿者，模型只给候选。
"""

from __future__ import annotations

import json
import time

from . import numbers as N
from .llm import LLMClient, LLMError
from .planner import Plan
from .schemas import Answer

SYSTEM_PROMPT = """你是连锁餐饮公司的“审核建议引擎”。审核人手上有一条用户不满意的回答，你要给出**可定稿的候选回答**。

规则：
1. 只能使用下面给出的事实（已核实答案、工具结果、引用原文）。不要引入新的数字、门店、日期。
2. 数字必须与事实里完全一致（金额两位小数、计数整数、不要千分位）。
3. 需要指来源时写 KB 编号，且只能用事实里给出的编号。
4. 如果事实不足以回答，就在 uncertainties 里写清楚缺什么，不要编。
5. 输出必须是 JSON，字段固定：
   {"answer": "候选回答正文（中文，运营可直接复制）",
    "differences": ["与原回答的关键差异，0-3 条"],
    "uncertainties": ["需要人工确认的点，0-3 条"]}
6. 不要输出 JSON 以外的任何字符。"""


class ReviewLLM:
    def __init__(self, client: LLMClient, timeout: float = 60.0) -> None:
        self.client = client
        self.timeout = timeout

    def compose(self, question: str, plan: Plan, fast: Answer, trace, original: str = "") -> dict:
        started = time.perf_counter()
        messages = self._messages(question, fast, original)
        reply = self.client.chat_with_retry(messages, None, budget=self.timeout, on_call=trace.llm)
        payload = _parse_json(reply.content)
        if payload is None:
            trace.step("review_llm_bad_json", {"raw": (reply.content or "")[:200]}, started=started)
            return {"ok": False, "reason": "模型没有返回合法 JSON"}

        text = str(payload.get("answer") or "").strip()
        if not text:
            trace.step("review_llm_empty", {}, started=started)
            return {"ok": False, "reason": "模型没有给出候选回答"}

        allowed = self._allowed(plan, fast)
        bad = N.unmatched(text, allowed)
        if bad:
            trace.step(
                "review_llm_rejected",
                {"unmatched": [token.raw for token in bad[:5]]},
                started=started,
            )
            return {
                "ok": False,
                "reason": "候选回答里出现了未核实的数字：%s" % "、".join(token.raw for token in bad[:3]),
            }
        trace.step("review_llm", {"chars": len(text)}, started=started)
        return {
            "ok": True,
            "answer": text,
            "differences": [str(item)[:120] for item in (payload.get("differences") or [])][:3],
            "uncertainties": [str(item)[:120] for item in (payload.get("uncertainties") or [])][:3],
        }

    def _allowed(self, plan: Plan, fast: Answer) -> set[float]:
        return N.allowed_values(
            fast.data_evidence,
            citation_texts=[citation.get("quote", "") for citation in fast.citations],
            questions=[plan.question, plan.standalone or "", " ".join(plan.window or ())],
        )

    def _messages(self, question: str, fast: Answer, original: str = "") -> list[dict]:
        facts = {
            "用户问题": question,
            "原回答（用户不满意的）": (original or "")[:800],
            "已核实答案": fast.answer,
            "答案类型": fast.answer_type,
            "数据证据": fast.data_evidence[:3],
            "引用": [
                {"doc_id": citation.get("doc_id"), "quote": (citation.get("quote") or "")[:200]}
                for citation in fast.citations[:3]
            ],
            "可引用编号": [citation.get("doc_id") for citation in fast.citations if citation.get("doc_id")],
        }
        return [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(facts, ensure_ascii=False)[:3500]},
        ]


def _parse_json(text: str):
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:]
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(raw[start:end + 1])
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    return payload
