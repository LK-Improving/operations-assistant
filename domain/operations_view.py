from __future__ import annotations

import json
import math
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from core.context import AgentState
from domain.analysis.conversion import format_effect_pp

_WHY = re.compile(r"为什么|为何|原因|怎么会")
_PREFERRED_DAY_ORDER = ("前天", "昨天", "今天")


class DailyMetric(BaseModel):
    """已验证的整体指标。访客数即 UV。"""

    day: str
    metric_date: str | None = None
    visitors: int
    paying_buyers: int
    paid_orders: int | None = None
    gmv_yuan: int | float
    cancelled_yuan: int | float | None = None
    test_order_yuan: int | float | None = None
    refund_yuan: int | float | None = None
    net_gmv_yuan: int | float | None = None
    conversion_pct: float
    source: str
    previous_day: str | None = None
    visitors_change_pct: float | None = None
    buyers_change_pct: float | None = None
    gmv_change_pct: float | None = None
    net_gmv_change_pct: float | None = None
    conversion_change_pp: float | None = None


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

    source: str = ""
    metrics: list[DailyMetric] = Field(default_factory=list)
    conversion: ConversionView


def project_session_operations(state: AgentState) -> OperationsView:
    """会话级聚合投影：汇总整个会话已验证的工具回执与最新分解结果。"""
    metrics = _latest_metrics(state.messages)
    conversion = _conversion(state)
    source = metrics[-1].source if metrics else (conversion.source or "")
    return OperationsView(source=source, metrics=metrics, conversion=conversion)


def project_turn_operations(
    state: AgentState,
    *,
    run_id: str | None = None,
) -> OperationsView:
    """单轮作用域投影：严格仅读取最后一条 user 消息之后的本轮工具回执。"""
    text, turn_messages = _current_turn_slice(state.messages)
    metrics = _latest_metrics(turn_messages)
    conversion = _conversion_for_turn(state, text=text, run_id=run_id)
    source = metrics[-1].source if metrics else (conversion.source or "")
    return OperationsView(
        source=source,
        metrics=metrics,
        conversion=conversion,
    )


def project_operations(state: AgentState) -> OperationsView:
    """向后兼容别名：默认返回会话级聚合投影。"""
    return project_session_operations(state)


def _latest_metrics(messages: list[dict[str, Any]]) -> list[DailyMetric]:
    found: dict[str, DailyMetric] = {}
    for message in messages:
        if message.get("role") != "tool" or message.get("name") != "get_metrics":
            continue
        row = _object(message.get("content"))
        metric = _metric(row)
        if metric is not None:
            found[metric.day] = metric
    ordered_keys = [day for day in _PREFERRED_DAY_ORDER if day in found]
    ordered_keys.extend(day for day in found if day not in _PREFERRED_DAY_ORDER)
    return [found[day] for day in ordered_keys]


def _metric(row: dict[str, Any] | None) -> DailyMetric | None:
    if row is None or row.get("found") is False:
        return None
    day = row.get("day")
    if not isinstance(day, str) or not day.strip():
        return None
    visitors = _count(row.get("visitors"))
    buyers = _count(row.get("paying_buyers"))
    gmv = _amount(row.get("gmv_yuan"))
    conversion = _ratio(row.get("conversion_pct"))
    source = row.get("source")
    if visitors is None or buyers is None or gmv is None or not isinstance(source, str):
        return None
    if conversion is None:
        return None
    previous_day = row.get("previous_day")
    metric_date = row.get("metric_date")
    paid_orders = _count(row.get("paid_orders"))
    return DailyMetric(
        day=day.strip(),
        metric_date=metric_date if isinstance(metric_date, str) else None,
        visitors=visitors,
        paying_buyers=buyers,
        paid_orders=paid_orders,
        gmv_yuan=gmv,
        cancelled_yuan=_amount(row.get("cancelled_yuan")),
        test_order_yuan=_amount(row.get("test_order_yuan")),
        refund_yuan=_amount(row.get("refund_yuan")),
        net_gmv_yuan=_amount(row.get("net_gmv_yuan")),
        conversion_pct=conversion,
        source=source,
        previous_day=previous_day if isinstance(previous_day, str) else None,
        visitors_change_pct=_ratio(row.get("visitors_change_pct")),
        buyers_change_pct=_ratio(row.get("buyers_change_pct")),
        gmv_change_pct=_ratio(row.get("gmv_change_pct")),
        net_gmv_change_pct=_ratio(row.get("net_gmv_change_pct")),
        conversion_change_pp=_ratio(row.get("conversion_change_pp")),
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


def _conversion_for_turn(
    state: AgentState,
    *,
    text: str,
    run_id: str | None = None,
) -> ConversionView:
    if not ("转化率" in text and _WHY.search(text)):
        return ConversionView(status="not_requested")
    stored = state.data.get("conversion_analysis")
    if run_id is not None and isinstance(stored, dict) and stored.get("run_id") != run_id:
        stored = None
    parsed = _stored_conversion(stored)
    if parsed is not None:
        return parsed
    return ConversionView(
        status="insufficient",
        message="证据不足，不能展示未经验证的转化率分解。",
    )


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
    if (
        not isinstance(current, str)
        or not current.strip()
        or not isinstance(baseline, str)
        or not baseline.strip()
        or not isinstance(source, str)
    ):
        return None
    return ConversionView(
        status="ok",
        current_day=current.strip(),
        baseline_day=baseline.strip(),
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


def _current_turn_slice(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    start = -1
    for index, message in enumerate(messages):
        if message.get("role") == "user":
            start = index
    if start < 0:
        return "", []
    return str(messages[start].get("content", "")).strip(), messages[start + 1 :]


def _last_user(messages: list[dict[str, Any]]) -> str:
    text, _ = _current_turn_slice(messages)
    return text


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


def _amount(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(float(value)):
        return None
    return value


def _ratio(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None
