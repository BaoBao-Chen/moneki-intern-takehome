"""分词。"""

from __future__ import annotations

import re
import unicodedata

#: 分词规则变了，索引缓存必须失效。
TOKENIZER_VERSION = "tokenizer-3"

#: 中文里几乎不携带信息的字。只用在“查询覆盖率”上，索引照常保留全部词。
STOP_CHARS = frozenset("的了吗呢是在有和与及或就都也还把被给对从向于个些这那哪什么怎样如何多少几请帮我你他它可以能要想会一下少吧啊呀们么样过得着为所")
STOP_WORDS = frozenset("the a an of to in is are and or for on at it this that how what".split())

#: 英文 / 数字按整词；中文按连续字串切二元组。标点、空白只作分隔。
_WORD_RE = re.compile(r"[a-z0-9]+|[一-鿿㐀-䶿]+")


def normalise(text: str) -> str:
    """全角转半角、统一大小写，比较与分词都走这一层。"""
    return unicodedata.normalize("NFKC", text or "").lower()


def tokenize(text: str) -> list[str]:
    """英文/数字整词保留；中文切成相邻字的二元组（bigram）。

    纯按空白切词时，没有空格的中文整句会变成一个超长 token，既匹配不到正文，
    也让 IDF 失去区分度；二元组是不依赖第三方分词库时最稳的折中：
    同义近义的中文问句能共享足够多的字对，英文与编号仍按整词参与匹配。
    """
    tokens: list[str] = []
    for run in _WORD_RE.findall(normalise(text)):
        if run[0].isascii():
            tokens.append(run)
        elif len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


def content_tokens(text: str) -> list[str]:
    """去掉虚词之后的查询词，用来算“这个问题被文档覆盖了多少”。"""
    kept = []
    for token in tokenize(text):
        if token in STOP_WORDS:
            continue
        if all(char in STOP_CHARS for char in token):
            continue
        kept.append(token)
    return kept
