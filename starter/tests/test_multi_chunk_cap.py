# -*- coding: utf-8 -*-
"""per-doc 片段上限的回归断言。

横评结论（见 `摘星/验证/多片段策略.md`）：一篇文档在 top-k 里最多占两段
（`MAX_CHUNKS_PER_DOC=2`）。这里守住一条最容易被单文档上限挤掉的制度类
问题：现行退款政策的受理窗口，答案片段必须进 top-3；同时复核返回条数与
分数降序两条形状契约。

注意：`conftest.py` 的 `client` 夹具会在会话级把 `Retriever.search` 换成
假检索；本测试在模块导入时先保留原始未绑定方法，夹具里再绑回实例，因此
走的是真实索引与真实检索链路。
"""
from __future__ import annotations

import os
import types

import pytest

from kbqa import retriever as retriever_module
from kbqa.config import load_settings
from kbqa.index import load_index

#: 模块导入时（夹具打补丁之前）保留的原始 `search` 未绑定方法。
_real_search = retriever_module.Retriever.search


@pytest.fixture(scope="module")
def real_retriever(tmp_path_factory):
    os.environ["VAR_DIR"] = str(tmp_path_factory.mktemp("var"))
    settings = load_settings()
    index = load_index(settings.kb_dir, settings.index_path, rebuild=False)
    retriever = retriever_module.Retriever(index, settings.today)
    retriever.search = types.MethodType(_real_search, retriever)
    return retriever


def test_refund_policy_answer_chunk_in_top3(real_retriever) -> None:
    result = real_retriever.search(
        "外卖订单送达后多长时间内还可以申请退款", top_k=5
    )
    chunk_ids = [hit.chunk_id for hit in result.hits]
    doc_ids = [hit.doc_id for hit in result.hits]

    # 金标文档与承载答案的片段都必须在前列。
    assert "KB-013" in doc_ids
    assert "KB-013#2" in chunk_ids[:3]

    # 形状契约：恰好 5 条、score 单调不增。
    assert len(result.hits) == 5
    scores = [hit.score for hit in result.hits]
    assert scores == sorted(scores, reverse=True)
