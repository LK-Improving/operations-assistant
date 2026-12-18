from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from core.context import AgentState
from domain.analysis.conversion import format_effect_pp

_WHY = re.compile(r"为什么|为何|原因|怎么会")
_DAYS = ("昨天", "今天")


class DailyMetric(BaseModel):
    """已验证的整体指标。访客数即 UV。"""

    day: Literal["昨天", "今天"]
    visitors: int
    paying_buyers: int
    gmv_yuan: int
    conversion_pct: float
    source: str


class ConversionView(BaseModel):
    """转化率分解。数值是转化率比例，标签沿用既有展示函数。"""

    status: Literal["ok", "insufficient", "not_requested"]
    current_day: str | None = None
    baseline_day: str | None = None
    overall_change: float | None = None
    mix_effect: float | None = None
    rate_effect: float | None = None
    interaction: float | None = None
    overall_change_label: str | None = None
    mix_effect_label: str | None = None
    rate_effect_label: str | None = None
    interaction_label: str | None = None
    source: str | None = None
    message: str = ""


class OperationsView(BaseModel):
    """给前端的业务投影，不包含会话、Checkpoint 或 trace。"""

    source: str = "本地模拟数据"
    metrics: list[DailyMetric] = Field(default_factory=list)
    conversion: ConversionView


def project_operations(state: AgentState) -> OperationsView:
    """只从工具回执和已记录的分解结果投影，不解析回答文本。"""
    metrics = _latest_metrics(state.messages)
    source = "本地模拟数据"
    if metrics and any(item.source != source for item in metrics):
        source = metrics[-1].source
    return OperationsView(source=source, metrics=metrics, conversion=_conversion(state))


def _latest_metrics(messages: list[dict[str, Any]]) -> list[DailyMetric]:
    found: dict[str, DailyMetric] = {}
    for message in messages:
        if message.get("role") != "tool" or message.get("name") != "get_metrics":
            continue
        row = _object(message.get("content"))
        metric = _metric(row)
        if metric is not None:
            found[metric.day] = metric
    return [found[day] for day in _DAYS if day in found]


def _metric(row: dict[str, Any] | None) -> DailyMetric | None:
    if row is None or row.get("day") not in _DAYS:
        return None
    visitors = _count(row.get("visitors"))
    buyers = _count(row.get("paying_buyers"))
    gmv = _count(row.get("gmv_yuan"))
    conversion = row.get("conversion_pct")
    source = row.get("source")
    if visitors is None or buyers is None or gmv is None or not isinstance(source, str):
        return None
    if isinstance(conversion, bool) or not isinstance(conversion, (int, float)):
        return None
    return DailyMetric(
        day=row["day"],
        visitors=visitors,
        paying_buyers=buyers,
        gmv_yuan=gmv,
        conversion_pct=float(conversion),
        source=source,
    )


def _conversion(state: AgentState) -> ConversionView:
    text = _last_user(state.messages)
    stored = state.data.get("conversion_analysis")
    parsed = _stored_conversion(stored)
    if parsed is not None:
        return parsed
    if "转化率" in text and _WHY.search(text):
        return ConversionView(
            status="insufficient",
            message="证据不足，不能展示未经验证的转化率分解。",
        )
    return ConversionView(status="not_requested")


def _stored_conversion(stored: object) -> ConversionView | None:
    if not isinstance(stored, dict) or stored.get("status") != "ok":
        return None
    values: dict[str, float] = {}
    for key in ("overall_change", "mix_effect", "rate_effect", "interaction"):
        number = _ratio(stored.get(key))
        if number is None:
            return None
        values[key] = number
    current = stored.get("current_day")
    baseline = stored.get("baseline_day")
    source = stored.get("source")
    if current not in _DAYS or baseline not in _DAYS or not isinstance(source, str):
        return None
    return ConversionView(
        status="ok",
        current_day=current,
        baseline_day=baseline,
        overall_change=values["overall_change"],
        mix_effect=values["mix_effect"],
        rate_effect=values["rate_effect"],
        interaction=values["interaction"],
        overall_change_label=format_effect_pp(values["overall_change"]),
        mix_effect_label=format_effect_pp(values["mix_effect"]),
        rate_effect_label=format_effect_pp(values["rate_effect"]),
        interaction_label=format_effect_pp(values["interaction"]),
        source=source,
        message="",
    )


def _last_user(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return str(message.get("content", "")).strip()
    return ""


def _object(content: object) -> dict[str, Any] | None:
    if not isinstance(content, str):
        return None
    try:
        row = json.loads(content)
    except (ValueError, TypeError):
        return None
    return row if isinstance(row, dict) else None


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _ratio(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)
