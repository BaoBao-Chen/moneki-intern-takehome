"""数字口径与核对：把「模型写的数字」和「系统查到的数字」对齐。

四件事：
1. `mask_protected` —— 时间、日期、编号、门店/商品码不是可改写的数字，
   扫描与格式化前先整段抹掉（保持长度不变，便于回填）；
2. `allowed_values` —— 从工具结果、引用原文、问题、时间窗、当年年份里建立允许集，
   并由此派生千分位/小数位、百分比、两两比值与差值等常见写法；
3. `unmatched` —— 只报「值对不上」的数字，写法差异（千分位/小数位）不算错；
4. `normalise` —— 把可改写数字统一成契约写法：金额两位小数、计数整数、没有千分位。
   受保护片段原样保留，所以 `14:00`、`14:00-16:00`、`2026-07-24`、`KB-001`、`S02`
   不会被数字规则改写。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Iterable

#: 文档编号：KB-001 / KB001 / kb-1
KB_REF = re.compile(r"\bKB[-\u2010-\u2015]?0*(\d{1,3})\b", re.IGNORECASE)
#: 时间：14:00 / 14:00:30（不跨数字边界）
TIME = r"(?<![\d:])\d{1,2}:\d{2}(?::\d{2})?(?![\d:])"
#: 日期：2026-07-24 / 2026/7/24 / 2026.07.24
DATE = r"(?<!\d)\d{4}\s*[-/.]\s*\d{1,2}\s*[-/.]\s*\d{1,2}(?!\d)"
#: 中文日期：2026年7月24日
CN_DATE = r"\d{4}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?"
#: 门店/商品/批次码：S02 / P06 / SKU-12 / kb-1
CODE = r"(?<![A-Za-z0-9])[A-Za-z]{1,4}-?\d{1,4}(?![0-9])"

#: 一起保护：顺序有意义，先长后短，KB 编号优先
PROTECTED = re.compile(
    "|".join([KB_REF.pattern, DATE, CN_DATE, TIME, CODE]),
    re.IGNORECASE,
)
#: 普通数字，允许千分位与中英文逗号
NUMBER = re.compile(r"-?\d+(?:[,，]\d{3})*(?:\.\d+)?")


#: 金额类字段（渲染成两位小数）
MONEY_KEYS = (
    "net_revenue",
    "refund_amount",
    "amount",
    "revenue",
    "aov",
    "price",
    "unit_price",
    "total",
    "sales",
    "gross",
)
#: 计数类字段（渲染成整数）
COUNT_KEYS = ("orders", "qty", "count", "lines", "order_count", "rows")
#: 百分比字段
PERCENT_KEYS = ("share", "ratio", "percent", "pct")


@dataclass
class Token:
    raw: str
    value: float
    start: int
    end: int


def protected_spans(text: str) -> list[tuple[int, int]]:
    """时间、日期、编号、门店/商品码的位置：这些片段不许被数字规则改写。"""
    return [(match.start(), match.end()) for match in PROTECTED.finditer(text or "")]


def mask_protected(text: str) -> str:
    """把受保护片段抹成等长空格，长度不变，下标仍可用。"""
    if not text:
        return ""
    return PROTECTED.sub(lambda m: " " * len(m.group(0)), text)


def mask_kb_refs(text: str) -> str:
    """兼容旧名：现在保护的不只是 KB 编号，而是全部受保护片段。"""
    return mask_protected(text)


def tokens(text: str) -> list[Token]:
    """扫出可核对、可改写的数字；受保护片段（时间/日期/编号/码）不算数字。"""
    masked = mask_protected(text or "")
    found: list[Token] = []
    for match in NUMBER.finditer(masked):
        raw = match.group(0)
        try:
            value = float(raw.replace(",", "").replace("，", ""))
        except ValueError:
            continue
        found.append(Token(raw=raw, value=value, start=match.start(), end=match.end()))
    return found



def kb_ids(text: str) -> list[str]:
    """正文里点名的文档编号，带不带方括号都认。"""
    ids: list[str] = []
    for match in KB_REF.finditer(text or ""):
        doc_id = "KB-%03d" % int(match.group(1))
        if doc_id not in ids:
            ids.append(doc_id)
    return ids


def _variants(value: float) -> Iterable[float]:
    for candidate in (value, -value, round(value, 2), round(value, 1), round(value)):
        yield candidate
        yield round(candidate * 100, 2)  # 百分比写法
        yield round(candidate * 100, 1)
        yield round(candidate * 100)
        yield round(candidate / 100, 2)
    # 金额常被写成「万元」
    yield round(value / 10000, 2)


def _numeric_leaves(node: Any, key: str = "") -> Iterable[tuple[str, float]]:
    if isinstance(node, dict):
        for sub_key, sub_value in node.items():
            yield from _numeric_leaves(sub_value, str(sub_key))
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _numeric_leaves(item, key)
    elif isinstance(node, bool):
        return
    elif isinstance(node, (int, float)):
        yield key, float(node)
    elif isinstance(node, str):
        # 引用原文、工具返回里的文本片段，按普通文本取数
        for token in tokens(node):
            yield key, token.value


def classify(evidence: list[dict]) -> tuple[set[float], set[float]]:
    """从工具结果里分出（金额值, 计数值）。"""
    money: set[float] = set()
    counts: set[float] = set()
    for item in evidence or []:
        result = item.get("result") if isinstance(item, dict) else None
        if result is None:
            result = item
        for key, value in _numeric_leaves(result):
            lowered = key.lower()
            if any(word in lowered for word in PERCENT_KEYS):
                continue
            if any(word in lowered for word in MONEY_KEYS):
                money.add(round(value, 2))
            elif any(word in lowered for word in COUNT_KEYS):
                counts.add(round(value))
    return money, counts


def allowed_values(
    evidence: list[dict],
    citation_texts: Iterable[str] = (),
    questions: Iterable[str] = (),
    extra_values: Iterable[float] = (),
    pair_limit: int = 40,
) -> set[float]:
    """允许出现的数字集合：原始值 + 派生写法 + 两两比值/差值。"""
    base: list[float] = []
    for item in evidence or []:
        for _, value in _numeric_leaves(item):
            base.append(value)
    for text in citation_texts:
        base.extend(token.value for token in tokens(text))
    for text in questions:
        base.extend(token.value for token in tokens(text))
    base.extend(float(value) for value in extra_values)

    allowed: set[float] = set()
    for value in base:
        allowed.update(round(v, 2) for v in _variants(value))

    # 模型常自己算占比、涨幅、差额：只有当两个操作数都在证据里时才放行
    bounded = [round(value, 4) for value in base if abs(value) < 1e9][:pair_limit]
    for i, left in enumerate(bounded):
        for right in bounded[i + 1:]:
            for computed in (
                left - right,
                right - left,
                abs(left - right),
                left + right,
            ):
                allowed.add(round(computed, 2))
                allowed.add(round(computed, 1))
                allowed.add(round(computed))
            if right:
                ratio = left / right
                if abs(ratio) < 1000:
                    allowed.add(round(ratio, 4))
                    allowed.add(round(ratio * 100, 2))
                    allowed.add(round(ratio * 100, 1))
                    allowed.add(round(ratio * 100))
    return allowed


def matches(value: float, allowed: set[float], tolerance: float = 0.011) -> bool:
    if not allowed:
        return True
    return any(abs(value - candidate) <= tolerance for candidate in allowed)


def unmatched(text: str, allowed: set[float]) -> list[Token]:
    return [token for token in tokens(text) if not matches(token.value, allowed)]


def normalise(text: str, money: set[float], counts: set[float]) -> str:
    """统一写法：去掉千分位；金额补两位小数；计数保持整数；`¥` 换成「元」。

    受保护片段（时间 `14:00`、区间 `14:00-16:00`、日期 `2026-07-24`、
    编号 `KB-001`、门店/商品码 `S02`）整段跳过，交给原文，不做任何改写。
    """
    if not text:
        return text
    pieces: list[str] = []
    last = 0
    for match in PROTECTED.finditer(text):
        pieces.append(_normalise_segment(text[last:match.start()], money, counts))
        pieces.append(match.group(0))
        last = match.end()
    pieces.append(_normalise_segment(text[last:], money, counts))
    return "".join(pieces)


def _normalise_segment(segment: str, money: set[float], counts: set[float]) -> str:
    def replace(match: re.Match) -> str:
        raw = match.group(0)
        try:
            value = float(raw.replace(",", "").replace("，", ""))
        except ValueError:
            return raw
        if any(abs(value - item) <= 0.011 for item in money):
            return "%.2f" % value
        if any(abs(value - item) <= 0.011 for item in counts) and value == int(value):
            return "%d" % int(value)
        if "," in raw or "，" in raw:
            return raw.replace(",", "").replace("，", "")
        return raw

    return NUMBER.sub(replace, segment).replace("¥", "").replace("￥", "")


def summary_text(evidence: list[dict], limit: int = 1200) -> str:
    """给解释层看的「已核实事实」，只保留数字与短文本。"""
    try:
        return json.dumps(evidence, ensure_ascii=False)[:limit]
    except (TypeError, ValueError):
        return str(evidence)[:limit]
