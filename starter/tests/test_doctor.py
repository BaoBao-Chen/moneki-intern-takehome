# -*- coding: utf-8 -*-
"""doctor 知识库健康检查的回归断言。

基线口径：现库（契约 TODAY=2026-09-01）doctor 跑出的 error 数必须为 0；
下列变异样例库用于证明各检查项在库被弄坏时真的会报红，而不是永远绿灯。
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from kbqa import doctor


def _write_md(folder: Path, filename: str, body: str, **meta) -> Path:
    lines = ["---"]
    for key, value in meta.items():
        lines.append("%s: %s" % (key, value))
    lines += ["---", "", body]
    path = folder / filename
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def test_six_checks_are_defined() -> None:
    # 六类检查与任务口径一一对应。
    assert set(doctor.CHECKS) == {
        "chain",
        "conflict",
        "orphan",
        "status_date",
        "duplicate",
        "format",
    }


def test_baseline_library_has_zero_errors() -> None:
    report = doctor.run()
    # 基线 error 必须为 0；warn/info 是提示与观察项，不计入阻断。
    assert report.counts()["error"] == 0

    locations = [f.location for f in report.findings]
    bases = [f.basis for f in report.findings]
    # 应命中的可解释条目：合法版本链 info、GBK 编码 warn、外文原件 info。
    assert any("KB-012" in loc for loc in locations)
    assert any("KB-062" in loc for loc in locations)
    assert any("KB-022" in loc for loc in locations)
    assert any("GBK" in b or "gb18030" in b for b in bases)


def test_dangling_superseded_by_is_error(tmp_path: Path) -> None:
    _write_md(
        tmp_path,
        "KB-901_old.md",
        "正文。",
        doc_id="KB-901",
        type="政策",
        status="已废止",
        effective_from="2026-01-01",
        superseded_by="KB-999",
    )
    report = doctor.run(kb_dir=tmp_path, today=date(2026, 9, 1))
    assert any(
        f.level == "error" and f.check_id == "chain" for f in report.findings
    )


def test_superseded_but_still_current_is_error(tmp_path: Path) -> None:
    _write_md(
        tmp_path,
        "KB-901_old.md",
        "正文。",
        doc_id="KB-901",
        type="政策",
        status="现行",
        effective_from="2026-01-01",
        superseded_by="KB-902",
    )
    _write_md(
        tmp_path,
        "KB-902_new.md",
        "正文。",
        doc_id="KB-902",
        type="政策",
        status="现行",
        effective_from="2026-02-01",
    )
    report = doctor.run(kb_dir=tmp_path, today=date(2026, 9, 1))
    assert any(
        f.level == "error" and f.check_id == "status_date"
        for f in report.findings
    )


def test_future_effective_current_is_warn(tmp_path: Path) -> None:
    _write_md(
        tmp_path,
        "KB-901_future.md",
        "正文。",
        doc_id="KB-901",
        type="通知",
        status="现行",
        effective_from="2026-12-01",
    )
    report = doctor.run(kb_dir=tmp_path, today=date(2026, 9, 1))
    assert any(
        f.level == "warn" and f.check_id == "status_date"
        for f in report.findings
    )


def test_duplicate_doc_id_is_error(tmp_path: Path) -> None:
    _write_md(
        tmp_path,
        "KB-901_a.md",
        "正文 A。",
        doc_id="KB-901",
        type="政策",
        status="现行",
        effective_from="2026-01-01",
    )
    _write_md(
        tmp_path,
        "KB-901_b.md",
        "正文 B。",
        doc_id="KB-901",
        type="政策",
        status="现行",
        effective_from="2026-01-01",
    )
    report = doctor.run(kb_dir=tmp_path, today=date(2026, 9, 1))
    assert any(
        f.level == "error" and f.check_id == "duplicate"
        for f in report.findings
    )


def test_broken_markdown_table_is_warn(tmp_path: Path) -> None:
    body = "| 门店 | 营业时间 |\n|---|---|\n| S01 | 10:00 | 多余一列 |\n"
    _write_md(
        tmp_path,
        "KB-901_table.md",
        body,
        doc_id="KB-901",
        type="参考资料",
        status="现行",
        effective_from="2026-01-01",
    )
    report = doctor.run(kb_dir=tmp_path, today=date(2026, 9, 1))
    assert any(
        f.level == "warn" and f.check_id == "format" for f in report.findings
    )


def test_non_utf8_bytes_is_warn(tmp_path: Path) -> None:
    (tmp_path / "KB-901_gbk.txt").write_bytes(
        "标题：测试通知\n正文内容。".encode("gb18030")
    )
    report = doctor.run(kb_dir=tmp_path, today=date(2026, 9, 1))
    assert any(
        f.level == "warn"
        and f.check_id == "format"
        and ("GBK" in f.basis or "gb18030" in f.basis)
        for f in report.findings
    )


def test_same_topic_conflict_pair_is_warn(tmp_path: Path) -> None:
    _write_md(
        tmp_path,
        "KB-901_a.md",
        "折扣力度：会员享 8 折。",
        doc_id="KB-901",
        type="政策",
        status="现行",
        effective_from="2026-01-01",
    )
    _write_md(
        tmp_path,
        "KB-902_b.md",
        "折扣力度：会员享 9 折。",
        doc_id="KB-902",
        type="政策",
        status="现行",
        effective_from="2026-01-01",
    )
    report = doctor.run(kb_dir=tmp_path, today=date(2026, 9, 1))
    assert any(
        f.level == "warn" and f.check_id == "conflict" for f in report.findings
    )
