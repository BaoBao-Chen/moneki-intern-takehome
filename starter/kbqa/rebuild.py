"""重建命令：python -m kbqa.rebuild，或者 make rebuild。

重建前先跑口径哨兵：拿声明里的手册编号与版本，去知识库里找 ``status=现行``
的口径手册逐项核对。对不上就列出差异并以非 0 退出码终止，不算数字、不落库。
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Optional

from .cleaning import build_clean_db
from .config import load_settings
from .index import load_index
from .loader import Document, load_knowledge_base
from .policy import Policy, load_policy
from .policy.fingerprint import body_sha256

_VERSION_RE = re.compile(r"[vV](\d+)")


def _doc_version(doc: Document) -> Optional[str]:
    """从手册标题里读版本号（如「指标口径手册 v3」-> ``v3``）；读不到返回 None。"""
    match = _VERSION_RE.search(doc.title)
    return "v" + match.group(1) if match else None


def check_sentinel(
    policy: Policy, kb_dir: Path
) -> tuple[list[str], list[Document]]:
    """核对声明与知识库现行口径手册。

    返回 ``(差异清单, 现行手册列表)``；清单为空表示哨兵通过。
    结构约定：口径手册是 ``type=手册`` 的文档；版本号必须从文档标题读，
    不写死文件名之外的版本判断。
    """
    problems: list[str] = []
    docs, _warnings = load_knowledge_base(kb_dir)
    handbooks = [d for d in docs if d.doc_type == "手册"]
    current = [d for d in handbooks if d.status == "现行"]

    if not handbooks:
        problems.append("知识库里找不到 type=手册 的口径手册")
        return problems, []
    if not current:
        problems.append(
            "知识库里没有 status=现行 的口径手册；现有手册：%s"
            % "、".join("%s（%s）" % (d.doc_id, d.title) for d in handbooks)
        )
        return problems, []

    for doc in current:
        version = _doc_version(doc)
        if doc.doc_id != policy.handbook_doc_id:
            problems.append(
                "手册编号不一致：声明要 %s，知识库现行手册是 %s（%s）"
                % (policy.handbook_doc_id, doc.doc_id, doc.title)
            )
        if version is None:
            problems.append("现行手册 %s 标题里读不到版本号" % doc.doc_id)
        elif version != policy.handbook_version:
            problems.append(
                "手册版本不一致：声明要 %s，知识库现行手册 %s 是 %s（%s）"
                % (policy.handbook_version, doc.doc_id, version, doc.title)
            )
        # 版本号是两个人写字符串，改正文忘改版本时它拦不住；正文指纹兜底。
        if policy.handbook_sha256 and doc.doc_id == policy.handbook_doc_id:
            actual, lines = body_sha256(doc.path)
            if actual != policy.handbook_sha256:
                problems.append(
                    "手册正文指纹不一致：%s 的正文被改过（声明 %s… %d 行，实际 %s… %d 行）；"
                    "请复核口径后运行 python -m kbqa.policy.fingerprint --write"
                    % (
                        doc.doc_id,
                        policy.handbook_sha256[:16],
                        policy.handbook_lines,
                        actual[:16],
                        lines,
                    )
                )
    return problems, current


def main() -> int:
    settings = load_settings()
    policy = load_policy()
    started = time.perf_counter()

    problems, current = check_sentinel(policy, settings.kb_dir)
    if problems:
        print("口径哨兵：不匹配，终止重建（未算数字、未落库）")
        print(
            "声明要求：doc_id=%s，版本=%s"
            % (policy.handbook_doc_id, policy.handbook_version)
        )
        for problem in problems:
            print("  - %s" % problem)
        return 2

    current_doc = current[0]
    current_version = _doc_version(current_doc) or "?"
    print(
        "口径哨兵：OK（声明 %s = 手册 %s，%s %s）"
        % (policy.handbook_version, current_version, current_doc.doc_id, current_doc.title)
    )

    print("数据目录：%s" % settings.data_dir)
    print("知识库目录：%s" % settings.kb_dir)
    report = build_clean_db(settings.source_db, settings.clean_db, policy)
    print("清洗完成：%s" % json.dumps(report.as_dict(), ensure_ascii=False))
    # 缓存还有效就不用重算，省几秒。
    index = load_index(settings.kb_dir, settings.index_path)
    print("索引完成：%d 篇文档，%d 个片段，缓存键 %s" % (
        len(index.docs_meta), len(index.chunks), index.key[:12]
    ))
    for warning in index.warnings:
        print("告警：%s" % warning)
    print("产物：%s、%s（%.1f 秒）" % (
        settings.clean_db, settings.index_path, time.perf_counter() - started
    ))
    return 0


if __name__ == "__main__":
    sys.exit(main())
