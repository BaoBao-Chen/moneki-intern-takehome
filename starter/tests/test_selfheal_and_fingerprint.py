# -*- coding: utf-8 -*-
"""启动自愈与手册正文指纹。

- 换数据 / 换知识库后，不跑任何重建命令，新建 Service 就应当看到新结果；
- 正文指纹只忽略排版差异，改一个数字必须变红；
- 哨兵在「版本没变但正文被改」时拦下重建。
"""

from __future__ import annotations

import shutil
import sqlite3
from datetime import date
from pathlib import Path

from kbqa.cleaning import data_key
from kbqa.config import Settings, load_settings
from kbqa.policy import load_policy
from kbqa.policy.fingerprint import body_sha256, normalize_body, split_front_matter
from kbqa.rebuild import check_sentinel
from kbqa.service import Service

STARTER = Path(__file__).resolve().parents[1]
WORKSPACE = STARTER.parent
HANDBOOK = WORKSPACE / "knowledge_base" / "handbook" / "KB-001_指标口径手册_v3.md"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        kb_dir=tmp_path / "kb",
        var_dir=tmp_path / "var",
        today=date(2026, 9, 1),
        llm_base_url="",
        llm_api_key="",
        llm_model="",
        llm_timeout=120,
        chat_budget=150,
    )


def test_startup_selfheal_picks_up_new_data_and_kb(tmp_path):
    shutil.copytree(WORKSPACE / "data", tmp_path / "data")
    shutil.copytree(WORKSPACE / "knowledge_base", tmp_path / "kb")
    (tmp_path / "var").mkdir()

    settings = _settings(tmp_path)
    first = Service(settings)
    rows_before = first.health()["valid_sales_rows"]
    key_before = first.index.key
    # 模拟进程重启：真实重启时进程退出，连接自动释放。
    first.tools.close()

    # 换数据：删 7 行原始销售
    connection = sqlite3.connect(tmp_path / "data" / "pos.db")
    connection.execute("DELETE FROM sales WHERE rowid <= 7")
    connection.commit()
    connection.close()

    # 换知识库：正文追加一句，版本号故意不动
    handbook = tmp_path / "kb" / "handbook" / "KB-001_指标口径手册_v3.md"
    handbook.write_text(
        handbook.read_text(encoding="utf-8") + "\n（验证：知识库正文变更）\n",
        encoding="utf-8",
    )

    second = Service(settings)
    try:
        assert second.health()["valid_sales_rows"] == rows_before - 7
        assert second.index.key != key_before
        assert second.cleaned_on_start is True
    finally:
        second.tools.close()


def test_data_key_changes_when_source_changes(tmp_path):
    source = tmp_path / "pos.db"
    shutil.copy2(WORKSPACE / "data" / "pos.db", source)
    policy = load_policy()
    before = data_key(source, policy)
    connection = sqlite3.connect(source)
    connection.execute("DELETE FROM sales WHERE rowid = 1")
    connection.commit()
    connection.close()
    assert data_key(source, policy) != before


def test_fingerprint_ignores_whitespace_but_catches_digits(tmp_path):
    raw = HANDBOOK.read_text(encoding="utf-8-sig")
    front, body = split_front_matter(raw)
    baseline = normalize_body(body)

    # 换成 CRLF、每行补尾随空格、多插空行：排版变了，正文没变。
    reformatted = front + "\r\n".join(line + "   " for line in body.split("\n")) + "\r\n\r\n\r\n"
    variant = tmp_path / "variant.md"
    with variant.open("w", encoding="utf-8", newline="") as handle:
        handle.write(reformatted)
    assert normalize_body(split_front_matter(variant.read_text(encoding="utf-8-sig"))[1]) == baseline
    assert body_sha256(variant)[0] == body_sha256(HANDBOOK)[0]

    # 改一个金额：指纹必须变。
    changed = tmp_path / "changed.md"
    changed.write_text(raw.replace("38.00", "39.00"), encoding="utf-8")
    assert body_sha256(changed)[0] != body_sha256(HANDBOOK)[0]


def test_sentinel_rejects_body_change_without_version_bump(tmp_path):
    source = (STARTER / "kbqa" / "policy" / "v3.toml").read_text(encoding="utf-8")
    policy_file = tmp_path / "policy_bad_hash.toml"
    policy_file.write_text(
        source.replace(load_policy().handbook_sha256, "0" * 64), encoding="utf-8"
    )

    problems, _current = check_sentinel(load_policy(policy_file), load_settings().kb_dir)
    assert any("正文指纹不一致" in problem for problem in problems)
