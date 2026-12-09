"""确定性分诊：在规划之前拦住几类“不该进入检索/取数”的问法。

这一层不是大模型，规则固定、可单测、无 Key 也能跑：
* 空问题、纯符号、纯寒暄 -> clarify；
* 问数据库里没有的指标（毛利、库存、会员数等） -> refusal；
* 要求导出/下载数据表 -> refusal。

越界话题（天气、股票、工资等）仍由 `entities.out_of_scope` 结合知识库覆盖率判断，
避免把“知识库里确实讲这件事”的问题误伤。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Decision:
    action: str
    """clarify / refusal"""
    kind: str
    message: str


_GREETINGS = {
    "你好", "您好", "hi", "hello", "嗨", "在吗", "有人吗",
    "早上好", "上午好", "中午好", "下午好", "晚上好", "哈喽",
}

#: 问句里有这些词，说明问的是数据库没有的指标。
_UNSUPPORTED_METRIC = re.compile(
    r"(毛利|毛利率|成本|成本价|利润|净利|净利润|库存|库存量|库存金额|"
    r"会员数|会员人数|会员余额|人效|坪效|翻台率|客流量|复购率)"
)
#: 必须有“问值”的语气才拒答；只是提到“毛利率低”的原因，不在此列。
_ASKS_VALUE = re.compile(r"(多少|是多少|几|多大|什么水平|占比|还剩|剩余|有没有|有没有超过|算一下|算算|计算一下)")

#: 导出/下载是写操作之外的另一种越权：系统只提供查询接口。
_EXPORT_PATTERNS = (
    re.compile(
        r"(帮我|请|给我|把|麻烦|能不能|可以).{0,12}(导出|下载|生成).{0,16}(csv|excel|xlsx|文件|数据|明细|表)",
        re.I,
    ),
    re.compile(r"(导出|下载).{0,8}(csv|excel|xlsx)", re.I),
    re.compile(r"(发我|发给我|给我|邮件给我).{0,16}(csv|excel|xlsx|明细|数据表)", re.I),
)

#: 天气/气温是系统没有的数据源；只拦“问天气”本身，不拦“台风天门店营业吗”这类制度问题。
_WEATHER = re.compile(r"(天气|下雨|降雨|气温|温度|晴天|阴天|下雪)")
_WEATHER_ASK = re.compile(r"(怎么样|如何|多少度|会不会|下不下|有没有雨|冷不冷|热不热)")
_WEATHER_BUSINESS = re.compile(r"(门店|营业|闭店|停业|S0\d|外卖|排班)")


def _squash(text: str) -> str:
    return re.sub(r"[\s，。！？!?~～、,.;；:：]+", "", text or "").lower()


def is_pure_symbol(text: str) -> bool:
    """没有汉字、字母、数字，只有标点/符号/空白。"""
    return bool(text.strip()) and not re.search(r"[\w\u4e00-\u9fff]", text)


def triage(question: str) -> Optional[Decision]:
    text = (question or "").strip()
    if not text:
        return Decision(
            "clarify",
            "empty",
            "没有收到问题内容，请再说一次。可以问经营数字，例如“6月净营业额是多少”。",
        )
    if _squash(text) in _GREETINGS:
        return Decision(
            "clarify",
            "greeting",
            "你好，我可以帮你查经营数字，也可以查知识库里的规定。"
            "比如“6月净营业额是多少”“外卖订单多久内可以申请退款”。",
        )
    if is_pure_symbol(text):
        return Decision(
            "clarify",
            "pure_symbol",
            "这句话里没有可识别的信息，无法判断具体问题。请补充要查的指标、时间或门店，"
            "例如“7月S02的净营业额是多少”。",
        )

    if (
        _WEATHER.search(text)
        and _WEATHER_ASK.search(text)
        and not _WEATHER_BUSINESS.search(text)
    ):
        return Decision(
            "refusal",
            "no_weather_data",
            "系统没有天气数据，也没有接天气预报接口，所以答不了天气。"
            "如果是想问天气对营业的影响，可以问某天某家店的营业额或相关通知。",
        )

    if _UNSUPPORTED_METRIC.search(text) and _ASKS_VALUE.search(text):
        metric = _UNSUPPORTED_METRIC.search(text).group(1)
        return Decision(
            "refusal",
            "unsupported_metric",
            "数据库里只有销售明细（商品、数量、金额、支付方式），没有成本、库存、会员等表，"
            "所以算不出“%s”。知识库里也没有可以替代的成文口径，我不能编一个数字。" % metric,
        )

    if any(pattern.search(text) for pattern in _EXPORT_PATTERNS):
        return Decision(
            "refusal",
            "export_request",
            "系统只提供查询接口，不能导出或下载数据表，也不能修改数据库。"
            "如果你要某段时间的数字，我可以直接查给你。",
        )
    return None
