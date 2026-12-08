# -*- coding: utf-8 -*-
"""health 自检字段与独立参考实现对账。"""

from __future__ import annotations

import caliber_reference as ref


def test_health_counts_match_reference(client, clean_rows):
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    # 实际入索引文档数：知识库目录下带 KB-xxx 编号的文件个数。
    assert body["kb_docs"] == ref.expected_kb_docs()
    # 清洗后保留的明细行数（销售行 + 退款行）。
    assert body["valid_sales_rows"] == len(clean_rows)
