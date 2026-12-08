# -*- coding: utf-8 -*-
"""乙2 跨语言桥等价性回归。

判据来自 KB-003《商品与门店别名词典》：同一对象的数据库写法 / 英文写法 /
口语别名，在查数接缝上必须解析到同一个 product_id / store_id，查到的指标
逐位相等；不允许代码里另抄一份实体词表，别名全部由 build_index 从 KB-003
解析得到。

本文件不起 HTTP 服务、不依赖网络与 LLM；清洗表建在临时目录，不写 starter/var。
"""

from __future__ import annotations

import tempfile
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
KB_DIR = ROOT.parent / "knowledge_base"
TODAY = date(2026, 9, 1)

#: (期望编号, 数据库写法, 英文/缩写写法, 口语别名；空串表示 KB-003 未登记该写法)
PRODUCTS = [
    ("P02", "味增拉面", "Miso Ramen", "味噌拉面"),
    ("P01", "豚骨拉面", "Tonkotsu Ramen", "白汤拉面"),
    ("P06", "牛肉poke", "Beef Poke", "牛肉波奇饭"),
    ("P04", "三文鱼poke", "Salmon Poke", "鲑鱼波奇饭"),
    ("P05", "鸡肉poke", "Chicken Poke", ""),
    ("P11", "吞拿鱼三明治", "Tuna Sando", "金枪鱼三明治"),
    ("P10", "照烧三明治", "Teriyaki Sando", "照烧鸡三明治"),
    ("P07", "小笼包", "XLB", "汤包"),
    ("P08", "灌汤包", "", "蟹粉灌汤包"),
    ("P21", "冷萃乌龙茶", "Cold Brew Oolong", "冷萃乌龙"),
    ("P18", "抹茶拿铁", "Matcha Latte", ""),
    ("P14", "毛豆", "Edamame", "盐水毛豆"),
]
STORES = [
    ("S01", "Super Souper", "SS", "汤面店"),
    ("S02", "Makai Poke", "Makai", ""),
    ("S03", "Juicy Bao Bao", "JBB", "包包店"),
    ("S04", "Arigato Sando", "AS", "阿里嘎多"),
    ("S05", "Super Tetsudo", "ST", "铁道"),
]



@pytest.fixture(scope="module")
def catalog_tools():
    from kbqa.cleaning import build_clean_db
    from kbqa.config import load_settings
    from kbqa.entities import Catalog
    from kbqa.index import build_index
    from kbqa.policy import load_policy
    from kbqa.tools import DataTools

    settings = load_settings()
    policy = load_policy()
    tmp = Path(tempfile.mkdtemp(prefix="y2-alias-"))
    build_clean_db(settings.source_db, tmp / "clean.db", policy)
    tools = DataTools(tmp / "clean.db", policy)
    index = build_index(KB_DIR)
    catalog = Catalog(stores=tools.stores(), products=tools.products(), aliases=index.aliases)
    return catalog, tools


@pytest.fixture(scope="module")
def retriever():
    import importlib

    from kbqa.index import build_index
    from kbqa import retriever as retriever_module

    # conftest 会话级 client 会把 Retriever.search 打桩成固定返回；
    # 等价性断言必须走真实检索，这里 reload 模块取回未打桩的类。
    importlib.reload(retriever_module)
    return retriever_module.Retriever(build_index(KB_DIR), TODAY)


@pytest.fixture(scope="module")
def planner(catalog_tools):
    from kbqa.planner import Planner

    catalog, tools = catalog_tools
    return Planner(catalog, TODAY, tools.data_period())


@pytest.fixture(scope="module")
def answerer(catalog_tools, retriever):
    from kbqa.answerer import Answerer

    catalog, tools = catalog_tools
    return Answerer(tools, retriever, catalog, TODAY, tools.data_period())


def _applicable(writings: tuple[str, str, str]) -> list[str]:
    return [w for w in writings if w]


def test_product_every_writing_resolves_to_expected_id(catalog_tools):
    catalog, _ = catalog_tools
    failures = []
    for pid, db, en, alias in PRODUCTS:
        for writing in _applicable((db, en, alias)):
            resolved, unknown = catalog.find_product(writing)
            if resolved != pid or unknown:
                failures.append({"writing": writing, "resolved": resolved, "unknown": unknown})
    assert not failures, "商品写法未解析到期望编号: %s" % failures


def test_store_every_writing_resolves_to_expected_id(catalog_tools):
    catalog, _ = catalog_tools
    failures = []
    for sid, db, en, alias in STORES:
        for writing in _applicable((db, en, alias)):
            resolved, unknown = catalog.find_store(writing)
            if resolved != sid or unknown:
                failures.append({"writing": writing, "resolved": resolved, "unknown": unknown})
    assert not failures, "门店写法未解析到期望编号: %s" % failures


def test_product_writings_all_map_to_same_id(catalog_tools):
    catalog, _ = catalog_tools
    for pid, db, en, alias in PRODUCTS:
        resolved = {catalog.find_product(w)[0] for w in _applicable((db, en, alias))}
        assert resolved == {pid}, "%s 三种写法解析结果不一致: %s" % (pid, resolved)


def test_store_writings_all_map_to_same_id(catalog_tools):
    catalog, _ = catalog_tools
    for sid, db, en, alias in STORES:
        resolved = {catalog.find_store(w)[0] for w in _applicable((db, en, alias))}
        assert resolved == {sid}, "%s 三种写法解析结果不一致: %s" % (sid, resolved)


def test_two_letter_upper_abbreviation_guard(catalog_tools):
    """SS/AS/ST 大写整词认门店；英文散文里的小写 as/st/ss 不得撞门店。"""
    catalog, _ = catalog_tools
    assert catalog.find_store("SS 7月营业额")[0] == "S01"
    assert catalog.find_store("AS 7月营业额")[0] == "S04"
    assert catalog.find_store("ST 7月营业额")[0] == "S05"
    # 小写散文用法不是门店别名
    assert catalog.find_store("as a supplier we refused the delivery")[0] is None
    assert catalog.find_store("the st was broken in transit")[0] is None
    assert catalog.find_store("ss the customer waited")[0] is None


def test_metrics_equal_across_product_writings(catalog_tools):
    catalog, tools = catalog_tools
    period = tools.data_period()
    start, end = period["start"], period["end"]
    sample = [PRODUCTS[0], PRODUCTS[2], PRODUCTS[9]]  # 含第一轮被顶掉的牛肉poke
    for pid, db, en, alias in sample:
        truth = tools.query_metrics(start, end, product_id=pid)
        for writing in _applicable((db, en, alias)):
            resolved, _ = catalog.find_product(writing)
            metrics = tools.query_metrics(start, end, product_id=resolved)
            assert metrics == truth, "%s 写法 %r 指标与真值不一致" % (pid, writing)


def test_metrics_equal_across_store_writings(catalog_tools):
    catalog, tools = catalog_tools
    period = tools.data_period()
    start, end = period["start"], period["end"]
    sample = [STORES[0], STORES[3]]  # 含两字母缩写 SS / AS
    for sid, db, en, alias in sample:
        truth = tools.query_metrics(start, end, store_id=sid)
        for writing in _applicable((db, en, alias)):
            resolved, _ = catalog.find_store(writing)
            metrics = tools.query_metrics(start, end, store_id=resolved)
            assert metrics == truth, "%s 写法 %r 指标与真值不一致" % (sid, writing)


def test_single_space_english_alias_is_one_alias(catalog_tools):
    """`Miso Ramen` 单空格是一条别名，不能被拆成 miso / ramen 两个词。"""
    catalog, _ = catalog_tools
    assert "Miso Ramen" in catalog.aliases.aliases_of["味增拉面"]
    assert catalog.aliases.canonical_of.get("miso ramen") == "味增拉面"


def test_doc_top1_same_across_product_writings(retriever):
    """商品三写法归一后是同一串查询词，检索 top-1 文档必须全等。"""
    for pid, db, en, alias in PRODUCTS:
        tops = {}
        for role, writing in (("db", db), ("en", en), ("alias", alias)):
            if not writing:
                continue
            result = retriever.search("%s 含哪些过敏原" % writing, top_k=5)
            tops[role] = result.ranked[0].doc_id if result.ranked else None
        assert len(set(tops.values())) == 1, "%s 文档 top-1 不一致: %s" % (pid, tops)


def test_doc_top1_same_across_store_writings(retriever):
    """门店三写法归一后是同一串查询词，检索 top-1 文档必须全等。"""
    for sid, db, en, alias in STORES:
        tops = {}
        for role, writing in (("db", db), ("en", en), ("alias", alias)):
            if not writing:
                continue
            result = retriever.search("%s 是什么门店，有哪些相关规定" % writing, top_k=5)
            tops[role] = result.ranked[0].doc_id if result.ranked else None
        assert len(set(tops.values())) == 1, "%s 文档 top-1 不一致: %s" % (sid, tops)


def test_unknown_product_does_not_answer_all_store(planner, answerer):
    """明显提到商品但认不出时，反问澄清/拒答，不许落 product_id=None 答全店。"""
    plan = planner.plan("牛肉饭 2026 年 7 月卖了多少份")
    assert plan.intent in ("clarify", "refusal")
    assert plan.product_id is None
    answer = answerer.answer(plan)
    assert answer.answer_type in ("clarify", "refusal")
    assert answer.data_evidence == []


def test_all_store_question_still_answers(planner, answerer):
    """纯粹的全店问法不受未识别商品守卫影响，照常按全店取数。"""
    plan = planner.plan("7 月整体的净营业额是多少")
    assert plan.product_id is None and plan.store_id is None
    answer = answerer.answer(plan)
    assert answer.answer_type == "data"
