"""把各个部件接起来：规划、取数、检索、作答。"""

from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Optional

from .answerer import Answerer
from .schemas import Answer
from .cleaning import build_clean_db, data_key, read_data_key
from .docfacts import DocFacts
from .config import Settings, load_settings
from .entities import Catalog
from .feedback import FeedbackStore
from .growth import GrowthMatcher
from .index import load_index
from .layered import ExplanationLayer
from .live import LiveEngine
from .llm import LLMClient, LLMError
from .planner import Planner
from .policy import Policy, load_policy
from .retriever import Retriever
from .route import route
from .sessions import SessionStore
from .toolspec import TOOL_NAMES, TOOLS
from .tools import DataTools
from .timeparse import parse_time
from .trace import Trace, TraceStore

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_INT_PARAMS = {"top_k", "limit"}


class Service:
    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or load_settings()
        self.policy: Policy = load_policy()
        self.sessions = SessionStore()
        self.traces = TraceStore()
        self.feedback = FeedbackStore()
        self.rebuild(only_if_missing=True)

    # -- 启动与重建 -------------------------------------------------------------

    def rebuild(self, only_if_missing: bool = False) -> None:
        """启动自愈：数据或知识库换了，就地重建，不需要人工再跑一遍命令。

        - clean.db：比对「清洗版本 + 口径 + 源库内容」的指纹，不一致就重建；
        - 索引：``load_index`` 自己会比对知识库内容键，对不上就重建。
        """
        settings = self.settings
        key = data_key(settings.source_db, self.policy)
        needs_clean = (
            not only_if_missing
            or not settings.clean_db.exists()
            or read_data_key(settings.clean_db) != key
        )
        if needs_clean:
            build_clean_db(settings.source_db, settings.clean_db, self.policy)
        self.data_key = key
        self.cleaned_on_start = needs_clean and only_if_missing
        self.tools = DataTools(settings.clean_db, self.policy)
        self.index = load_index(settings.kb_dir, settings.index_path, rebuild=not only_if_missing)
        self.retriever = Retriever(self.index, settings.today)
        self.catalog = Catalog(
            stores=self.tools.stores(), products=self.tools.products(), aliases=self.index.aliases
        )
        self.data_period = self.tools.data_period()
        self.facts = DocFacts(self.index)
        self.answerer = Answerer(
            self.tools, self.retriever, self.catalog, settings.today, self.data_period, self.facts
        )
        self.planner = Planner(self.catalog, settings.today, self.data_period, self._scout)
        self.growth = GrowthMatcher(self.planner, feedback_dir=self.feedback.root)

    def _scout(self, text: str) -> tuple[float, float]:
        """给一句话探底：它的词在知识库里有多少、检索最高分多少。

        越界判断只看这两个数，不看话题词表：知识库真讲这件事就一定照答。
        """
        result = self.retriever.search(text, top_k=1)
        return self.facts.vocab_coverage(text), (result.hits[0].score if result.hits else 0.0)

    # -- 只读接口 ---------------------------------------------------------------

    def health(self) -> dict:
        report = self.tools.cleaning_report()
        return {
            "status": "ok",
            "llm_mode": self.settings.llm_mode,
            "engine_mode": self.settings.engine_mode,
            "review_llm": self.settings.review_live,
            "kb_docs": len(self.index.docs_meta),
            "kb_chunks": len(self.index.chunks),
            "valid_sales_rows": self.tools.valid_sales_rows(),
            "today": self.settings.today.isoformat(),
            "data_period": self.data_period,
            "cleaning_report": report,
            "index_key": self.index.key[:12],
            "kb_warnings": self.index.warnings,
            "growth_enabled": self.growth.enabled,
            "growth_entries": len(self.growth.kb.read_usable()) if self.growth.kb else 0,
        }

    def metrics_summary(self, start: str, end: str, store_id=None, product_id=None) -> dict:
        return self.tools.query_metrics(start, end, store_id, product_id)

    def metrics_daily(self, start: str, end: str, store_id=None, product_id=None) -> dict:
        return self.tools.daily_metrics(start, end, store_id, product_id)

    def retrieve(self, query: str, top_k: int = 5) -> dict:
        """契约 §4：片段够就恰好给 top_k 条，不够才少给。

        问句里的时间点决定"当时有效"的判定：问"2026 年 5 月"要按 5 月末选版本，不能按今天。
        时点用 :func:`timeparse.parse_time` 解析——与 /api/chat 同一条规则（月粒度取窗口末日）。
        这里只传 `as_of`，**不打开** `historical`：那会整段跳过时效过滤，把现行版和废止版一起放进来。
        """
        wanted = max(1, min(int(top_k or 5), len(self.index.chunks) or 1))
        as_of = parse_time(query or "", self.settings.today).as_of or self.settings.today
        result = self.retriever.search(query or "", top_k=wanted, as_of=as_of)
        return {"results": [hit.as_result() for hit in result.hits]}

    # -- 工具执行（live 模式下由模型驱动） ---------------------------------------

    def run_tool(self, name: str, params: dict) -> dict:
        if name not in TOOL_NAMES:
            return {"error": "没有这个工具：%s，可用工具：%s" % (name, "、".join(TOOL_NAMES))}
        schema = next(
            tool["function"]["parameters"] for tool in TOOLS if tool["function"]["name"] == name
        )
        cleaned: dict[str, Any] = {}
        for key, value in (params or {}).items():
            if key not in schema["properties"]:
                continue
            if key in _INT_PARAMS:
                try:
                    cleaned[key] = int(value)
                except (TypeError, ValueError):
                    return {"error": "参数 %s 应该是整数，收到 %r" % (key, value)}
                continue
            if value is None:
                continue
            text = str(value).strip()
            if key.startswith(("start", "end")) or key == "date":
                if not _ISO_DATE.match(text):
                    return {"error": "参数 %s 必须是 YYYY-MM-DD，收到 %r" % (key, value)}
            cleaned[key] = text
        for key in schema.get("required", []):
            if key not in cleaned:
                return {"error": "缺少必填参数 %s" % key}
        try:
            if name == "search_kb":
                return self.retrieve(cleaned["query"], cleaned.get("top_k", 5))
            return getattr(self.tools, name)(**cleaned)
        except (TypeError, ValueError) as exc:
            return {"error": "工具 %s 执行失败：%s" % (name, exc)}

    # -- 问答 -------------------------------------------------------------------

    def review_answer(self, question: str, original: str = "") -> dict:
        """审核台专用：独立规划、查数、检索，不经过成长库和 /api/chat。

        事实层永远先算（毫秒级、可核对）；模型层只是把事实讲成候选回答。
        模型层开关只看 `REVIEW_LLM_*`（缺省回落 `LLM_*`），与主服务 mock/live 无关。
        """
        trace = Trace(
            trace_id="review-" + uuid.uuid4().hex[:12],
            question=question or "",
            session_id=None,
        )
        plan = self.planner.plan(question or "", [])
        trace.step("review_plan", plan.as_trace())
        fast = self.answerer.answer(plan, trace)
        trace.step(
            "review_evidence",
            {
                "answer_type": fast.answer_type,
                "evidence": len(fast.data_evidence),
                "citations": len(fast.citations),
            },
        )

        mode = "deterministic"
        differences: list[str] = []
        uncertainties: list[str] = []
        notes = list(fast.notes)
        answer = fast
        if self.settings.review_live and plan.intent not in ("refusal", "clarify"):
            mode = "llm"
            client = LLMClient(
                self.settings.review_base_url,
                self.settings.review_api_key,
                self.settings.review_model,
                timeout=self.settings.review_llm_timeout,
            )
            try:
                from .review_llm import ReviewLLM  # 审核台的模型层，按需加载

                result = ReviewLLM(client, timeout=min(60.0, self.settings.review_llm_timeout)).compose(
                    question or "", plan, fast, trace, original
                )
            except ImportError as exc:
                result = {"ok": False, "reason": "审核模型层未安装：%s" % exc}
                trace.error("review_llm", exc)
            except LLMError as exc:
                result = {"ok": False, "reason": "%s: %s" % (exc.kind, exc.detail)}
                trace.error("review_llm", exc)
            if result.get("ok"):
                differences = result.get("differences") or []
                uncertainties = result.get("uncertainties") or []
                answer = Answer(
                    answer=result["answer"],
                    answer_type=fast.answer_type,
                    citations=fast.citations,
                    data_evidence=fast.data_evidence,
                    notes=notes,
                )
            else:
                mode = "deterministic"
                notes.append("模型建议未采用：%s；已退回事实层候选" % result.get("reason"))
                trace.step("review_llm_fallback", {"reason": result.get("reason")})
        elif self.settings.review_live:
            notes.append("拒答/澄清类问题不调用模型建议，直接给事实层候选。")

        trace.step(
            "review_answer",
            {
                "answer": answer.answer,
                "answer_type": answer.answer_type,
                "citations": answer.citations,
                "data_evidence": answer.data_evidence,
                "notes": notes,
                "mode": mode,
            },
        )
        return {
            "answer": answer.answer,
            "answer_type": answer.answer_type,
            "citations": answer.citations,
            "data_evidence": answer.data_evidence,
            "notes": notes,
            "mode": mode,
            "differences": differences,
            "uncertainties": uncertainties,
            "plan": plan.as_trace(),
            "trace": trace.as_dict(),
        }

    def chat(self, session_id: Optional[str], question: str) -> dict:
        trace = Trace(
            trace_id=self.traces.new_id(self.settings.today.isoformat()),
            question=question or "",
            session_id=session_id,
        )
        answer = self._answer(trace, session_id, question or "")
        payload = self._payload(answer, trace)
        trace.step(
            "response",
            {
                "answer": answer.answer,
                "answer_type": answer.answer_type,
                "citations": answer.citations,
                "data_evidence": answer.data_evidence,
                "notes": answer.notes,
            },
        )
        self.traces.save(trace)
        return payload

    def chat_stream(self, session_id: Optional[str], question: str):
        """渐进式作答：先给毫秒级事实卡，再给解释层/模型答案。

        事件顺序固定为 `fast` →（可选）`final`，两边都带同一份 trace_id，
        UI 可以先渲染数字，再补解释，不用盯着空白等模型。
        """
        trace = Trace(
            trace_id=self.traces.new_id(self.settings.today.isoformat()),
            question=question or "",
            session_id=session_id,
        )
        question = question or ""
        if not question.strip():
            answer = Answer(answer="没有收到问题内容，请再说一次。", answer_type="clarify")
            trace.step("response", {"answer": answer.answer, "answer_type": answer.answer_type})
            self.traces.save(trace)
            yield _event("final", self._payload(answer, trace))
            return
        try:
            history = self.sessions.history(session_id)
            started = time.perf_counter()
            plan = self.planner.plan(question, history)
            trace.step("plan", plan.as_trace(), started=started)
            decision = route(plan)
            plan.slots["route"] = decision.as_trace()
            trace.step("route", decision.as_trace())
            matched = self.growth.match(plan)
            if matched is not None:
                trace.step("growth_hit", matched.trace)
                fast = matched.answer
            else:
                fast = self._fast_answer(plan, trace)
            fast.route = decision.as_trace()
            yield _event("fast", self._payload(fast, trace, partial=True))

            if matched is not None:
                final = fast
            else:
                final = self._upgrade(plan, trace, history, fast, decision)
            final.route = decision.as_trace()
            self.sessions.append(
                session_id,
                {
                    "question": question,
                    "standalone": plan.standalone,
                    "slots": plan.slots,
                    "answer": final.answer,
                    "answer_type": final.answer_type,
                },
            )
            trace.step(
                "response",
                {"answer": final.answer, "answer_type": final.answer_type, "notes": final.notes},
            )
            self.traces.save(trace)
            yield _event("final", self._payload(final, trace))
        except Exception as exc:  # noqa: BLE001 - 契约要求永不 500
            trace.error("chat_stream", exc)
            answer = Answer(
                answer="这次回答失败了：%s。已经把完整错误记录在 trace 里，可以用 trace_id 查。"
                % type(exc).__name__,
                answer_type="refusal",
            )
            self.traces.save(trace)
            yield _event("final", self._payload(answer, trace))

    def _payload(self, answer: Answer, trace: Trace, partial: bool = False) -> dict:
        payload = {
            "answer": answer.answer,
            "answer_type": answer.answer_type,
            "citations": answer.citations,
            "data_evidence": answer.data_evidence,
            "trace_id": trace.trace_id,
            # 下面这些是透明度字段：不改变契约的五个必需字段，只让“降级/解释层/路由”看得见
            "route": answer.route or {},
            "degraded": bool(answer.degraded),
            "degrade_reason": answer.degrade_reason,
            "explanation": answer.explanation,
            "partial": partial,
        }
        return payload

    def _answer(self, trace: Trace, session_id: Optional[str], question: str) -> Answer:
        try:
            if not question.strip():
                return Answer(answer="没有收到问题内容，请再说一次。", answer_type="clarify")
            history = self.sessions.history(session_id)
            started = time.perf_counter()
            plan = self.planner.plan(question, history)
            trace.step("plan", plan.as_trace(), started=started)
            # 确定性路由：先定路径，再决定要不要模型
            decision = route(plan)
            plan.slots["route"] = decision.as_trace()
            trace.step("route", decision.as_trace())
            matched = self.growth.match(plan)
            if matched is not None:
                trace.step("growth_hit", matched.trace)
                answer = matched.answer
            else:
                fast = self._fast_answer(plan, trace)
                answer = self._upgrade(plan, trace, history, fast, decision)
            answer.route = decision.as_trace()
            self.sessions.append(
                session_id,
                {
                    "question": question,
                    "standalone": plan.standalone,
                    "slots": plan.slots,
                    "answer": answer.answer,
                    "answer_type": answer.answer_type,
                },
            )
            return answer
        except Exception as exc:  # noqa: BLE001 - 契约要求永不 500，但原因必须留痕
            trace.error("chat", exc)
            return Answer(
                answer="这次回答失败了：%s。已经把完整错误记录在 trace 里，可以用 trace_id 查。"
                % type(exc).__name__,
                answer_type="refusal",
            )

    # -- 三档引擎 ---------------------------------------------------------------

    def _fast_answer(self, plan, trace: Trace) -> Answer:
        """快路径：事实层，毫秒级，拒答/澄清也在这里收口。"""
        started = time.perf_counter()
        answer = self.answerer.answer(plan, trace)
        trace.step(
            "answer_fast",
            {"answer_type": answer.answer_type, "evidence": len(answer.data_evidence), "citations": len(answer.citations)},
            started=started,
        )
        return answer

    def _upgrade(self, plan, trace: Trace, history: list[dict], fast: Answer, decision=None) -> Answer:
        """在事实层之上加解释层（layered）或整段模型答案（live）。

        路由已经能确定「指标/时间/门店都落全了」的句子，只需要解释层；
        live（模型自己调工具）只留给低置信、需要它自己找证据的句子——
        否则一次工具循环就能把单题拖过 10 秒，而收益只是把同一批数字重讲一遍。
        """
        mode = self.settings.engine_mode
        if mode == "mock":
            # 显式配 ANSWER_MODE=mock 是有意的基线；没配 Key 才自动落到 mock，这种情况必须告知
            if not (self.settings.answer_mode or "").strip():
                fast.degraded = True
                fast.degrade_reason = "没有配置模型 Key（LLM_*），已直接返回事实卡"
                fast.notes.append(fast.degrade_reason)
            return fast
        if plan.intent in ("refusal", "clarify"):
            return fast
        if decision is not None and not decision.explain:
            return fast
        client = LLMClient(
            self.settings.llm_base_url,
            self.settings.llm_api_key,
            self.settings.llm_model,
            timeout=self.settings.llm_timeout,
        )
        started = time.perf_counter()
        simple = decision is None or not decision.low_confidence
        if mode == "layered" or simple:
            trace.step(
                "upgrade_engine",
                {"engine": "layered", "reason": "路由置信足够，只需要解释层" if mode != "layered" else "layered 模式"},
            )
            layer = ExplanationLayer(
                client,
                self.answerer,
                self.settings.today.isoformat(),
                self.data_period,
                budget=min(60.0, self.settings.chat_budget),
                deadline=self.settings.answer_deadline,
            )
            answer = layer.explain(plan, fast, trace, history)
            trace.step("answer_layered", {"answer_type": answer.answer_type}, started=started)
            return answer
        trace.step(
            "upgrade_engine",
            {"engine": "live", "reason": "路由低置信，交给模型自己取数/检索", "confidence": decision.confidence},
        )
        engine = LiveEngine(
            client,
            self.answerer,
            self.run_tool,
            self.settings.today.isoformat(),
            self.data_period,
            # 硬时限：live 也不许把单题拖过 10 秒
            budget=max(1.0, min(self.settings.chat_budget, self.settings.answer_deadline)),
        )
        try:
            answer = engine.answer(plan, trace, history)
            trace.step("answer_live", {"answer_type": answer.answer_type}, started=started)
            return answer
        except LLMError as exc:
            trace.error("llm", exc)
            trace.step("answer_live_failed", {"kind": exc.kind, "detail": exc.detail}, started=started)
            # 不再把整题变成拒答：退回已经算好的事实层答案，并显式标注降级原因
            fast.degraded = True
            fast.degrade_reason = "模型层失败（%s），已回退事实层答案" % _reason_cn(exc)
            fast.notes.append("live 模式失败：%s" % exc.detail)
            return fast

    # -- trace ------------------------------------------------------------------

    def get_trace(self, trace_id: str) -> Optional[dict]:
        return self.traces.get(trace_id)


def _event(name: str, payload: dict) -> str:
    """SSE 帧：`event: fast` + 一行 JSON。"""
    return "event: %s\ndata: %s\n\n" % (name, json.dumps(payload, ensure_ascii=False))


def _reason_cn(exc: LLMError) -> str:
    mapping = {
        "timeout": "调用超时",
        "http_error": "接口返回错误码 %s" % (exc.status or ""),
        "empty_content": "返回了空回答",
        "length": "输出额度被思考耗尽",
        "content_filter": "被内容过滤拦截",
        "insufficient_system_resource": "服务端资源不足",
        "aborted": "请求被中止",
        "bad_tool_args": "工具参数无法解析",
        "bad_json": "返回的不是合法 JSON",
        "budget": "整体耗时接近时限",
        "transport": "网络异常",
        "tool_loop": "工具调用没有收敛",
    }
    return mapping.get(exc.kind, exc.kind)
