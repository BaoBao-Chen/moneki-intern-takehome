# -*- coding: utf-8 -*-
"""第二轮三类缺口的回归：零金额明细、doc_id 身份、按"当时有效"检索。

这三类在第一轮的材料上**不可见**，所以这里全部用自建材料造出来：

* 真实库里没有一条字面 `0` 金额（150 条是空串），所以"0 算不算销售行"从未被问到；
* 真实库的 YAML 头与文件名编号一致，所以"头部写错编号"从未被走到；
* 公开检索题全部问"现在"，所以"问某年某月"从未被走到。

命名规则：`test_r2_*` 是本轮新增；先按现状跑出红，再改实现转绿。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from kbqa.retriever import Retriever

#: conftest 会把 Retriever.search 换成固定返回（问答链路快速夹具）。
#: 本模块要真的看检索结果，所以留住真身，用 fixture 换回来。
REAL_SEARCH = Retriever.search

_SCHEMA = """
CREATE TABLE stores (store_id TEXT PRIMARY KEY, store_name TEXT, category TEXT, district TEXT);
CREATE TABLE products (product_id TEXT PRIMARY KEY, product_name TEXT,
                       product_category TEXT, unit_price REAL);
CREATE TABLE sales (order_id TEXT, date TEXT, store_id TEXT, product_id TEXT,
                    qty TEXT, amount TEXT, payment TEXT);
"""

_STORES = [("S01", "测试店一", "拉面", "徐汇"), ("S02", "测试店二", "轻食", "静安")]
_PRODUCTS = [("P01", "豚骨拉面", "主食", 10.0), ("P02", "味增拉面", "主食", 11.0)]


# -- 造材料 -------------------------------------------------------------------


def _write_pos_db(path: Path, sales: list[tuple], stores=None, products=None) -> None:
    """按真实库的类型写一份 pos.db：qty、amount 都是 TEXT。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    try:
        conn.executescript(_SCHEMA)
        conn.executemany("INSERT INTO stores VALUES (?,?,?,?)", stores or _STORES)
        conn.executemany("INSERT INTO products VALUES (?,?,?,?)", products or _PRODUCTS)
        conn.executemany("INSERT INTO sales VALUES (?,?,?,?,?,?,?)", sales)
        conn.commit()
    finally:
        conn.close()


def _write_kb(root: Path, docs: dict[str, str]) -> None:
    for name, text in docs.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _build(monkeypatch, tmp_path, sales, docs, tag="ws"):
    """用自建的 data/ 与知识库起一个真 Service，环境变量全部指向它。"""
    root = tmp_path / tag
    data = root / "data"
    kb = root / "knowledge_base"
    _write_pos_db(data / "pos.db", sales)
    _write_kb(kb, docs)
    monkeypatch.setenv("DATA_DIR", str(data))
    monkeypatch.setenv("KB_DIR", str(kb))
    monkeypatch.setenv("VAR_DIR", str(root / "var"))
    monkeypatch.setenv("FEEDBACK_DIR", str(root / "feedback"))
    monkeypatch.setenv("GROWTH_DIR", str(root / "growth"))
    monkeypatch.setenv("TODAY", "2026-09-01")
    for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "ANSWER_MODE"):
        monkeypatch.delenv(key, raising=False)

    from kbqa.service import Service

    return Service()


@pytest.fixture
def real_search(monkeypatch):
    """换回真的检索实现（conftest 的 fake_search 会把结果写死成 KB-013）。"""
    monkeypatch.setattr(Retriever, "search", REAL_SEARCH)


def _policy_doc(doc_id, title, status, effective_from, body, superseded_by=None) -> str:
    extra = "\nsuperseded_by: %s" % superseded_by if superseded_by else ""
    return (
        "---\n"
        "doc_id: %s\n"
        "title: %s\n"
        "type: 政策\n"
        "status: %s\n"
        "effective_from: %s\n"
        "updated_at: %s%s\n"
        "---\n\n"
        "# %s\n\n%s\n" % (doc_id, title, status, effective_from, effective_from, extra, title, body)
    )


# =============================================================================
# 一、零金额明细：既不是销售行也不是退款行
# =============================================================================


_ZERO_SALES = [
    # 一行正常销售，作对照
    ("O1", "2026-07-01", "S01", "P01", "2", "10.00", "现金"),
    # 三种零金额写法
    ("O2", "2026-07-01", "S01", "P01", "1", "0.00", "现金"),
    ("O3", "2026-07-01", "S01", "P02", "3", "¥0.00", "微信"),
    ("O4", "2026-07-01", "S02", "P02", "5", "0", "支付宝"),
    # 只有零金额明细的一天
    ("O5", "2026-07-02", "S01", "P01", "4", "0.00", "现金"),
]

_ZERO_KB = {"KB-001_test.md": "# 测试手册\n\n退款行：amount < 0。销售行：amount > 0。\n"}


def test_r2_zero_amount_rows_are_not_metric_rows(monkeypatch, tmp_path):
    """KB-001 §4：销售行 >0、退款行 <0；0 落在定义之外，不进 valid_sales_rows。"""
    service = _build(monkeypatch, tmp_path, _ZERO_SALES, _ZERO_KB)

    health = service.health()
    assert health["valid_sales_rows"] == 1, "只有 O1 是销售行，其余三条零金额不算明细"

    summary = service.metrics_summary("2026-07-01", "2026-07-02")
    assert summary["net_revenue"] == 10.0
    assert summary["refund_amount"] == 0.0
    assert summary["orders"] == 1, "零金额行不能贡献订单数"
    assert summary["qty"] == 2, "零金额行不能贡献销量"
    assert summary["aov"] == 10.0


def test_r2_day_with_only_zero_amount_rows_has_no_orders_and_null_aov(monkeypatch, tmp_path):
    """契约 §3：没有营业额的那天 orders=0、aov=null，而不是 orders>0 且 aov=0.0。"""
    service = _build(monkeypatch, tmp_path, _ZERO_SALES, _ZERO_KB)

    days = {day["date"]: day for day in service.metrics_daily("2026-07-01", "2026-07-02")["days"]}
    assert days["2026-07-01"]["orders"] == 1
    assert days["2026-07-01"]["aov"] == 10.0

    assert days["2026-07-02"]["net_revenue"] == 0.0
    assert days["2026-07-02"]["orders"] == 0
    assert days["2026-07-02"]["aov"] is None, "没有有效订单时客单价必须是 null"


def test_r2_zero_amount_rows_get_their_own_ledger_entry(monkeypatch, tmp_path):
    """台账要能看出"剔了多少条、为什么剔"，不能被并进空金额那一栏。"""
    service = _build(monkeypatch, tmp_path, _ZERO_SALES, _ZERO_KB)

    report = service.health()["cleaning_report"]
    removed = report["removed"]
    assert removed.get("9_not_measured") == 4, "四条零金额各记一条非计量"
    assert removed.get("2_empty_amount") == 0, "零金额不是空金额，不能混记"
    counted = sum(value for key, value in removed.items() if key != "note_unparseable_amount")
    assert counted == report["raw_rows"] - report["kept_rows"], "各剔除项之和要闭合"
    assert report["kept_sales_rows"] == 1 and report["kept_refund_rows"] == 0


def test_r2_unparseable_amount_is_not_reported_as_empty(monkeypatch, tmp_path):
    """解析不出来的金额与"空金额"是两回事：台账要分开，才看得出数据长什么样。"""
    sales = [
        ("U1", "2026-07-01", "S01", "P01", "1", "", "现金"),
        ("U2", "2026-07-01", "S01", "P01", "1", "   ", "现金"),
        ("U3", "2026-07-01", "S01", "P01", "1", "38元", "现金"),
        ("U4", "2026-07-01", "S01", "P01", "1", "1,234.00", "现金"),
        ("U5", "2026-07-01", "S01", "P01", "1", "20.00", "现金"),
    ]
    service = _build(monkeypatch, tmp_path, sales, _ZERO_KB)

    removed = service.health()["cleaning_report"]["removed"]
    assert removed.get("2_empty_amount") == 2, "只有空串与纯空白算空金额"
    assert removed.get("8_amount_unparseable") == 2, "38元 / 千分位解析失败，单列一栏"
    assert service.health()["valid_sales_rows"] == 1


@pytest.mark.parametrize(
    "amount, qty, expect_kind, expect_reason",
    [
        ("10.00", "1", "sale", None),
        ("¥10.00", "1", "sale", None),
        ("0.00", "1", "none", "9_not_measured"),
        ("¥0.00", "2", "none", "9_not_measured"),
        ("0", "1", "none", "9_not_measured"),
        ("-0.00", "1", "none", "9_not_measured"),
        ("-10.00", "1", "refund", None),
        ("", "1", "none", "2_empty_amount"),
        ("   ", "1", "none", "2_empty_amount"),
        ("38元", "1", "none", "8_amount_unparseable"),
        ("1,234.00", "1", "none", "8_amount_unparseable"),
        ("10.00", "0", "none", "3_qty_le_zero"),
        ("10.00", "-1", "none", "3_qty_le_zero"),
        ("10.00", "2.0", "sale", None),
    ],
)
def test_r2_degenerate_amount_matrix(monkeypatch, tmp_path, amount, qty, expect_kind, expect_reason):
    """退化值矩阵：每种写法归哪一类，按手册逐格钉死（一格一行，红了能直接看出哪格）。"""
    sales = [("D1", "2026-07-01", "S01", "P01", qty, amount, "现金")]
    service = _build(monkeypatch, tmp_path, sales, _ZERO_KB, tag="m%s%s" % (abs(hash(amount)), qty))
    service.health()  # 触发重建，确保台账已写

    report = service.health()["cleaning_report"]
    removed = report["removed"]
    summary = service.metrics_summary("2026-07-01", "2026-07-01")

    if expect_kind == "sale":
        assert report["kept_sales_rows"] == 1, "%r 应算销售行" % amount
        assert summary["orders"] == 1 and summary["aov"] == 10.0
    elif expect_kind == "refund":
        assert report["kept_refund_rows"] == 1, "%r 应算退款行" % amount
        assert summary["refund_amount"] == 10.0
    else:
        assert removed.get(expect_reason) == 1, "%r/qty=%r 应记在 %s" % (amount, qty, expect_reason)
        assert report["kept_rows"] == 0
        assert summary["orders"] == 0 and summary["aov"] is None


# =============================================================================
# 二、doc_id：文件名开头编号是身份，YAML 头只能补充
# =============================================================================

_BODY = "招牌芋泥巴斯克蛋糕 于 2026 年 9 月 1 日上线，每家门店限量供应。\n"


def _kb_with_mismatch(extra_real_047: bool) -> dict[str, str]:
    docs = {
        "notices/KB-074_招牌芋泥巴斯克蛋糕上线通知.md": (
            "---\ndoc_id: KB-047\ntitle: 招牌芋泥巴斯克蛋糕上线通知\ntype: 通知\n"
            "status: 现行\neffective_from: 2026-09-01\nupdated_at: 2026-09-01\n---\n\n"
            "# 招牌芋泥巴斯克蛋糕上线通知\n\n" + _BODY
        )
    }
    if extra_real_047:
        docs["notices/KB-047_会员生日双倍积分活动规则.md"] = (
            "---\ndoc_id: KB-047\ntitle: 会员生日双倍积分活动规则\ntype: 通知\n"
            "status: 现行\neffective_from: 2026-03-01\nupdated_at: 2026-03-01\n---\n\n"
            "# 会员生日双倍积分活动规则\n\n会员生日当天消费获得双倍积分，上限 200 分。\n"
        )
    return docs


def test_r2_doc_id_comes_from_filename_not_front_matter(monkeypatch, tmp_path, real_search):
    """契约 L13：doc_id 指文件名开头的编号。头部写错不能覆盖身份。"""
    service = _build(monkeypatch, tmp_path, _ZERO_SALES, _kb_with_mismatch(False))

    health = service.health()
    assert health["kb_docs"] == 1
    assert "KB-074" in service.index.docs_meta, "文件名编号必须成为 doc_id"
    assert "KB-047" not in service.index.docs_meta, "头部写的编号不能顶替身份"

    results = service.retrieve("招牌芋泥巴斯克蛋糕什么时候上线", 5)["results"]
    assert results[0]["doc_id"] == "KB-074"
    assert results[0]["chunk_id"].startswith("KB-074#")


def test_r2_front_matter_conflict_is_kept_as_warning(monkeypatch, tmp_path, real_search):
    """冲突不能静默：以文件名为准，同时把两个编号都写进告警，便于追查上游。"""
    service = _build(monkeypatch, tmp_path, _ZERO_SALES, _kb_with_mismatch(False))

    warnings = "\n".join(service.health()["kb_warnings"])
    assert "KB-074" in warnings and "KB-047" in warnings, "告警里要能同时看到文件名编号与头部编号"


def test_r2_library_with_both_numbers_keeps_every_document(monkeypatch, tmp_path, real_search):
    """头部写 KB-047 的 KB-074 与真 KB-047 同库：两篇都要在，不能撞号丢篇。"""
    service = _build(monkeypatch, tmp_path, _ZERO_SALES, _kb_with_mismatch(True))

    health = service.health()
    assert health["kb_docs"] == 2, "按 doc_id 去重会只剩一篇，这正是要修掉的静默丢弃"
    assert {"KB-047", "KB-074"} <= set(service.index.docs_meta)

    assert service.retrieve("招牌芋泥巴斯克蛋糕什么时候上线", 5)["results"][0]["doc_id"] == "KB-074"
    assert service.retrieve("会员生日双倍积分怎么算", 5)["results"][0]["doc_id"] == "KB-047"


def test_r2_lowercase_front_matter_doc_id_is_not_a_conflict(monkeypatch, tmp_path, real_search):
    """大小写不同是同一编号，不该报冲突。"""
    docs = {
        "KB-090_测试通知.md": (
            "---\ndoc_id: kb-090\ntitle: 测试通知\ntype: 通知\nstatus: 现行\n"
            "effective_from: 2026-08-01\nupdated_at: 2026-08-01\n---\n\n# 测试通知\n\n测试内容一段。\n"
        )
    }
    service = _build(monkeypatch, tmp_path, _ZERO_SALES, docs)

    assert service.health()["kb_docs"] == 1
    assert "KB-090" in service.index.docs_meta
    assert not any("不一致" in item for item in service.health()["kb_warnings"])


def test_r2_txt_without_front_matter_is_still_a_document(monkeypatch, tmp_path, real_search):
    """.txt 没有 YAML 头：编号仍取文件名，正文里的生效日期要认出来。"""
    docs = {
        "legacy/KB-095_旧OA导出_退款口径.txt": (
            "退款口径调整通知\n\n自 2026 年 2 月 1 日起执行。\n"
            "外卖订单须在送达后 72 小时内申请退款，逾期不予受理。\n"
        )
    }
    service = _build(monkeypatch, tmp_path, _ZERO_SALES, docs)

    assert service.health()["kb_docs"] == 1
    meta = service.index.docs_meta["KB-095"]
    assert meta["effective_from"] == "2026-02-01", "无 YAML 头时生效日期要从正文认"
    assert service.retrieve("外卖订单多久内可以申请退款", 5)["results"][0]["doc_id"] == "KB-095"


# =============================================================================
# 三、按"当时有效"检索：as_of 由问句决定，不由"今天"决定
# =============================================================================


def _refund_chain(**kwargs) -> dict[str, str]:
    """退款政策三版链条：v1 48h / v2 24h / v3 12h。"""
    v2_from = kwargs.get("v2_from", "2026-06-01")
    v3_from = kwargs.get("v3_from", "2026-08-01")
    v4 = kwargs.get("v4", None)
    v1_successor = kwargs.get("v1_successor", "KB-302")
    docs = {
        "policies/KB-301_退款政策_v1.md": _policy_doc(
            "KB-301", "退款政策 v1", "已废止", "2025-12-01",
            "三、时限：外卖订单须在送达后 48 小时内申请退款，逾期不予受理。", v1_successor,
        ),
        "policies/KB-302_退款政策_v2.md": _policy_doc(
            "KB-302", "退款政策 v2", "已废止", v2_from,
            "三、时限：外卖订单须在送达后 24 小时内申请退款，逾期不予受理。", "KB-303",
        ),
        "policies/KB-303_退款政策_v3.md": _policy_doc(
            "KB-303", "退款政策 v3", "现行" if not v4 else "已废止", v3_from,
            "三、时限：外卖订单须在送达后 12 小时内申请退款，逾期不予受理。", v4,
        ),
    }
    if v4:
        docs["policies/KB-304_退款政策_v4.md"] = _policy_doc(
            "KB-304", "退款政策 v4", "现行", "2026-08-20",
            "三、时限：外卖订单须在送达后 6 小时内申请退款，逾期不予受理。",
        )
    return docs


def _ids(service, query: str, top_k: int = 5) -> list[str]:
    return [hit["doc_id"] for hit in service.retrieve(query, top_k)["results"]]


def test_r2_retrieve_returns_version_effective_at_asked_time(monkeypatch, tmp_path, real_search):
    """问 2026 年 5 月，当时有效的是 v1（48 小时），不是现行的 v3。"""
    service = _build(monkeypatch, tmp_path, _ZERO_SALES, _refund_chain())

    assert "KB-301" in _ids(service, "2026年5月的时候外卖订单的退款期限是多久")
    assert "KB-303" not in _ids(service, "2026年5月的时候外卖订单的退款期限是多久")


def test_r2_retrieve_keeps_current_version_for_now(monkeypatch, tmp_path, real_search):
    """问"现在"仍然给现行版：修复历史检索不能把现行版挤掉。"""
    service = _build(monkeypatch, tmp_path, _ZERO_SALES, _refund_chain())

    assert _ids(service, "现在外卖订单多久内可以退款")[0] == "KB-303"


def test_r2_former_current_version_survives_a_newer_release(monkeypatch, tmp_path, real_search):
    """再出一版、v3 改为已废止：问"今年 7 月"仍要给当时有效的 v3。"""
    service = _build(
        monkeypatch, tmp_path, _ZERO_SALES, _refund_chain(v2_from="2026-04-01", v3_from="2026-06-15", v4="KB-304"), tag="v4"
    )

    assert "KB-303" in _ids(service, "今年7月的时候外卖订单多久内可以退款")
    assert "KB-304" not in _ids(service, "今年7月的时候外卖订单多久内可以退款")
    assert _ids(service, "现在外卖订单多久内可以退款")[0] == "KB-304"


def test_r2_month_window_uses_last_day(monkeypatch, tmp_path, real_search):
    """月中换版：问"2026 年 6 月"按月末判定，6 月 15 日生效的 v2 才是当时有效。"""
    service = _build(
        monkeypatch, tmp_path, _ZERO_SALES, _refund_chain(v2_from="2026-06-15"), tag="mid"
    )

    ids = _ids(service, "2026年6月的时候外卖订单多久内可以退款")
    assert "KB-302" in ids, "月末时 v2 已生效，24 小时才是当时的答案"
    assert "KB-301" not in ids


def test_r2_time_point_before_first_version_returns_no_version_of_the_chain(
    monkeypatch, tmp_path, real_search
):
    """问的时间点早于首版生效日：不能把后来的版本当作"当时有效"。"""
    service = _build(monkeypatch, tmp_path, _ZERO_SALES, _refund_chain(), tag="early")

    ids = _ids(service, "2025年8月的时候外卖订单多久内可以退款")
    assert not ({"KB-301", "KB-302", "KB-303"} & set(ids)), "链上没有任何版本在当时生效，就不能返回它们"


def test_r2_missing_middle_version_still_answers_old_version(monkeypatch, tmp_path, real_search):
    """缺中间版（v1 的取代编号直接指向 v3）：问 2026 年 3 月仍要答 v1。"""
    service = _build(
        monkeypatch, tmp_path, _ZERO_SALES, _refund_chain(v1_successor="KB-303"), tag="gap"
    )

    ids = _ids(service, "2026年3月的时候外卖订单多久内可以退款")
    assert "KB-301" in ids
