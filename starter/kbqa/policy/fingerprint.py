"""手册正文指纹：把「口径手册的正文」变成一个可核对的哈希。

为什么需要它：重建哨兵原本只比两个**人写的字符串**——声明里的
``handbook_version`` 和手册 front matter 里的 ``version``。有人改了正文却忘改
版本号时，两个字符串仍然相等，系统照跑，数字静默错。

本模块把正文（front matter 之后的部分）归一化后算 sha256：

- 去 BOM、统一换行为 LF、去每行行尾空白、连续空行压成一行；
- 只改空白/换行不会改变指纹，改一个数字一定改变指纹。

用法::

    python -m kbqa.policy.fingerprint --check   # 只核对，不一致退出码 2
    python -m kbqa.policy.fingerprint --write   # 重算并写回声明文件
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path
from typing import Optional

from ..config import load_settings
from ..loader import load_knowledge_base
from . import Policy, load_policy

_FRONT_MATTER = re.compile(r"\A\ufeff?---[ \t]*\r?\n.*?\r?\n---[ \t]*\r?\n", re.S)
_HANDBOOK_BLOCK = re.compile(r"(?ms)^\[handbook\][ \t]*\n(.*?)(?=^\[|\Z)")


def split_front_matter(text: str) -> tuple[str, str]:
    """返回 ``(front_matter, body)``；没有 front matter 时前者为空串。"""
    match = _FRONT_MATTER.match(text)
    if not match:
        return "", text
    return text[: match.end()], text[match.end():]


def normalize_body(text: str) -> str:
    """空白归一化：只抹掉排版差异，不动任何正文字符。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    collapsed: list[str] = []
    blank = 0
    for line in lines:
        if line:
            blank = 0
            collapsed.append(line)
            continue
        blank += 1
        if blank == 1:
            collapsed.append("")
    return "\n".join(collapsed).strip() + "\n"


def body_sha256(path: Path) -> tuple[str, int]:
    """算一份文档正文的指纹，返回 ``(sha256, 归一化后的行数)``。"""
    raw = path.read_text(encoding="utf-8-sig")
    _, body = split_front_matter(raw)
    normalized = normalize_body(body)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return digest, len(normalized.splitlines())


def handbook_document(policy: Policy, kb_dir: Path):
    """在知识库里找声明对应的现行手册；找不到返回 None。"""
    documents, _warnings = load_knowledge_base(kb_dir)
    for document in documents:
        if document.doc_id == policy.handbook_doc_id and document.status == "现行":
            return document
    return None


def _set_handbook_fields(text: str, path: str, sha256: str, lines: int) -> str:
    block = (
        "[handbook]\n"
        "# 手册正文指纹（本文件由 fingerprint --write 生成，勿手改）。\n"
        "# 正文按规则归一化后算 sha256；改一个数字指纹必变，只改空白不变。\n"
        'path = "%s"\n'
        'sha256 = "%s"\n'
        "lines = %d\n" % (path, sha256, lines)
    )
    match = _HANDBOOK_BLOCK.search(text)
    if match:
        return text[: match.start()] + block + text[match.end():]
    return text.rstrip("\n") + "\n\n" + block


def write_fingerprint(policy_path: Path, kb_dir: Path) -> tuple[str, int]:
    """重算指纹并写回声明文件，返回写入的 ``(sha256, lines)``。"""
    policy = load_policy(policy_path)
    document = handbook_document(policy, kb_dir)
    if document is None:
        raise SystemExit("找不到声明对应的现行手册：%s" % policy.handbook_doc_id)
    sha256, lines = body_sha256(document.path)
    relative = document.path.relative_to(kb_dir).as_posix()
    text = policy_path.read_text(encoding="utf-8")
    policy_path.write_text(
        _set_handbook_fields(text, relative, sha256, lines), encoding="utf-8"
    )
    return sha256, lines


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="口径手册正文指纹（核对 / 写回）")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="只核对，不一致退出码 2")
    group.add_argument("--write", action="store_true", help="重算并写回声明文件")
    parser.add_argument("--policy", help="声明文件路径，默认取 KBQA_POLICY 或 v3.toml")
    parser.add_argument("--kb-dir", help="知识库目录，默认取 KB_DIR")
    args = parser.parse_args(argv)

    settings = load_settings()
    kb_dir = Path(args.kb_dir).expanduser().resolve() if args.kb_dir else settings.kb_dir
    policy_path = (
        Path(args.policy).expanduser().resolve() if args.policy else None
    )

    if args.write:
        target = policy_path or Path(__file__).resolve().parent / "v3.toml"
        sha256, lines = write_fingerprint(target, kb_dir)
        print("已写回：%s" % target)
        print("正文指纹：%s（%d 行）" % (sha256[:16], lines))
        return 0

    policy = load_policy(policy_path)
    document = handbook_document(policy, kb_dir)
    if document is None:
        print("指纹核对：失败——知识库里没有 %s 的现行版本" % policy.handbook_doc_id)
        return 2
    if not policy.handbook_sha256:
        print("指纹核对：声明里没有 [handbook].sha256，无法核对")
        return 2
    actual, lines = body_sha256(document.path)
    if actual != policy.handbook_sha256:
        print("指纹核对：不一致")
        print("  声明：%s（%s 行）" % (policy.handbook_sha256[:16], policy.handbook_lines))
        print("  实际：%s（%d 行）" % (actual[:16], lines))
        print("  正文被改过但未升版；复核口径后运行 --write 更新指纹。")
        return 2
    print("指纹核对：OK（%s，%d 行）" % (actual[:16], lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
