"""口径声明加载器。

声明是**人写**的 TOML 文件；本模块只负责读它、校验它，不在代码里内置任何
口径兜底默认值。口径条款（退款是否计入净额、空金额如何处理、AOV 分母、去重
判据、日期格式）全部以声明为准。

切版时用环境变量 ``KBQA_POLICY`` 指定另一份声明文件，例如 v2 语义的声明。
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

POLICY_PATH_ENV = "KBQA_POLICY"

_PACKAGE_DIR = Path(__file__).resolve().parent
_DEFAULT_POLICY_NAME = "v3.toml"

#: 清洗后明细行里允许进入去重判据的字段（与 sales_clean 列一致）。
KNOWN_ROW_FIELDS = frozenset(
    {"order_id", "date", "store_id", "product_id", "qty", "amount_cents", "payment"}
)

_EMPTY_AMOUNT_MODES = frozenset({"drop", "backfill"})
_AOV_DENOMINATORS = frozenset({"distinct_valid_orders", "detail_rows"})
_DATE_ORDERS = frozenset({"ymd", "dmy"})
_KNOWN_PATTERNS = frozenset({"YYYY-MM-DD", "YYYY/M/D", "DD-MM-YYYY"})
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class PolicyError(Exception):
    """声明文件缺失、字段缺失或取值不合法。明确报错，不静默兜底。"""


@dataclass(frozen=True)
class DateFormat:
    """一种日期格式：pattern 是写法标记，order 是年月日解析方向。"""

    pattern: str
    order: str


@dataclass(frozen=True)
class Policy:
    """不可变口径声明。加载时已完成字段与枚举校验。"""

    version: str
    handbook_doc_id: str
    handbook_version: str
    refund_in_net: bool
    empty_amount: str
    aov_denominator: str
    dedup_key: tuple[str, ...]
    date_formats: tuple[DateFormat, ...]
    #: 手册正文指纹（由 ``python -m kbqa.policy.fingerprint --write`` 生成）。
    #: 为空表示这份声明还没启用正文指纹，哨兵只比版本号。
    handbook_sha256: Optional[str] = None
    handbook_lines: int = 0


def default_policy_path() -> Path:
    """默认声明路径：``KBQA_POLICY`` 环境变量优先，否则取包目录下的 v3.toml。"""
    raw = os.environ.get(POLICY_PATH_ENV)
    if raw:
        return Path(raw).expanduser().resolve()
    return (_PACKAGE_DIR / _DEFAULT_POLICY_NAME).resolve()


def _require(mapping: dict, key: str, where: str) -> object:
    if key not in mapping:
        raise PolicyError("声明 %s 缺少字段 %s" % (where, key))
    return mapping[key]


def _load_table(data: dict, name: str) -> dict:
    table = data.get(name)
    if not isinstance(table, dict):
        raise PolicyError("声明缺少 [%s] 小节，或它不是表" % name)
    return table


def load_policy(path: Optional[os.PathLike | str] = None) -> Policy:
    """读取并校验声明。文件缺失、字段缺失、取值越界都抛 :class:`PolicyError`。"""
    policy_path = Path(path).expanduser().resolve() if path else default_policy_path()
    if not policy_path.exists():
        raise PolicyError("找不到口径声明文件：%s" % policy_path)

    try:
        with policy_path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise PolicyError("口径声明不是合法 TOML（%s）：%s" % (policy_path.name, exc)) from exc

    meta = _load_table(data, "meta")
    refund = _load_table(data, "refund")
    empty = _load_table(data, "empty_amount")
    aov = _load_table(data, "aov")
    dedup = _load_table(data, "dedup")

    version = str(_require(meta, "version", "[meta]")).strip()
    handbook_doc_id = str(_require(meta, "handbook_doc_id", "[meta]")).strip()
    handbook_version = str(_require(meta, "handbook_version", "[meta]")).strip()
    if not version or not handbook_doc_id or not handbook_version:
        raise PolicyError("[meta] 的 version / handbook_doc_id / handbook_version 不能为空")

    refund_in_net = _require(refund, "refund_in_net", "[refund]")
    if not isinstance(refund_in_net, bool):
        raise PolicyError("[refund].refund_in_net 必须是布尔值")

    empty_amount = str(_require(empty, "mode", "[empty_amount]")).strip()
    if empty_amount not in _EMPTY_AMOUNT_MODES:
        raise PolicyError(
            "[empty_amount].mode 取值 %r 不在 %s 内" % (empty_amount, sorted(_EMPTY_AMOUNT_MODES))
        )

    denominator = str(_require(aov, "denominator", "[aov]")).strip()
    if denominator not in _AOV_DENOMINATORS:
        raise PolicyError(
            "[aov].denominator 取值 %r 不在 %s 内" % (denominator, sorted(_AOV_DENOMINATORS))
        )

    raw_key = _require(dedup, "key", "[dedup]")
    if not isinstance(raw_key, list) or not raw_key:
        raise PolicyError("[dedup].key 必须是非空字符串数组")
    dedup_key = tuple(str(field) for field in raw_key)
    unknown = [field for field in dedup_key if field not in KNOWN_ROW_FIELDS]
    if unknown:
        raise PolicyError("[dedup].key 出现未知字段：%s" % ", ".join(unknown))

    raw_formats = data.get("date_formats")
    if not isinstance(raw_formats, list) or not raw_formats:
        raise PolicyError("声明缺少 [[date_formats]]，或它不是非空数组")
    date_formats: list[DateFormat] = []
    for index, item in enumerate(raw_formats):
        if not isinstance(item, dict):
            raise PolicyError("date_formats 第 %d 项不是表" % (index + 1))
        pattern = str(_require(item, "pattern", "date_formats[%d]" % (index + 1))).strip()
        order = str(_require(item, "order", "date_formats[%d]" % (index + 1))).strip()
        if pattern not in _KNOWN_PATTERNS:
            raise PolicyError("date_formats 第 %d 项格式 %r 不受支持" % (index + 1, pattern))
        if order not in _DATE_ORDERS:
            raise PolicyError("date_formats 第 %d 项解析方向 %r 不在 %s 内"
                              % (index + 1, order, sorted(_DATE_ORDERS)))
        date_formats.append(DateFormat(pattern=pattern, order=order))

    # [handbook] 可选：只写了正文指纹的声明才做正文核对。
    handbook_sha256: Optional[str] = None
    handbook_lines = 0
    handbook_table = data.get("handbook")
    if handbook_table is not None:
        if not isinstance(handbook_table, dict):
            raise PolicyError("[handbook] 必须是一个表")
        raw_sha = str(_require(handbook_table, "sha256", "[handbook]")).strip()
        if not _SHA256_RE.match(raw_sha):
            raise PolicyError("[handbook].sha256 必须是 64 位十六进制字符串")
        handbook_sha256 = raw_sha.lower()
        raw_lines = _require(handbook_table, "lines", "[handbook]")
        if not isinstance(raw_lines, int) or raw_lines <= 0:
            raise PolicyError("[handbook].lines 必须是正整数")
        handbook_lines = raw_lines

    return Policy(
        version=version,
        handbook_doc_id=handbook_doc_id,
        handbook_version=handbook_version,
        refund_in_net=refund_in_net,
        empty_amount=empty_amount,
        aov_denominator=denominator,
        dedup_key=dedup_key,
        date_formats=tuple(date_formats),
        handbook_sha256=handbook_sha256,
        handbook_lines=handbook_lines,
    )
