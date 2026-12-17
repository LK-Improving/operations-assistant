from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from core.context import RuntimeContext
from core.registry import register_tool

# 相对日期的固定模拟快照，前天只用于昨天的环比计算。
_DAILY = {
    "前天": (10000, 400, 80000),
    "昨天": (12000, 600, 108000),
    "今天": (15000, 675, 121500),
}

# 今天、昨天的渠道拆分必须分别加总为上面的访客数和支付买家数。
_CHANNELS = {
    "昨天": (
        ("自然流量", 8000, 480),
        ("广告流量", 3000, 90),
        ("活动流量", 1000, 30),
    ),
    "今天": (
        ("自然流量", 7500, 375),
        ("广告流量", 6000, 240),
        ("活动流量", 1500, 60),
    ),
}


@register_tool(roles=["guest", "user", "admin"], tags=["operations", "read"])
def get_metrics(
    ctx: RuntimeContext,
    day: Annotated[Literal["今天", "昨天"], Field(description="模拟日报的统计日")],
) -> dict[str, str | int | float]:
    """只读查询模拟运营日报及相对前一天的变化，未指定日期时查询昨天。"""
    previous = "昨天" if day == "今天" else "前天"
    visitors, buyers, gmv = _DAILY[day]
    prev_visitors, prev_buyers, prev_gmv = _DAILY[previous]
    conversion = buyers / visitors * 100
    return {
        "source": "本地模拟数据",
        "day": day,
        "visitors": visitors,
        "paying_buyers": buyers,
        "gmv_yuan": gmv,
        "conversion_pct": round(conversion, 2),
        "previous_day": previous,
        "gmv_change_pct": round((gmv / prev_gmv - 1) * 100, 2),
        "conversion_change_pp": round(conversion - prev_buyers / prev_visitors * 100, 2),
    }


@register_tool(roles=["guest", "user", "admin"], tags=["operations", "read"])
def get_channel_metrics(
    ctx: RuntimeContext,
    day: Annotated[Literal["今天", "昨天"], Field(description="模拟日报的统计日")],
) -> dict[str, str | int | list[dict[str, str | int | float]]]:
    """只读查询模拟日报的分渠道访客和支付买家，未指定日期时查询昨天。"""
    del ctx
    rows = _CHANNELS[day]
    visitors = sum(item[1] for item in rows)
    buyers = sum(item[2] for item in rows)
    overall_visitors, overall_buyers, _gmv = _DAILY[day]
    if visitors != overall_visitors or buyers != overall_buyers:
        raise RuntimeError(f"{day}的分渠道数据与整体指标不一致")
    channels = [
        {
            "channel": name,
            "visitors": channel_visitors,
            "paying_buyers": channel_buyers,
            "visitor_share_pct": round(channel_visitors / visitors * 100, 2),
            "conversion_pct": round(channel_buyers / channel_visitors * 100, 2),
        }
        for name, channel_visitors, channel_buyers in rows
    ]
    return {
        "source": "本地模拟数据",
        "day": day,
        "visitors": visitors,
        "paying_buyers": buyers,
        "channels": channels,
    }
