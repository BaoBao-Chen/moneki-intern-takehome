# -*- coding: utf-8 -*-
"""检索探针回归基线（A 闸门）。

进程内 `build_index` + `Retriever` 直跑，不起 HTTP 服务、不依赖网络与 LLM；
50 条探针单次全量应在几秒内跑完。探针字段含义见
`tests/fixtures/PROBES_SCHEMA.md`，探针数据见 `tests/fixtures/retrieval_probes.jsonl`。

防守层次：
1. 总闸门：非拒答探针整体 Recall@3 不低于阈值；
2. 点防守：现状能进 top3 的边缘探针，金标必须留在 top3；
3. 拒答题：覆盖率必须低于服务端拒答闸门线；
4. 已知弱项：英文邮件探针现状召回偏弱，只守“不被误判为强匹配”。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
KB_DIR = ROOT.parent / "knowledge_base"
FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "retrieval_probes.jsonl"

#: 现状 C2 基线（A 闸门 matrix.txt）：R@3 = 0.860（43/50），R@1 = 0.800。
#: 总闸门取 0.80：比基线留 3 条探针的缓冲，允许边缘探针小幅抖动；
#: 跌破 0.80 意味着至少丢 3 条（≥6pp），属于必须拦下的退化，而不是单条波动。
MIN_RECALL_AT_3 = 0.80

#: 服务端拒答闸门常量（kbqa/entities.py: MEANINGFUL_COVERAGE）：
#: 词表覆盖率低于此线即倾向拒答。现状 5 条拒答题实测 coverage ≤ 0.112。
MEANINGFUL_COVERAGE = 0.45

#: 点防守：现状排在 top3 内的边缘探针；将来分词或查询权重改坏时这里先红。
TOP3_GUARD = {"P022": "KB-027", "P040": "KB-030"}

#: 已知弱项：英文邮件探针在现状 C2 下金标排不到 top5（对比报告案例 C）。
#: 召回缺口留待后续别名/权重优化；这里只守“不要被误判成强匹配”。
KNOWN_WEAK_MAIL = ["P015", "P016"]


@pytest.fixture(scope="module")
def retriever():
    # conftest 的 client 夹具在类级别把 Retriever.search 打了固定桩；这里重载
    # retriever 模块取回真实检索方法，避免回归基线吃到桩返回。
    import importlib
    from kbqa import retriever as retriever_module

    importlib.reload(retriever_module)

    from kbqa.index import build_index

    index = build_index(KB_DIR)
    return retriever_module.Retriever(index, date(2026, 9, 1))


@pytest.fixture(scope="module")
def probes():
    rows = [
        json.loads(line)
        for line in FIXTURE_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return rows


def _ranked(retriever, query):
    return [hit.doc_id for hit in retriever.search(query, top_k=5).ranked]


def test_overall_recall_at_3_above_threshold(retriever, probes):
    """总闸门：非拒答探针整体 Recall@3 不低于 MIN_RECALL_AT_3。"""
    answerable = [p for p in probes if p["kind"] != "refuse"]
    misses = []
    hits = 0
    for probe in answerable:
        ranked = _ranked(retriever, probe["query"])
        if any(doc in probe["gold_doc_ids"] for doc in ranked[:3]):
            hits += 1
        else:
            misses.append({"qid": probe["qid"], "gold": probe["gold_doc_ids"],
                           "top3": ranked[:3]})
    recall = hits / len(answerable)
    assert recall >= MIN_RECALL_AT_3, (
        "整体 Recall@3=%.3f 低于阈值 %.2f；未命中明细: %s"
        % (recall, MIN_RECALL_AT_3, misses)
    )


@pytest.mark.parametrize("qid,gold", sorted(TOP3_GUARD.items()))
def test_point_defense_in_top3(retriever, probes, qid, gold):
    """点防守：指定边缘探针的金标文档必须进 top3。"""
    probe = next(p for p in probes if p["qid"] == qid)
    ranked = _ranked(retriever, probe["query"])
    assert gold in ranked[:3], (
        "%s 金标 %s 未进 top3；实际排名: %s" % (qid, gold, ranked)
    )


@pytest.mark.parametrize("qid", KNOWN_WEAK_MAIL)
def test_known_weak_mail_not_false_positive(retriever, probes, qid):
    """已知弱项英文邮件探针：不得被误判为强匹配（覆盖率仍低于拒答线）。"""
    probe = next(p for p in probes if p["qid"] == qid)
    result = retriever.search(probe["query"], top_k=5)
    assert result.coverage < MEANINGFUL_COVERAGE, (
        "%s coverage=%.3f 高于拒答线 %.2f" % (qid, result.coverage, MEANINGFUL_COVERAGE)
    )


def test_refuse_probes_below_coverage_line(retriever, probes):
    """拒答题：覆盖率必须低于服务端拒答闸门线，不能被检索结果硬拽成可答。"""
    failures = []
    for probe in (p for p in probes if p["kind"] == "refuse"):
        result = retriever.search(probe["query"], top_k=5)
        if result.coverage >= MEANINGFUL_COVERAGE:
            failures.append({"qid": probe["qid"], "coverage": round(result.coverage, 3)})
    assert not failures, "拒答题覆盖率高于拒答线: %s" % failures
