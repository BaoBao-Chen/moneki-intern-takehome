# -*- coding: utf-8 -*-
"""口径声明起草器（离线工具，绝不进运行时）。

职责：
  1. 读旧/新两份口径手册（Markdown）与现有口径声明（TOML）；
  2. 结构化逐字段 diff 出"声明该改什么"，每条改动挂到手册小节依据
     （文件:行号 + 原文引用）；字符串 diff 仅作 fallback 保留；
  3. 影响预估：用旧、新两份声明在**临时库**里各跑一遍指标，给出区间内
     净额 / 退款 / 订单数 / 销量 / 客单价的对照与单条款归因。

边界（与运行时隔离）：
  - 本文件只被人从命令行直接执行，不被 kbqa.server / service / rebuild /
    任何 /api 链路 import；make test 不依赖本文件。
  - 标准库实现；kbqa 清洗层 / 查询层仅在需要跑影响预估时惰性复用，且只传
    显式 policy 对象，不读 KBQA_POLICY 环境变量。
  - 不调用大模型：没有 LLM Key 时出纯文本 diff + 人工可读摘要；即使配置了
    LLM_* 环境变量，也只做记录，不进入 build/run/test 计算路径。
  - 所有重建产物落在 VAR_DIR（默认工作区 ``敕神/_tmp/丙/var``），绝不写
    starter/var。

用法示例（在 starter/ 下）：

  python tools/draft_policy.py diff \
      --old-handbook ../knowledge_base/handbook/KB-002_指标口径手册_v2.md \
      --new-handbook ../knowledge_base/handbook/KB-001_指标口径手册_v3.md \
      --existing-policy kbqa/policy/v3.toml \
      --start 2026-06-01 --end 2026-06-30
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

# --------------------------------------------------------------------------- #
# 路径解析：全部相对本文件推导，代码里不写本机绝对路径。
# --------------------------------------------------------------------------- #

TOOL_DIR = Path(__file__).resolve().parent
STARTER_DIR = TOOL_DIR.parent
REPO_DIR = STARTER_DIR.parent
WORKSPACE_DIR = REPO_DIR.parent

DEFAULT_DATA_DIR = REPO_DIR / "data"
DEFAULT_KB_DIR = REPO_DIR / "knowledge_base"
DEFAULT_VAR_DIR = WORKSPACE_DIR / "敕神" / "_tmp" / "丙" / "var"

JUNE_START = "2026-06-01"
JUNE_END = "2026-06-30"

#: 去重键与日期格式在 v2/v3 之间未变；手册正文不逐条重述时沿用这套现行默认值。
DEFAULT_DEDUP_KEY = [
    "order_id", "date", "store_id", "product_id",
    "qty", "amount_cents", "payment",
]
DEFAULT_DATE_FORMATS = [
    {"pattern": "YYYY-MM-DD", "order": "ymd"},
    {"pattern": "YYYY/M/D", "order": "ymd"},
    {"pattern": "DD-MM-YYYY", "order": "dmy"},
]

_VERSION_RE = re.compile(r"[vV](\d+)")


# --------------------------------------------------------------------------- #
# 手册解析
# --------------------------------------------------------------------------- #


@dataclass
class Evidence:
    """一条手册依据：文件、行号、所在小节、原文引用。"""

    file: Path
    lineno: int
    section: str
    quote: str

    def render(self) -> str:
        quote = self.quote.replace("`", "").strip()
        return "%s:%d（%s）：%s" % (
            self.file.name, self.lineno, self.section, quote
        )


@dataclass
class Handbook:
    path: Path
    doc_id: str
    title: str
    version: Optional[str]
    lines: list[str]
    #: 行号(1-based) -> 小节标题
    sections: dict[int, str] = field(default_factory=dict)


def parse_handbook(path: Path) -> Handbook:
    raw_lines = path.read_text(encoding="utf-8").splitlines()
    meta: dict[str, str] = {}
    body_start = 0
    if raw_lines and raw_lines[0].strip() == "---":
        close = None
        for i in range(1, len(raw_lines)):
            if raw_lines[i].strip() == "---":
                close = i
                break
        if close is not None:
            for raw in raw_lines[1:close]:
                if ":" in raw:
                    key, _, value = raw.partition(":")
                    meta[key.strip()] = value.strip().strip('"').strip("'")
            body_start = close + 1
    body = raw_lines[body_start:]

    sections: dict[int, str] = {}
    current = "前言"
    for offset, line in enumerate(body):
        lineno = body_start + offset + 1
        heading = re.match(r"^##\s+(.*)$", line)
        if heading:
            current = heading.group(1).strip()
        sections[lineno] = current
    title = meta.get("title") or next(
        (line.lstrip("# ").strip() for line in body if line.startswith("# ")),
        path.stem,
    )
    version_match = _VERSION_RE.search(title)
    version = ("v" + version_match.group(1)) if version_match else None
    return Handbook(
        path=path,
        doc_id=meta.get("doc_id", ""),
        title=title,
        version=version,
        lines=raw_lines,
        sections=sections,
    )


def _handbook_signature(hb: Handbook) -> str:
    """手册元信息 + 正文签名；两份签名不同即视为存在实质文字差异。"""
    body = "\n".join(line.strip() for line in hb.lines if line.strip())
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    return "%s|%s|%s" % (hb.doc_id, hb.version or "", digest)


# --------------------------------------------------------------------------- #
# 条款探测：从手册正文读出口径取值；识别不到时返回 None，由调用方回退。
# --------------------------------------------------------------------------- #


@dataclass
class DetectResult:
    value: Optional[Any]
    evidence: Optional[Evidence]


def _evidence_for(handbook: Handbook, lineno: int) -> Evidence:
    return Evidence(
        file=handbook.path,
        lineno=lineno,
        section=handbook.sections.get(lineno, ""),
        quote=handbook.lines[lineno - 1].strip().strip("*#`"),
    )


def _detect_refund(handbook: Handbook) -> DetectResult:
    # 模式按特异性排序：先命中高优先级模式的行作为依据行。
    # 注意：“退款金额 = 退款行金额之和的绝对值”只是退款额定义，不代表退款计入净额，
    # 不能作为 true 信号。
    true_patterns = [
        re.compile(r"销售行金额之和\s*\+\s*退款行金额之和"),
        re.compile(r"退款计入净额"),
        re.compile(r"退款计入营业额"),
    ]
    false_patterns = [
        re.compile(r"退款(行)?不计入(营业额|净额)"),
        re.compile(r"退款行[^\n]*清洗阶段直接剔除"),
        re.compile(r"负金额行[^\n]*剔除"),
        re.compile(r"amount\s*小于\s*0\s*的退款行"),
    ]
    for pat in true_patterns:
        for lineno, line in enumerate(handbook.lines, start=1):
            if pat.search(line):
                return DetectResult(True, _evidence_for(handbook, lineno))
    for pat in false_patterns:
        for lineno, line in enumerate(handbook.lines, start=1):
            if pat.search(line):
                return DetectResult(False, _evidence_for(handbook, lineno))
    return DetectResult(None, None)


def _detect_empty_amount(handbook: Handbook) -> DetectResult:
    drop_hit: Optional[int] = None
    backfill_hit: Optional[int] = None
    for lineno, line in enumerate(handbook.lines, start=1):
        if drop_hit is None and (
            "不回填" in line or ("为空" in line and "剔除" in line and "回填" not in line)
        ):
            drop_hit = lineno
        if backfill_hit is None and "回填" in line and "不回填" not in line:
            backfill_hit = lineno
    if backfill_hit and drop_hit is None:
        return DetectResult("backfill", _evidence_for(handbook, backfill_hit))
    if drop_hit:
        return DetectResult("drop", _evidence_for(handbook, drop_hit))
    return DetectResult(None, None)


def _detect_aov_denominator(handbook: Handbook) -> DetectResult:
    distinct_pats = [re.compile(r"有效订单数"), re.compile(r"不同\s*`?order_id`?")]
    detail_pats = [re.compile(r"明细行数")]
    distinct_hit: Optional[int] = None
    detail_hit: Optional[int] = None
    for lineno, line in enumerate(handbook.lines, start=1):
        if distinct_hit is None and any(p.search(line) for p in distinct_pats):
            distinct_hit = lineno
        if detail_hit is None and any(p.search(line) for p in detail_pats):
            detail_hit = lineno
    if distinct_hit and detail_hit is None:
        return DetectResult("distinct_valid_orders", _evidence_for(handbook, distinct_hit))
    if detail_hit and distinct_hit is None:
        return DetectResult("detail_rows", _evidence_for(handbook, detail_hit))
    if distinct_hit:
        return DetectResult("distinct_valid_orders", _evidence_for(handbook, distinct_hit))
    return DetectResult(None, None)


DETECTORS = {
    "refund.refund_in_net": _detect_refund,
    "empty_amount.mode": _detect_empty_amount,
    "aov.denominator": _detect_aov_denominator,
}

CLAUSE_LABELS = {
    "refund.refund_in_net": "退款是否计入净额",
    "empty_amount.mode": "空金额行处理",
    "aov.denominator": "客单价分母",
    "dedup.key": "去重判据字段",
    "date_formats": "日期格式",
}


# --------------------------------------------------------------------------- #
# 声明（TOML）读写
# --------------------------------------------------------------------------- #


def load_policy_dict(path: Path) -> dict[str, Any]:
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    return _normalize_policy(data)


def _normalize_policy(data: dict[str, Any]) -> dict[str, Any]:
    refund = data.get("refund", {})
    empty = data.get("empty_amount", {})
    aov = data.get("aov", {})
    dedup = data.get("dedup", {})
    meta = data.get("meta", {})
    formats = data.get("date_formats", [])
    return {
        "meta": {
            "version": str(meta.get("version", "")),
            "handbook_doc_id": str(meta.get("handbook_doc_id", "")),
            "handbook_version": str(meta.get("handbook_version", "")),
        },
        "refund": {"refund_in_net": bool(refund.get("refund_in_net"))},
        "empty_amount": {"mode": str(empty.get("mode", ""))},
        "aov": {"denominator": str(aov.get("denominator", ""))},
        "dedup": {"key": [str(x) for x in dedup.get("key", [])]},
        "date_formats": [
            {"pattern": str(f.get("pattern", "")), "order": str(f.get("order", ""))}
            for f in formats
        ],
    }


def _fallback(base: Optional[dict[str, Any]], dotted: str) -> Any:
    if not base:
        return None
    if "." not in dotted:
        return base.get(dotted)
    table, _, field = dotted.partition(".")
    return base.get(table, {}).get(field)


def draft_policy(handbook: Handbook, fallback: Optional[dict[str, Any]]) -> dict[str, Any]:
    """按手册探测结果起草一份声明；探测不到的条款回退到 fallback。"""
    meta_version = handbook.version or ""
    policy: dict[str, Any] = {
        "meta": {
            "version": meta_version,
            "handbook_doc_id": handbook.doc_id,
            "handbook_version": meta_version,
        },
        "refund": {"refund_in_net": None},
        "empty_amount": {"mode": None},
        "aov": {"denominator": None},
        "dedup": {"key": list(_fallback(fallback, "dedup.key") or DEFAULT_DEDUP_KEY)},
        "date_formats": [dict(f) for f in (
            _fallback(fallback, "date_formats") or DEFAULT_DATE_FORMATS
        )],
    }
    for dotted, detect in DETECTORS.items():
        result = detect(handbook)
        value = result.value
        if value is None:
            value = _fallback(fallback, dotted)
        if value is None:
            raise SystemExit(
                "无法从手册 %s 探测条款 %s，且没有可回退的现行声明；"
                "请在命令行显式提供 --old-policy / --new-policy。" % (handbook.path.name, dotted)
            )
        table, _, field = dotted.partition(".")
        policy[table][field] = value
    return policy


def emit_toml(policy: dict[str, Any]) -> str:
    lines: list[str] = []
    meta = policy["meta"]
    lines.append("[meta]")
    lines.append('version = "%s"' % meta["version"])
    lines.append('handbook_doc_id = "%s"' % meta["handbook_doc_id"])
    lines.append('handbook_version = "%s"' % meta["handbook_version"])
    lines.append("")
    lines.append("[refund]")
    lines.append("refund_in_net = %s" % str(policy["refund"]["refund_in_net"]).lower())
    lines.append("")
    lines.append("[empty_amount]")
    lines.append('mode = "%s"' % policy["empty_amount"]["mode"])
    lines.append("")
    lines.append("[aov]")
    lines.append('denominator = "%s"' % policy["aov"]["denominator"])
    lines.append("")
    lines.append("[dedup]")
    key = ", ".join('"%s"' % f for f in policy["dedup"]["key"])
    lines.append("key = [%s]" % key)
    lines.append("")
    for fmt in policy["date_formats"]:
        lines.append("[[date_formats]]")
        lines.append('pattern = "%s"' % fmt["pattern"])
        lines.append('order = "%s"' % fmt["order"])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# --------------------------------------------------------------------------- #
# 结构化 diff
# --------------------------------------------------------------------------- #


@dataclass
class Change:
    key: str
    old: Any
    new: Any
    evidence_new: Optional[Evidence] = None
    evidence_old: Optional[Evidence] = None


def _flatten(policy: dict[str, Any]) -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for table, body in policy.items():
        if isinstance(body, dict):
            for field, value in body.items():
                flat["%s.%s" % (table, field)] = value
        else:
            flat[table] = body
    # 日期格式归一为可比较的元组列表
    flat["date_formats"] = [
        (f["pattern"], f["order"]) for f in policy["date_formats"]
    ]
    return flat


def diff_policies(old: dict[str, Any], new: dict[str, Any]) -> list[Change]:
    old_flat, new_flat = _flatten(old), _flatten(new)
    changes: list[Change] = []
    for key in sorted(set(old_flat) | set(new_flat)):
        ov, nv = old_flat.get(key), new_flat.get(key)
        if ov == nv:
            continue
        changes.append(Change(key=key, old=ov, new=nv))
    return changes


def attach_evidence(changes: list[Change], old_hb: Handbook, new_hb: Handbook) -> None:
    """给每条改动挂新手册依据与旧手册对照。"""
    for change in changes:
        detector = DETECTORS.get(change.key)
        if detector is None:
            continue
        old_res = detector(old_hb)
        new_res = detector(new_hb)
        change.evidence_old = old_res.evidence
        change.evidence_new = new_res.evidence


def _toml_source_evidence(path: Optional[Path], dotted_key: str) -> Optional[Evidence]:
    """显式 TOML 兜底路线：手册探测不到依据时，把条款值溯源到 TOML 文件内对应行。"""
    if path is None:
        return None
    table, _, field = dotted_key.partition(".")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    in_table = False
    for lineno, text in enumerate(lines, start=1):
        stripped = text.strip()
        if stripped.startswith("["):
            in_table = stripped == "[%s]" % table
            continue
        if in_table and re.match(r"^%s\s*=" % re.escape(field), stripped):
            return Evidence(
                file=path, lineno=lineno,
                section="显式 TOML 兜底声明", quote=stripped,
            )
    return None


# --------------------------------------------------------------------------- #
# 影响预估（临时库双跑 + 单条款归因）
# --------------------------------------------------------------------------- #


def _import_kbqa():
    if str(STARTER_DIR) not in sys.path:
        sys.path.insert(0, str(STARTER_DIR))
    from kbqa.cleaning import build_clean_db  # type: ignore
    from kbqa.policy import load_policy  # type: ignore
    from kbqa.tools import DataTools  # type: ignore

    return build_clean_db, load_policy, DataTools


METRIC_FIELDS = ("net_revenue", "refund_amount", "orders", "aov", "qty")
METRIC_LABELS = {
    "net_revenue": "净额(元)",
    "refund_amount": "退款金额(元)",
    "orders": "订单数",
    "aov": "客单价(元)",
    "qty": "销量(件)",
}


def _run_one(
    policy_path: Path,
    source_db: Path,
    clean_db: Path,
    start: str,
    end: str,
    store_id: Optional[str],
) -> dict[str, Any]:
    build_clean_db, load_policy, DataTools = _import_kbqa()
    policy = load_policy(policy_path)
    build_clean_db(source_db, clean_db, policy=policy)
    tools = DataTools(clean_db, policy)
    metrics = tools.query_metrics(start, end, store_id)
    return {
        "metrics": metrics,
        "valid_rows": tools.valid_sales_rows(),
        "cleaning_report": tools.cleaning_report(),
    }


def _write_policy(policy: dict[str, Any], target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(emit_toml(policy), encoding="utf-8")
    return target


def estimate_impact(
    old_policy: dict[str, Any],
    new_policy: dict[str, Any],
    changes: list[Change],
    data_dir: Path,
    var_dir: Path,
    start: str,
    end: str,
    store_id: Optional[str],
) -> dict[str, Any]:
    source_db = data_dir / "pos.db"
    old_toml = _write_policy(old_policy, var_dir / "old" / "policy.toml")
    new_toml = _write_policy(new_policy, var_dir / "new" / "policy.toml")

    old_run = _run_one(old_toml, source_db, var_dir / "old" / "clean.db", start, end, store_id)
    new_run = _run_one(new_toml, source_db, var_dir / "new" / "clean.db", start, end, store_id)

    attribution: list[dict[str, Any]] = []
    attr_index = 0
    for change in changes:
        if change.key not in DETECTORS:
            continue
        attr_policy = _flatten_to_policy(old_policy, change.key, change.new)
        attr_index += 1
        attr_dir = var_dir / ("attr_%d" % attr_index)
        attr_toml = _write_policy(attr_policy, attr_dir / "policy.toml")
        attr_run = _run_one(
            attr_toml, source_db, attr_dir / "clean.db", start, end, store_id,
        )
        row: dict[str, Any] = {"clause": change.key, "label": CLAUSE_LABELS.get(change.key, change.key)}
        for field in ("net_revenue", "refund_amount", "orders", "qty"):
            row[field] = round(
                attr_run["metrics"][field] - old_run["metrics"][field], 2
            )
        attribution.append(row)

    return {"old": old_run, "new": new_run, "attribution": attribution}


def _flatten_to_policy(base: dict[str, Any], dotted: str, value: Any) -> dict[str, Any]:
    import copy

    policy = copy.deepcopy(base)
    table, _, field = dotted.partition(".")
    policy[table][field] = value
    return policy


# --------------------------------------------------------------------------- #
# 报告渲染
# --------------------------------------------------------------------------- #


def _fmt_metric(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return "%.2f" % value
    return str(value)


META_KEYS = {"meta.version", "meta.handbook_doc_id", "meta.handbook_version"}


def render_report(args: argparse.Namespace, old_policy: dict[str, Any],
                  new_policy: dict[str, Any], changes: list[Change],
                  old_hb: Handbook, new_hb: Handbook,
                  impact: Optional[dict[str, Any]],
                  existing_policy: Optional[dict[str, Any]],
                  var_dir: Path, missed: bool = False) -> str:
    out: list[str] = []
    line = out.append

    line("口径声明起草器 · 建议 diff 报告")
    line("=" * 60)
    line("旧手册：%s（%s）" % (old_hb.path.name, old_hb.doc_id or "?"))
    line("新手册：%s（%s）" % (new_hb.path.name, new_hb.doc_id or "?"))
    line("区间：%s ~ %s%s" % (args.start, args.end,
                            "，门店 %s" % args.store if args.store else "，全店"))
    llm_present = all(
        os.environ.get(k) for k in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL")
    )
    line("大模型：未接入本工具；diff 与摘要均为本地纯文本。LLM Key 环境：%s（仅记录，不进计算路径）"
         % ("已配置" if llm_present else "未配置"))
    if impact:
        line("临时库：%s" % var_dir)
    line("")

    if missed:
        line("【告警 · 漏检风险，退出码非 0】")
        line("  两份手册存在实质文字差异，但条款探测结果为 0 条口径变更；")
        line("  当前草稿可能没有反映新口径，双跑差值全 0 不代表口径一致。")
        line("  可能原因：手册句式超出关键词识别范围。处置顺序：")
        line("    1. 人工核对新旧手册：本次通知涉及的每条条款都应出现在下面的人审摘要里，缺失即漏检；")
        line("    2. 改用 --old-policy / --new-policy 显式指定两份声明 TOML 再跑；")
        line("    3. 仍不一致时人工编写声明，不要把本草稿当成已对齐、不得落地。")
        line("")

    caliber_changes = [c for c in changes if c.key not in META_KEYS]
    meta_changes = [c for c in changes if c.key in META_KEYS]

    # 1. 人审摘要：口径条款每条三行以内；元信息单列一行。
    line("【建议 diff · 人审摘要】（口径条款 %d 条，元信息 %d 条）"
         % (len(caliber_changes), len(meta_changes)))
    if not changes:
        line("  旧、新声明一致，无需改稿。")
    for idx, change in enumerate(caliber_changes, start=1):
        label = CLAUSE_LABELS.get(change.key, change.key)
        line("  %d. %s（%s）：%s → %s" % (idx, label, change.key, change.old, change.new))
        if change.evidence_new:
            line("      依据（新）：%s" % change.evidence_new.render())
        if change.evidence_old:
            line("      对照（旧）：%s" % change.evidence_old.render())
    if meta_changes:
        bits = ["%s %s→%s" % (c.key.split(".")[1], c.old, c.new) for c in meta_changes]
        line("  元信息随手册更新：%s。" % "；".join(bits))
    unchanged = [
        CLAUSE_LABELS.get(k, k) for k in
        ("dedup.key", "date_formats")
        if _flatten(old_policy).get(k) == _flatten(new_policy).get(k)
    ]
    if unchanged:
        line("  未变化：%s。" % "、".join(unchanged))
    line("")

    # 2. 影响预估对照。
    if impact:
        om, nm = impact["old"]["metrics"], impact["new"]["metrics"]
        line("【影响预估 · 双跑对照】（临时库重建，同一源库、同一区间）")
        line("  %-14s %12s %12s %12s" % ("指标", "旧声明", "新声明", "差值(新-旧)"))
        for field in METRIC_FIELDS:
            delta = None if om[field] is None or nm[field] is None else round(nm[field] - om[field], 2)
            line("  %-14s %12s %12s %12s" % (
                METRIC_LABELS[field], _fmt_metric(om[field]), _fmt_metric(nm[field]),
                ("%+.2f" % delta) if delta is not None else "—",
            ))
        line("  清洗保留行：旧 %d / 新 %d" % (
            impact["old"]["valid_rows"], impact["new"]["valid_rows"]))
        line("")

        line("【差异归因 · 单条款翻转（相对旧声明）】")
        if impact["attribution"]:
            line("  %-22s %10s %10s %8s %8s" % ("条款", "净额Δ", "退款Δ", "订单Δ", "销量Δ"))
            for row in impact["attribution"]:
                line("  %-22s %+10.2f %+10.2f %+8d %+8d" % (
                    row["label"], row["net_revenue"], row["refund_amount"],
                    row["orders"], row["qty"],
                ))
            line("  注：客单价是派生指标（净额 ÷ 分母），不单列归因；条款间如有交互，以双跑对照为准。")
        else:
            line("  无可归因的条款改动。")
        line("")

    # 3. 草稿与现行声明一致性核对。
    if existing_policy is not None:
        existing_changes = diff_policies(new_policy, existing_policy)
        line("【草稿 vs 现行声明】（%s）" % args.existing_policy)
        if not existing_changes:
            line("  草稿与现行声明逐字段一致。")
        else:
            for change in existing_changes:
                line("  - %s：草稿 %s / 现行 %s" % (change.key, change.old, change.new))
        line("")

    # 4. fallback：原始文本 diff。
    old_text = emit_toml(old_policy)
    new_text = emit_toml(new_policy)
    text_diff = list(difflib.unified_diff(
        old_text.splitlines(), new_text.splitlines(),
        fromfile="old_policy.toml", tofile="new_policy.toml", lineterm="",
    ))
    if text_diff:
        line("【原始文本 diff（fallback）】")
        line("  " + "\n  ".join(text_diff))
        line("")

    line("【边界说明】")
    line("  - 本工具为离线起草辅助：探测结果与归因需人工复核后再落声明；")
    line("  - 废止手册回放走清洗层直建库，不经过现行重建哨兵（与 v2 回放约定一致）；")
    line("  - 临时库目录可被 --var-dir / VAR_DIR 覆盖；不会写入 starter/var。")
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #


def _resolve_dir(env_name: str, flag: Optional[str], default: Path) -> Path:
    raw = flag or os.environ.get(env_name)
    return Path(raw).expanduser().resolve() if raw else default.resolve()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="口径声明起草器（离线，不进运行时）")
    sub = parser.add_subparsers(dest="command", required=True)
    diff_cmd = sub.add_parser("diff", help="对比旧/新手册，产出建议 diff 与影响预估")
    diff_cmd.add_argument("--old-handbook", required=True, type=Path)
    diff_cmd.add_argument("--new-handbook", required=True, type=Path)
    diff_cmd.add_argument("--existing-policy", type=Path,
                          help="现行在库声明（一致性核对用）")
    diff_cmd.add_argument("--old-policy", type=Path,
                          help="显式旧声明 TOML；缺省从旧手册起草")
    diff_cmd.add_argument("--new-policy", type=Path,
                          help="显式新声明 TOML；缺省从新手册起草")
    diff_cmd.add_argument("--data-dir", type=Path)
    diff_cmd.add_argument("--kb-dir", type=Path)
    diff_cmd.add_argument("--var-dir", type=Path)
    diff_cmd.add_argument("--start", default=JUNE_START)
    diff_cmd.add_argument("--end", default=JUNE_END)
    diff_cmd.add_argument("--store", default=None)
    diff_cmd.add_argument("--out", type=Path, help="报告落盘路径（同时打印到 stdout）")
    diff_cmd.add_argument("--no-impact", action="store_true",
                           help="只出 diff，不重建临时库、不跑指标")
    args = parser.parse_args(argv)

    if args.command != "diff":
        parser.error("未知子命令：%s" % args.command)

    old_hb = parse_handbook(args.old_handbook)
    new_hb = parse_handbook(args.new_handbook)

    existing_policy = None
    if args.existing_policy:
        existing_policy = load_policy_dict(args.existing_policy)

    if args.old_policy:
        old_policy = load_policy_dict(args.old_policy)
    else:
        old_policy = draft_policy(old_hb, existing_policy)
    if args.new_policy:
        new_policy = load_policy_dict(args.new_policy)
    else:
        new_policy = draft_policy(new_hb, existing_policy)

    changes = diff_policies(old_policy, new_policy)
    attach_evidence(changes, old_hb, new_hb)
    # 兜底路线（显式 TOML）：手册句式探测不到依据时，回退引用 TOML 文件内
    # 对应行，保证人审摘要的「依据（新）/对照（旧）」溯源不断环。
    for change in changes:
        if change.evidence_new is None:
            change.evidence_new = _toml_source_evidence(args.new_policy, change.key)
        if change.evidence_old is None:
            change.evidence_old = _toml_source_evidence(args.old_policy, change.key)

    # 漏检告警：手册有实质差异，但一条条款都没探测到，且不是双显式 TOML 兜底路线。
    old_explicit = args.old_policy is not None
    new_explicit = args.new_policy is not None
    handbooks_differ = _handbook_signature(old_hb) != _handbook_signature(new_hb)
    caliber_changes = [c for c in changes if c.key not in META_KEYS]
    missed = (
        handbooks_differ
        and not caliber_changes
        and not (old_explicit and new_explicit)
    )

    data_dir = _resolve_dir("DATA_DIR", args.data_dir, DEFAULT_DATA_DIR)
    _kb_dir = _resolve_dir("KB_DIR", args.kb_dir, DEFAULT_KB_DIR)
    var_dir = _resolve_dir("VAR_DIR", args.var_dir, DEFAULT_VAR_DIR)

    impact: Optional[dict[str, Any]] = None
    if not args.no_impact:
        impact = estimate_impact(
            old_policy, new_policy, changes, data_dir, var_dir,
            args.start, args.end, args.store,
        )

    report = render_report(args, old_policy, new_policy, changes,
                           old_hb, new_hb, impact, existing_policy, var_dir,
                           missed=missed)
    print(report)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report, encoding="utf-8")
    return 2 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
