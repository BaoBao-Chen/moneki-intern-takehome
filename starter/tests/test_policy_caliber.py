# -*- coding: utf-8 -*-
"""声明口径回归测试。

- v3 声明下五元组与现状金标一致（数据集指纹守卫，换库自动 skip）；
- 哨兵：声明版本与知识库现行手册对不上时，rebuild 非 0 退出、不列数字、不落库；
- 空金额 / 去重口径确实由声明控制：同一个源库、两份声明，结果不同。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import caliber_reference as ref
from kbqa.cleaning import build_clean_db
from kbqa.policy import Policy, PolicyError, load_policy
from kbqa.tools import DataTools

STARTER = Path(__file__).resolve().parents[1]
SOURCE_DB = ref.data_dir() / "pos.db"
JUNE = ("2026-06-01", "2026-06-30")


def _make_policy(**overrides) -> Policy:
    base = load_policy()
    return Policy(
        version=base.version,
        handbook_doc_id=base.handbook_doc_id,
        handbook_version=base.handbook_version,
        refund_in_net=overrides.get("refund_in_net", base.refund_in_net),
        empty_amount=overrides.get("empty_amount", base.empty_amount),
        aov_denominator=overrides.get("aov_denominator", base.aov_denominator),
        dedup_key=overrides.get("dedup_key", base.dedup_key),
        date_formats=base.date_formats,
    )


# -- 声明本身 -----------------------------------------------------------------


def test_default_policy_matches_v3_clauses():
    policy = load_policy()
    assert policy.handbook_doc_id == "KB-001"
    assert policy.handbook_version == "v3"
    assert policy.refund_in_net is True
    assert policy.empty_amount == "drop"
    assert policy.aov_denominator == "distinct_valid_orders"
    assert policy.dedup_key == (
        "order_id", "date", "store_id", "product_id", "qty", "amount_cents", "payment"
    )
    assert [f.order for f in policy.date_formats] == ["ymd", "ymd", "dmy"]


def test_policy_missing_field_raises(tmp_path):
    bad = tmp_path / "broken.toml"
    bad.write_text(
        '[meta]\nversion = "v3"\nhandbook_doc_id = "KB-001"\nhandbook_version = "v3"\n'
        '[refund]\nrefund_in_net = true\n'
        '[empty_amount]\nmode = "drop"\n'
        # 故意缺 [aov] 与 [dedup]、date_formats
        "",
        encoding="utf-8",
    )
    with pytest.raises(PolicyError):
        load_policy(bad)


# -- v3 五元组 ---------------------------------------------------------------


def test_v3_summary_matches_gold(client):
    fp = ref.dataset_fingerprint()
    if fp["sales_rows"] != 18506 or fp["amount_sum"] != "643311.0":
        pytest.skip("数据集已替换，金标常量断言不适用")
    resp = client.get("/api/metrics/summary", params={"start": JUNE[0], "end": JUNE[1]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["net_revenue"] == 157717.0
    assert body["refund_amount"] == 711.0
    assert body["orders"] == 4286
    assert body["aov"] == 36.80
    assert body["qty"] == 6572


# -- 哨兵 ---------------------------------------------------------------------


def test_sentinel_passes_for_current_handbook():
    from kbqa.config import load_settings
    from kbqa.rebuild import check_sentinel

    settings = load_settings()
    problems, current = check_sentinel(load_policy(), settings.kb_dir)
    assert problems == []
    assert len(current) == 1
    assert current[0].doc_id == "KB-001"


def test_sentinel_fail_exits_nonzero_and_does_not_write(tmp_path):
    # 把声明版本改成知识库里不存在的 v9，哨兵必须拦下重建。
    policy_file = tmp_path / "policy_v9.toml"
    source_text = (STARTER / "kbqa" / "policy" / "v3.toml").read_text(encoding="utf-8")
    policy_file.write_text(source_text.replace('handbook_version = "v3"',
                                               'handbook_version = "v9"'),
                           encoding="utf-8")

    var_dir = tmp_path / "var"
    var_dir.mkdir()
    env = dict(os.environ)
    env["KBQA_POLICY"] = str(policy_file)
    env["VAR_DIR"] = str(var_dir)
    env.pop("DATA_DIR", None)
    env.pop("KB_DIR", None)

    proc = subprocess.run(
        [sys.executable, "-m", "kbqa.rebuild"],
        cwd=STARTER,
        env=env,
        capture_output=True,
        text=True,
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode != 0
    assert "口径哨兵" in output
    assert "版本不一致" in output
    assert "v9" in output
    # 哨兵拦下后不得落库。
    assert not (var_dir / "clean.db").exists()


# -- 空金额 / 去重口径由声明控制 ---------------------------------------------


def test_empty_amount_declaration_changes_kept_rows_and_net(tmp_path):
    drop_db = tmp_path / "drop.db"
    backfill_db = tmp_path / "backfill.db"

    drop_report = build_clean_db(SOURCE_DB, drop_db, _make_policy(empty_amount="drop"))
    backfill_report = build_clean_db(
        SOURCE_DB, backfill_db, _make_policy(empty_amount="backfill")
    )

    # 回填保留了被 drop 剔除的空金额行，保留行数必须更多。
    assert backfill_report.kept_rows > drop_report.kept_rows

    drop_tools = DataTools(drop_db, _make_policy(empty_amount="drop"))
    backfill_tools = DataTools(
        backfill_db, _make_policy(empty_amount="backfill")
    )
    drop_net = drop_tools.query_metrics(JUNE[0], JUNE[1])["net_revenue"]
    backfill_net = backfill_tools.query_metrics(JUNE[0], JUNE[1])["net_revenue"]
    assert backfill_net > drop_net


def test_dedup_key_declaration_changes_kept_rows(tmp_path):
    seven_db = tmp_path / "seven.db"
    order_only_db = tmp_path / "order_only.db"

    seven_report = build_clean_db(SOURCE_DB, seven_db, _make_policy())
    order_only_report = build_clean_db(
        SOURCE_DB, order_only_db, _make_policy(dedup_key=("order_id",))
    )

    # 只按订单号去重：同单多行明细会被压成一行，保留行数更少。
    assert order_only_report.kept_rows < seven_report.kept_rows
