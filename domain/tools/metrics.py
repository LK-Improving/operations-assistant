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
