"""对外响应的五个字段，单独放一个文件避免循环引用。"""

from __future__ import annotations

from dataclasses import dataclass, field

ANSWER_TYPES = ("data", "doc", "hybrid", "refusal", "clarify")


@dataclass
class Answer:
    answer: str
    answer_type: str
    """data / doc / hybrid / refusal / clarify 五选一。"""
    citations: list[dict] = field(default_factory=list)
    data_evidence: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: 下面三项是 live / layered 之后新增的“透明度”字段，不进入契约的五个必需字段。
    explanation: str = ""
    """解释层正文；空串表示没有解释层。"""
    degraded: bool = False
    """答案是否从“模型原文”降级成了“工具结果直出”，或带核对提示。"""
    degrade_reason: str = ""
    route: dict = field(default_factory=dict)
    """确定性路由结果，原样进 trace 与响应。"""
