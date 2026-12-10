# -*- coding: utf-8 -*-
"""独立口径参考实现：给数值断言测试用，不复用 kbqa.tools 的代码路径。

从原始 `data/pos.db` 出发，按 KB-001 v3 §2/§3/§4 现算期望值：
规范化 → 六步剔除 → 七字段去重 → 汇总指标。测试拿它和接口实际返回比对，
避免把金标常量写死在断言里（换库 rebuild 后照样成立）。

注意：本模块只被测试调用，不进服务运行链路。
"""

from __future__ import annotations

import os
import re
import sqlite3
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Optional

_REPO = Path(__file__).resolve().parents[1]
_WORKSPACE = _REPO.parent

_ISO = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_SLASH = re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$")
_DAY_FIRST = re.compile(r"^(\d{1,2})-(\d{1,2})-(\d{4})$")
_CURRENCY = str.maketrans("", "", "¥￥ \t　")
_DOC_ID = re.compile(r"^(KB-\d+)")


def _env_path(name: str, fallback: Path) -> Path:
    # Makefile 会 export 这些变量；未赋值时传下来的是空串，要视同未设置。
    raw = os.environ.get(name)
    return Path(raw).expanduser() if raw else fallback


def data_dir() -> Path:
    return _env_path("DATA_DIR", _WORKSPACE / "data")


def kb_dir() -> Path:
    return _env_path("KB_DIR", _WORKSPACE / "knowledge_base")


def _parse_date(value: Optional[str]):
    text = (value or "").strip()
    if not text:
        return None
    for pattern, order in ((_ISO, "ymd"), (_SLASH, "ymd"), (_DAY_FIRST, "dmy")):
        m = pattern.match(text)
        if not m:
            continue
        a, b, c = (int(x) for x in m.groups())
        year, month, day = (a, b, c) if order == "ymd" else (c, b, a)
        try:
            return date(year, month, day)
        except ValueError:
            return None
    return None


def _parse_amount(value: Optional[str]):
    text = (value or "").translate(_CURRENCY)
    if not text:
        return None
    try:
        return int((Decimal(text) * 100).to_integral_value())
    except (InvalidOperation, ValueError):
        return None


def _parse_qty(value: Optional[str]) -> Optional[int]:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return int(Decimal(text))
    except (InvalidOperation, ValueError):
        return None


def clean_rows_from_source() -> list[dict]:
    """按 KB-001 v3 §2/§3 清洗源库，返回保留行（含退款标记）。"""
    conn = sqlite3.connect(f"file:{(data_dir() / 'pos.db').as_posix()}?mode=ro", uri=True)
    try:
        stores = {r[0].strip().upper() for r in conn.execute("SELECT store_id FROM stores")}
        products = {r[0].strip().upper() for r in conn.execute("SELECT product_id FROM products")}
        kept: list[dict] = []
        seen: set[tuple] = set()
        for order_id, raw_date, store, product, qty_raw, amount_raw, payment in conn.execute(
            "SELECT order_id, date, store_id, product_id, qty, amount, payment FROM sales"
        ):
            day = _parse_date(raw_date)
            if day is None:
                continue
            cents = _parse_amount(amount_raw)
            if cents is None:
                continue
            qty = _parse_qty(qty_raw)
            if qty is None or qty <= 0:
                continue
            store_id = (store or "").strip().upper()
            if store_id not in stores:
                continue
            product_id = (product or "").strip().upper()
            if product_id not in products:
                continue
            order = (order_id or "").strip()
            pay = (payment or "").strip()
            key = (order, day.isoformat(), store_id, product_id, qty, cents, pay)
            if key in seen:
                continue
            seen.add(key)
            # KB-001 §4 是两个不等式：销售行 >0、退款行 <0。`amount == 0` 落在定义之外，
            # 既不是销售行也不是退款行，不进计量（这条是本轮补上的，之前与生产代码同错）。
            if cents == 0:
                continue
            kept.append(
                {
                    "order_id": order,
                    "date": day.isoformat(),
                    "store_id": store_id,
                    "product_id": product_id,
                    "qty": qty,
                    "amount_cents": cents,
                    "payment": pay,
                    "is_refund": 1 if cents < 0 else 0,
                    "is_sale": 1 if cents > 0 else 0,
                }
            )
    finally:
        conn.close()
    return kept


def summary_from_rows(rows: list[dict], start: str, end: str,
                      store_id: Optional[str] = None, product_id: Optional[str] = None) -> dict:
    """KB-001 v3 §4：净额 / 退款额 / 有效订单数 / 客单价 / 销量。"""
    net = 0
    refund = 0
    orders: set[str] = set()
    qty = 0
    for row in rows:
        if not (start <= row["date"] <= end):
            continue
        if store_id and row["store_id"] != store_id.strip().upper():
            continue
        if product_id and row["product_id"] != product_id.strip().upper():
            continue
        net += row["amount_cents"]
        if row["is_refund"]:
            refund += -row["amount_cents"]
            qty -= row["qty"]
        elif row["is_sale"]:
            orders.add(row["order_id"])
            qty += row["qty"]
    orders_n = len(orders)
    aov = (Decimal(net) / 100 / orders_n).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if orders_n else None
    return {
        "net_revenue": net / 100,
        "refund_amount": refund / 100,
        "orders": orders_n,
        "aov": float(aov) if aov is not None else None,
        "qty": qty,
    }


def daily_from_rows(rows: list[dict], start: str, end: str, store_id: Optional[str] = None) -> dict:
    """逐日净额与订单数，口径与 summary 一致。"""
    by_day: dict[str, dict] = {}
    for row in rows:
        if not (start <= row["date"] <= end):
            continue
        if store_id and row["store_id"] != store_id.strip().upper():
            continue
        bucket = by_day.setdefault(row["date"], {"net": 0, "orders": set()})
        bucket["net"] += row["amount_cents"]
        if row["is_sale"]:
            bucket["orders"].add(row["order_id"])
    days = []
    cursor = date.fromisoformat(start)
    last = date.fromisoformat(end)
    while cursor <= last:
        key = cursor.isoformat()
        bucket = by_day.get(key, {"net": 0, "orders": set()})
        orders_n = len(bucket["orders"])
        aov = (Decimal(bucket["net"]) / 100 / orders_n).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        ) if orders_n else None
        days.append(
            {
                "date": key,
                "net_revenue": bucket["net"] / 100,
                "orders": orders_n,
                "aov": float(aov) if aov is not None else None,
            }
        )
        cursor = date.fromordinal(cursor.toordinal() + 1)
    return {"days": days}


def expected_kb_docs() -> int:
    """实际入索引文档数：知识库目录下文件名带 KB-xxx 编号的文件个数。"""
    root = kb_dir()
    if not root.exists():
        return 0
    return sum(1 for p in root.rglob("*") if p.is_file() and not p.name.startswith(".") and _DOC_ID.match(p.name))


def dataset_fingerprint() -> dict:
    """数据集指纹：源库行数与 sales 金额合计，给金标常量守卫用。"""
    conn = sqlite3.connect(f"file:{(data_dir() / 'pos.db').as_posix()}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM sales").fetchone()
        return {"sales_rows": int(rows[0]), "amount_sum": str(rows[1])}
    finally:
        conn.close()
