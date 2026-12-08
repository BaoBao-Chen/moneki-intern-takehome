# -*- coding: utf-8 -*-
"""知识库健康检查（只读）。

六类检查（每条结论都给出级别、定位、判断依据与建议动作）：

  ① 版本链完整性：``superseded_by`` 指向的 doc_id 是否存在、生效日期是否单调。
  ② 同主题现行文档数字冲突：只提示“可疑对”，不做语义裁决。
  ③ 孤儿文档：无 KB 编号，或未被任何文档/清单交叉引用。
  ④ 状态与生效日期一致性：现行但尚未生效；已被取代却仍标现行。
  ⑤ doc_id 重复。
  ⑥ 格式与编码可读性：非 UTF-8 字节、HTML 标签空壳、表格结构断裂、外文原件。

本模块全程**只读**：只遍历 ``KB_DIR`` 读取字节与文本，不写 ``knowledge_base/``，
也不向 ``var/`` 以外的任何仓库文件落盘。路径与“今天”都走环境变量
（``KB_DIR``、``TODAY``，见 ``config.py``），换数据目录或知识库目录后照常可用。

用法::

    python -m kbqa.doctor            # 打印分级清单（error / warn / info）
    python -m kbqa.doctor --json     # 机器可读 JSON
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional

from . import config, loader

#: 检查项编号与名称，顺序即报告展示顺序。
CHECKS: dict[str, str] = {
    "chain": "① 版本链完整性",
    "conflict": "② 同主题现行文档数字冲突",
    "orphan": "③ 孤儿文档",
    "status_date": "④ 状态与生效日期一致性",
    "duplicate": "⑤ doc_id 重复",
    "format": "⑥ 格式与编码可读性",
}

#: 这些类型天然“一店一份/一人一份”，标题主词相同不构成口径冲突，
#: 不纳入 ② 的同主题分组（规则依据写在验证记录里）。
_SKIP_CONFLICT_TYPES = {"门店档案"}

#: 正文里抽取数字用的片段：金额（元/块/CNY/¥）与带单位的数量。
_AMOUNT = re.compile(r"(\d+(?:\.\d+)?)\s*(?:元|块|CNY|¥)")
_PLAIN_NUMBER = re.compile(r"(\d+(?:\.\d+)?)\s*(?:天|日|笔|次|件|份|折|小时|分钟|%)")
_DOC_ID_REF = re.compile(r"KB-\d{3}")
_CJK_RUN = re.compile(r"[一-鿿]+")
_VERSION = re.compile(r"v\d+", re.IGNORECASE)
_YEAR = re.compile(r"20\d{2}")
_STORE_CODE = re.compile(r"S\d{2}")
_TABLE_SEP = re.compile(r"^\s*\|?[\s:|-]+\|[\s:|-]*$")


@dataclass(frozen=True)
class Finding:
    """一条检查结论。"""

    level: str
    check_id: str
    location: str
    basis: str
    suggestion: str

    @property
    def check_name(self) -> str:
        return CHECKS[self.check_id]

    def as_dict(self) -> dict:
        return {
            "level": self.level,
            "check": self.check_id,
            "check_name": self.check_name,
            "location": self.location,
            "basis": self.basis,
            "suggestion": self.suggestion,
        }


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)

    def add(
        self,
        level: str,
        check_id: str,
        location: str,
        basis: str,
        suggestion: str,
    ) -> None:
        self.findings.append(Finding(level, check_id, location, basis, suggestion))

    def counts(self) -> dict[str, int]:
        counts = {"error": 0, "warn": 0, "info": 0}
        for finding in self.findings:
            counts[finding.level] += 1
        return counts

    def by_level(self, level: str) -> list[Finding]:
        return [f for f in self.findings if f.level == level]

    def render(self) -> str:
        lines: list[str] = []
        counts = self.counts()
        lines.append(
            "知识库健康检查：error=%d warn=%d info=%d（共 %d 条）"
            % (counts["error"], counts["warn"], counts["info"], len(self.findings))
        )
        for level in ("error", "warn", "info"):
            items = self.by_level(level)
            if not items:
                continue
            lines.append("")
            lines.append("== %s（%d） ==" % (level.upper(), len(items)))
            for finding in items:
                lines.append(
                    "[%s] %s | 定位：%s"
                    % (finding.check_id, finding.check_name, finding.location)
                )
                lines.append("    依据：%s" % finding.basis)
                lines.append("    建议：%s" % finding.suggestion)
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 读取与解码
# --------------------------------------------------------------------------- #


def _rel(kb_dir: Path, path: Path) -> str:
    try:
        return path.relative_to(kb_dir).as_posix()
    except ValueError:
        return str(path)


def _decode(raw: bytes) -> tuple[str, str, Optional[str]]:
    """返回 (文本, 实际编码, 解码错误说明)；两种编码都失败时错误说明非空。"""
    try:
        return raw.decode("utf-8"), "utf-8", None
    except UnicodeDecodeError:
        pass
    try:
        return raw.decode("gb18030"), "gb18030", None
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace"), "binary", (
            "字节既不能按 UTF-8 解码，也不能按 GB18030 解码"
        )


def _filename_id(path: Path) -> Optional[str]:
    match = loader._DOC_ID.match(path.name)
    return match.group(1) if match else None


def _yaml_doc_id(path: Path, text: str) -> Optional[str]:
    if path.suffix.lower() != ".md":
        return None
    meta, _ = loader.parse_front_matter(text)
    value = str(meta.get("doc_id") or "").strip()
    return value or None


# --------------------------------------------------------------------------- #
# 各检查项
# --------------------------------------------------------------------------- #


def _check_chain(
    report: Report, kb_dir: Path, documents: list[loader.Document]
) -> None:
    """① 版本链完整性。"""
    by_id = {doc.doc_id: doc for doc in documents}
    for doc in documents:
        if not doc.superseded_by:
            continue
        location = "%s（%s）" % (doc.doc_id, _rel(kb_dir, doc.path))
        target = by_id.get(doc.superseded_by)
        if target is None:
            report.add(
                "error",
                "chain",
                location,
                "superseded_by 指向 %s，但库内不存在该 doc_id，版本链断链。" % doc.superseded_by,
                "核对取代编号是否写错，或补登目标现行文档。",
            )
            continue
        if (
            doc.effective_from
            and target.effective_from
            and doc.effective_from > target.effective_from
        ):
            report.add(
                "error",
                "chain",
                location,
                "生效日期不单调：被取代者 %s 生效于 %s，晚于取代者 %s 的 %s。"
                % (doc.doc_id, doc.effective_from, target.doc_id, target.effective_from),
                "核对两份文档的生效日期与状态标注。",
            )
            continue
        report.add(
            "info",
            "chain",
            location,
            "版本链完整：%s（%s）→ %s（%s），生效日期 %s ≤ %s，属合法新旧版本共存。"
            % (
                doc.doc_id,
                doc.status,
                target.doc_id,
                target.status,
                doc.effective_from,
                target.effective_from,
            ),
            "无需处理；历史版本按时效链保留在原位。",
        )


def _topic_key(doc: loader.Document) -> tuple[str, str]:
    """同主题判定键：类型相同 + 标题主词相同。

    主词取标题中第一段连续中文；剔除版本号（v1/v2）、年份、门店编号（S01）、
    标点与空白后比较。规则可复述：键 = (doc_type, 中文主词)。
    """
    head = _VERSION.sub("", doc.title)
    head = _YEAR.sub("", head)
    head = _STORE_CODE.sub("", head)
    runs = _CJK_RUN.findall(head)
    headword = runs[0] if runs else head.strip().lower()
    return (doc.doc_type, headword)


def _number_snippets(doc: loader.Document) -> list[str]:
    """抽取文档里的金额/数量片段，供同主题对照时列出“具体数字对”。"""
    snippets: list[str] = []
    for line_no, line in enumerate(doc.text.splitlines(), start=1):
        for pattern in (_AMOUNT, _PLAIN_NUMBER):
            for match in pattern.finditer(line):
                snippets.append("%s@行%d" % (match.group(1), line_no))
    return snippets[:5]


def _check_conflict(report: Report, documents: list[loader.Document]) -> None:
    """② 同主题现行文档数字冲突（只提示可疑对，不裁决语义）。"""
    groups: dict[tuple[str, str], list[loader.Document]] = {}
    for doc in documents:
        if doc.status != "现行" or doc.doc_type in _SKIP_CONFLICT_TYPES:
            continue
        groups.setdefault(_topic_key(doc), []).append(doc)

    for (doc_type, headword), members in groups.items():
        if len(members) < 2:
            continue
        location = "、".join(doc.doc_id for doc in members)
        numbers = {
            doc.doc_id: ", ".join(_number_snippets(doc)) or "未抽到数字" for doc in members
        }
        detail = "；".join("%s：%s" % (doc_id, snippet) for doc_id, snippet in numbers.items())
        report.add(
            "warn",
            "conflict",
            location,
            "同类型（%s）且标题主词相同（%s）的两篇现行文档，数字表述需人工复核；"
            "doctor 只做可疑提示，不做语义裁决。%s" % (doc_type, headword, detail),
            "人工比对两份文档的适用范围与口径，确认是否新旧版本混存或口径已调整。",
        )


def _check_orphan(
    report: Report,
    kb_dir: Path,
    documents: list[loader.Document],
    raw_files: list[Path],
) -> None:
    """③ 孤儿文档：无编号文件；未被任何文档交叉引用的 KB 文档。"""
    referenced: set[str] = set()
    for doc in documents:
        referenced.update(_DOC_ID_REF.findall(doc.text))
        if doc.superseded_by:
            referenced.add(doc.superseded_by)

    for doc in documents:
        if doc.doc_id in referenced:
            continue
        report.add(
            "info",
            "orphan",
            "%s（%s）" % (doc.doc_id, _rel(kb_dir, doc.path)),
            "正文与元数据中都没有发现指向本文档的交叉引用；通知/周报类短期文档本就不被引用，"
            "此处仅作台账核对线索，不判定为问题。",
            "若该文档确已失效，按归档流程处理；仍在使用则保留。",
        )

    for path in raw_files:
        if loader.load_document(path) is None:
            report.add(
                "info",
                "orphan",
                _rel(kb_dir, path),
                "文件名与 YAML 头都没有 KB 编号；按知识库 README 约定，目录说明类文件不编号、不入索引。",
                "保留为目录说明即可，不需要补编号。",
            )


def _check_status_date(
    report: Report, kb_dir: Path, documents: list[loader.Document], today: date
) -> None:
    """④ 状态与生效日期一致性。"""
    for doc in documents:
        location = "%s（%s）" % (doc.doc_id, _rel(kb_dir, doc.path))
        if doc.superseded_by and doc.status == "现行":
            report.add(
                "error",
                "status_date",
                location,
                "已被 %s 取代（superseded_by），状态却仍标“现行”，元数据自相矛盾。"
                % doc.superseded_by,
                "把状态改为“已废止”，或核对取代链标注是否有误。",
            )
        if doc.status == "现行" and doc.effective_from and doc.effective_from > today:
            report.add(
                "warn",
                "status_date",
                location,
                "现行文档生效日期 %s 晚于今天 %s，当前时点不应被引用为现行口径。"
                % (doc.effective_from, today),
                "确认生效日期是否填错；未生效前检索/作答不应引用该文档。",
            )


def _check_duplicate(report: Report, raw_files: list[Path]) -> None:
    """⑤ doc_id 重复。"""
    id_files: dict[str, list[Path]] = {}
    for path in raw_files:
        text, _, _ = _decode(path.read_bytes())
        doc_id = _filename_id(path) or _yaml_doc_id(path, text)
        if doc_id:
            id_files.setdefault(doc_id, []).append(path)
    for doc_id, paths in sorted(id_files.items()):
        if len(paths) < 2:
            continue
        report.add(
            "error",
            "duplicate",
            doc_id,
            "同一 doc_id 出现在 %d 个文件：%s。"
            % (len(paths), "、".join(p.name for p in paths)),
            "保留一份正本，其余改名或归档；编号不得复用。",
        )


def _html_visible_text(text: str) -> str:
    parser = loader._VisibleText()
    parser.feed(text)
    parser.close()
    return parser.text()


def _table_breaks(path: Path, text: str) -> list[dict[str, str]]:
    """扫描 markdown 表格：表头/分隔行列数不一致，或数据行列数与表头不符。"""
    breaks: list[dict[str, str]] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if (
            "|" in lines[i]
            and i + 1 < len(lines)
            and _TABLE_SEP.match(lines[i + 1])
        ):
            header_line = i + 1
            header_cols = _split_cols(lines[i])
            sep_cols = _split_cols(lines[i + 1])
            j = i + 2
            row_problems: list[str] = []
            while j < len(lines) and "|" in lines[j]:
                row_cols = _split_cols(lines[j])
                if row_cols != header_cols:
                    row_problems.append("行%d（%d 列）" % (j + 1, row_cols))
                j += 1
            if header_cols != sep_cols:
                breaks.append(
                    {
                        "line": str(header_line),
                        "basis": "表头 %d 列与分隔行 %d 列不一致。"
                        % (header_cols, sep_cols),
                    }
                )
            for problem in row_problems:
                breaks.append(
                    {
                        "line": str(header_line),
                        "basis": "表头 %d 列，但数据行 %s 列数不符。"
                        % (header_cols, problem),
                    }
                )
            i = j
        else:
            i += 1
    return breaks


def _split_cols(line: str) -> int:
    return len([cell for cell in line.strip().strip("|").split("|")])


def _foreign_dominant(text: str) -> bool:
    """外文为主：拉丁字母不少于 20 个，且多于汉字数。"""
    cjk = len(re.findall(r"[一-鿿]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return latin >= 20 and latin > cjk


def _check_format(
    report: Report, kb_dir: Path, raw_files: list[Path]
) -> None:
    """⑥ 格式与编码可读性。"""
    for path in raw_files:
        rel = _rel(kb_dir, path)
        raw = path.read_bytes()
        text, encoding, decode_err = _decode(raw)
        suffix = path.suffix.lower()

        if decode_err:
            report.add(
                "error",
                "format",
                rel,
                decode_err + "，内容无法可靠读入。",
                "先转码为 UTF-8 再入库，确认原始字节来源。",
            )
        elif encoding != "utf-8":
            report.add(
                "warn",
                "format",
                rel,
                "字节不能按 UTF-8 解码，回退 %s 成功；属非 UTF-8 编码（常见于旧 OA/GBK 导出）。"
                % encoding,
                "建议另存为 UTF-8，避免跨工具检索与展示乱码。",
            )

        visible = _html_visible_text(text) if suffix == ".html" else text
        if suffix == ".html" and len(visible.strip()) < 20:
            report.add(
                "warn",
                "format",
                rel,
                "HTML 解析后可见正文不足 20 字，疑似只剩标签骨架。",
                "检查页面正文是否被脚本/样式掏空，或原始页面是否缺失正文段落。",
            )

        if suffix in (".md", ".markdown"):
            for break_info in _table_breaks(path, text):
                report.add(
                    "warn",
                    "format",
                    "%s:%s" % (rel, break_info["line"]),
                    break_info["basis"],
                    "补齐表头/分隔行或对齐各行列数。",
                )

        if _foreign_dominant(visible):
            report.add(
                "info",
                "format",
                rel,
                "正文以外文（拉丁字母为主）书写，属历史原样保留的外文原件；"
                "中文检索依赖别名词典做概念桥接。",
                "入库时在别名词典（KB-003）登记对应的中文概念，避免跨语言漏召。",
            )


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #


def run(kb_dir: Optional[Path] = None, today: Optional[date] = None) -> Report:
    """跑全部六类检查，返回只读报告。

    :param kb_dir: 知识库目录；缺省取配置（环境变量 ``KB_DIR``）。
    :param today: 契约“今天”；缺省取配置（环境变量 ``TODAY``）。
    """
    settings = config.load_settings()
    kb_dir = kb_dir or settings.kb_dir
    today = today or settings.today

    report = Report()
    documents, _load_warnings = loader.load_knowledge_base(kb_dir)
    raw_files = sorted(
        path
        for path in kb_dir.rglob("*")
        if path.is_file()
        and not path.name.startswith(".")
        and path.suffix.lower() in loader.SUPPORTED_SUFFIXES
    )

    _check_chain(report, kb_dir, documents)
    _check_conflict(report, documents)
    _check_orphan(report, kb_dir, documents, raw_files)
    _check_status_date(report, kb_dir, documents, today)
    _check_duplicate(report, raw_files)
    _check_format(report, kb_dir, raw_files)
    return report


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="知识库健康检查（只读，不改知识库）")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = parser.parse_args(argv)

    report = run()
    if args.json:
        print(
            json.dumps(
                {
                    "counts": report.counts(),
                    "findings": [f.as_dict() for f in report.findings],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(report.render())
    return 2 if report.counts()["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
