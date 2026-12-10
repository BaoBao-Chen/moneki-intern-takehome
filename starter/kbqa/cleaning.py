"""把原始 sales 导进 var/clean.db，指标都查这张表。

清洗口径（空金额处理、退款是否保留、去重判据、日期格式）全部由
:mod:`kbqa.policy` 声明驱动，本模块只按声明执行，不内置口径判断。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Optional

from .policy import Policy, load_policy

#: 声明里的格式标记 -> 正则。代码只负责"格式标记对应哪种写法"，
#: 用哪几种格式、按什么顺序解析、年月日方向，都由声明给出。
_ISO = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_SLASH = re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$")
_DAY_FIRST = re.compile(r"^(\d{1,2})-(\d{1,2})-(\d{4})$")
_PATTERN_REGEX = {
    "YYYY-MM-DD": _ISO,
    "YYYY/M/D": _SLASH,
    "DD-MM-YYYY": _DAY_FIRST,
}

#: KB-001 §2.3：去掉 `¥` 前缀与首尾空白后按数字解析。
_CURRENCY = str.maketrans("", "", "¥￥ \t　")

#: 清洗逻辑的版本号。清洗规则或库表结构变了就加一，保证旧 clean.db 会失效重建。
#: clean-3：明细三态（销售 / 退款 / 非计量）+ 显式 is_sale 列。
CLEANING_VERSION = "clean-3"

REMOVAL_REASONS = (
    "1_unparseable_date",
    "2_empty_amount",
    "3_qty_le_zero",
    "4_store_not_in_stores",
    "5_product_not_in_products",
    "6_duplicate_row",
    "7_refund_excluded",
    # 解析失败与"空"是两种病：`38元`、`1,234.00` 这类写法解析不出来，但金额不空。
    # 手册 §2.3 只说了怎么去掉 `¥` 再解析，没说解析失败怎么算，所以单列一栏，别冒充"空金额"。
    "8_amount_unparseable",
    # 手册 §4 用两个不等式定义销售行与退款行，`amount == 0` 落在定义之外：
    # 既不是销售行也不是退款行，不进 sales_clean，也不进任何计量。
    "9_not_measured",
)


def normalise_id(value: Optional[str]) -> str:
    """KB-001 §2.1：去首尾空白并转大写。`s01`、`S01 `、` p06` 都是可恢复的写法。"""
    return (value or "").strip().upper()


def parse_date(value: Optional[str], policy: Policy) -> Optional[date]:
    """按声明列出的格式与顺序解析；解析不了的返回 None。"""
    text = (value or "").strip()
    if not text:
        return None
    for fmt in policy.date_formats:
        pattern = _PATTERN_REGEX[fmt.pattern]
        match = pattern.match(text)
        if not match:
            continue
        a, b, c = (int(part) for part in match.groups())
        year, month, day = (a, b, c) if fmt.order == "ymd" else (c, b, a)
        try:
            return date(year, month, day)
        except ValueError:
            return None
    return None


def parse_amount(value: Optional[str]) -> tuple[Optional[int], str]:
    """返回 (分, 状态)。状态取值：`ok`、`empty`、`bad`。

    `¥38.00` 与 `38.00` 是同一个金额；空金额如何处理由声明决定（剔除或回填），
    本函数只负责识别"空"与"解析失败"。
    """
    text = (value or "").translate(_CURRENCY)
    if not text:
        return None, "empty"
    try:
        cents = int((Decimal(text) * 100).to_integral_value())
    except (InvalidOperation, ValueError):
        return None, "bad"
    return cents, "ok"


def parse_qty(value: Optional[str]) -> Optional[int]:
    """KB-001 §2.4：按整数解析。解析不了的按 0 处理，会被 §3.3 剔除。"""
    text = (value or "").strip()
    if not text:
        return None
    try:
        return int(Decimal(text))
    except (InvalidOperation, ValueError):
        return None


@dataclass
class CleaningReport:
    raw_rows: int = 0
    kept_rows: int = 0
    kept_sales_rows: int = 0
    kept_refund_rows: int = 0
    removed: dict[str, int] = field(default_factory=lambda: {k: 0 for k in REMOVAL_REASONS})
    note_unparseable_amount: int = 0

    def as_dict(self) -> dict:
        return {
            "raw_rows": self.raw_rows,
            "removed": dict(self.removed, note_unparseable_amount=self.note_unparseable_amount),
            "kept_rows": self.kept_rows,
            "kept_sales_rows": self.kept_sales_rows,
            "kept_refund_rows": self.kept_refund_rows,
        }


def open_readonly(path: Path) -> sqlite3.Connection:
    """只读连接。"""
    conn = sqlite3.connect("file:%s?mode=ro" % path.as_posix(), uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def clean_rows(
    rows: Iterable[sqlite3.Row],
    store_ids: set[str],
    product_ids: set[str],
    policy: Policy,
    price_for: Optional[dict[str, float]] = None,
) -> tuple[list[tuple], CleaningReport]:
    """按声明口径剔除、回填、去重。

    ``price_for`` 是产品建档价表（product_id -> unit_price），仅在声明要求
    空金额回填时使用。
    """
    report = CleaningReport()
    seen: set[tuple] = set()
    kept: list[tuple] = []
    price_for = price_for or {}
    for row in rows:
        report.raw_rows += 1
        day = parse_date(row["date"], policy)
        if day is None:
            report.removed["1_unparseable_date"] += 1
            continue
        cents, status = parse_amount(row["amount"])
        qty = parse_qty(row["qty"])
        store_id = normalise_id(row["store_id"])
        product_id = normalise_id(row["product_id"])

        # 空金额：按声明决定剔除还是按 qty × 建档价回填；回填仍取不到
        # 数量或建档价的，退回空金额剔除。
        if status == "empty" and policy.empty_amount == "backfill":
            price = price_for.get(product_id)
            if qty is not None and qty > 0 and price is not None:
                cents = int((Decimal(str(price)) * qty * 100).to_integral_value())
                status = "ok"

        if status == "empty":
            report.removed["2_empty_amount"] += 1
            continue
        if status == "bad":
            report.removed["8_amount_unparseable"] += 1
            report.note_unparseable_amount += 1
            continue
        if qty is None or qty <= 0:
            report.removed["3_qty_le_zero"] += 1
            continue
        if store_id not in store_ids:
            report.removed["4_store_not_in_stores"] += 1
            continue
        if product_id not in product_ids:
            report.removed["5_product_not_in_products"] += 1
            continue

        order_id = (row["order_id"] or "").strip()
        payment = (row["payment"] or "").strip()
        record = {
            "order_id": order_id,
            "date": day.isoformat(),
            "store_id": store_id,
            "product_id": product_id,
            "qty": qty,
            "amount_cents": cents,
            "payment": payment,
        }
        key = tuple(record[field] for field in policy.dedup_key)
        if key in seen:
            report.removed["6_duplicate_row"] += 1
            continue
        seen.add(key)

        is_refund = 1 if cents < 0 else 0
        # KB-001 §4 是两个不等式：销售行 `amount > 0`、退款行 `amount < 0`。
        # `amount == 0` 落在定义之外——不是销售行，也不是退款行，不进清洗表，
        # 否则它会以"销售行"的身份混进 valid_sales_rows、订单数、销量与按天客单价。
        if cents == 0:
            report.removed["9_not_measured"] += 1
            continue
        # 声明要求退款不计入净额时，退款行在清洗阶段直接剔除（v2 §2.6）。
        if not policy.refund_in_net and is_refund:
            report.removed["7_refund_excluded"] += 1
            continue
        # is_sale 是显式分类列：下游只认这一列，不再用"非退款就是销售"去推。
        kept.append(
            (
                order_id,
                day.isoformat(),
                store_id,
                product_id,
                qty,
                cents,
                payment,
                is_refund,
                1 - is_refund,
            )
        )
    report.kept_rows = len(kept)
    report.kept_refund_rows = sum(1 for row in kept if row[-2])
    report.kept_sales_rows = sum(1 for row in kept if row[-1])
    return kept, report


_SCHEMA = """
CREATE TABLE stores (store_id TEXT PRIMARY KEY, store_name TEXT, category TEXT, district TEXT);
CREATE TABLE products (product_id TEXT PRIMARY KEY, product_name TEXT,
                       product_category TEXT, unit_price REAL);
CREATE TABLE sales_clean (
    order_id TEXT, date TEXT, store_id TEXT, product_id TEXT,
    qty INTEGER, amount_cents INTEGER, payment TEXT, is_refund INTEGER, is_sale INTEGER
);
CREATE INDEX idx_clean_date ON sales_clean(date);
CREATE INDEX idx_clean_store ON sales_clean(store_id);
CREATE INDEX idx_clean_product ON sales_clean(product_id);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""


def _policy_signature(policy: Policy) -> str:
    """把影响清洗结果的口径字段拼成稳定的字符串。"""
    return repr(
        (
            policy.version,
            policy.refund_in_net,
            policy.empty_amount,
            policy.aov_denominator,
            policy.dedup_key,
            tuple((item.pattern, item.order) for item in policy.date_formats),
        )
    )


def data_key(source: Path, policy: Optional[Policy] = None) -> str:
    """清洗缓存键：清洗版本 + 口径 + 源库内容。

    源库换了、口径换了、清洗逻辑改了，键都会变，启动时据此判断要不要重建 clean.db。
    """
    policy = policy or load_policy()
    digest = hashlib.sha256()
    digest.update(CLEANING_VERSION.encode("utf-8"))
    digest.update(b"|")
    digest.update(_policy_signature(policy).encode("utf-8"))
    digest.update(b"|")
    if source.exists():
        with source.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
    else:
        digest.update(b"<missing>")
    return digest.hexdigest()


def read_data_key(target: Path) -> Optional[str]:
    """读 clean.db 里记录的清洗缓存键；文件不存在或读不出返回 None。"""
    if not target.exists():
        return None
    connection = None
    try:
        connection = sqlite3.connect(target)
        row = connection.execute("SELECT value FROM meta WHERE key = 'data_key'").fetchone()
        return row[0] if row else None
    except sqlite3.Error:
        return None
    finally:
        if connection is not None:
            connection.close()


def build_clean_db(
    source: Path,
    target: Path,
    policy: Optional[Policy] = None,
) -> CleaningReport:
    """从只读的源库重建清洗表。返回清洗台账，供 `/api/health` 与数据质量面板使用。"""
    if not source.exists():
        raise FileNotFoundError("找不到源数据库：%s" % source)
    policy = policy or load_policy()
    src = open_readonly(source)
    try:
        stores = [tuple(r) for r in src.execute("SELECT store_id, store_name, category, district FROM stores")]
        products = [
            tuple(r)
            for r in src.execute(
                "SELECT product_id, product_name, product_category, unit_price FROM products"
            )
        ]
        price_for = {normalise_id(p[0]): p[3] for p in products}
        rows, report = clean_rows(
            src.execute("SELECT order_id, date, store_id, product_id, qty, amount, payment FROM sales"),
            {normalise_id(s[0]) for s in stores},
            set(price_for),
            policy,
            price_for,
        )
    finally:
        src.close()

    target.parent.mkdir(parents=True, exist_ok=True)
    # 先写临时文件再原子替换：新库建到一半失败时，旧的 clean.db 还能继续服务。
    building = target.with_name(target.name + ".building")
    if building.exists():
        building.unlink()
    out = sqlite3.connect(building)
    try:
        out.executescript(_SCHEMA)
        out.executemany("INSERT INTO stores VALUES (?,?,?,?)", stores)
        out.executemany("INSERT INTO products VALUES (?,?,?,?)", products)
        out.executemany("INSERT INTO sales_clean VALUES (?,?,?,?,?,?,?,?,?)", rows)
        out.execute(
            "INSERT INTO meta VALUES ('cleaning_report', ?)",
            (json.dumps(report.as_dict(), ensure_ascii=False),),
        )
        out.execute("INSERT INTO meta VALUES ('source_db', ?)", (source.name,))
        out.execute("INSERT INTO meta VALUES ('data_key', ?)", (data_key(source, policy),))
        out.commit()
    except BaseException:
        out.close()
        if building.exists():
            building.unlink()
        raise
    else:
        out.close()
    os.replace(building, target)
    return report
