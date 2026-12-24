from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from core.context import AgentState

_WHY_CONVERSION = re.compile(r"为什么|为何|原因|怎么会")


@dataclass(frozen=True)
class ChannelConversion:
    """单个渠道的占比与转化率，均为未四舍五入的比例。"""

    channel: str
    visitors_before: int
    visitors_after: int
    buyers_before: int
    buyers_after: int
    share_before: float
    share_after: float
    rate_before: float
    rate_after: float
    mix_effect: float
    rate_effect: float
    interaction: float


@dataclass(frozen=True)
class ConversionAnalysis:
    """今天相对昨天的转化率分解。效应单位是转化率比例，不是百分点。"""

    status: Literal["ok", "incomplete", "undefined"]
    reason: str = ""
    visitors_before: int = 0
    visitors_after: int = 0
    buyers_before: int = 0
    buyers_after: int = 0
    rate_before: float | None = None
    rate_after: float | None = None
    overall_change: float | None = None
    mix_effect: float | None = None
    rate_effect: float | None = None
    interaction: float | None = None
    channels: tuple[ChannelConversion, ...] = ()
    missing_channels: tuple[str, ...] = ()


def format_percent(ratio: float) -> str:
    """展示层：比例转为百分数，保留两位小数。"""
    return f"{round(ratio * 100, 2):g}%"


def format_effect_pp(effect: float) -> str:
    """展示层：转化率比例转为百分点，保留两位小数。"""
    rounded = round(effect * 100, 2)
    if rounded == 0:
        return "0个百分点"
    sign = "正" if rounded > 0 else "负"
    return f"{sign}{abs(rounded):g}个百分点"


def analyze_channel_conversion(
    today: Mapping[str, Any],
    yesterday: Mapping[str, Any],
) -> ConversionAnalysis:
    """分解今天相对昨天的转化率变化。只使用访客数和支付买家数。"""
    current, current_error = _rows(today)
    baseline, baseline_error = _rows(yesterday)
    if current is None or baseline is None:
        return ConversionAnalysis(status="undefined", reason=current_error or baseline_error)

    missing = tuple(sorted(set(current) ^ set(baseline)))
    if missing:
        return ConversionAnalysis(status="incomplete", reason="渠道集合不一致", missing_channels=missing)

    visitors_before = sum(item[0] for item in baseline.values())
    visitors_after = sum(item[0] for item in current.values())
    buyers_before = sum(item[1] for item in baseline.values())
    buyers_after = sum(item[1] for item in current.values())
    if visitors_before == 0 or visitors_after == 0:
        return _totals(visitors_before, visitors_after, buyers_before, buyers_after, "访客数为 0，无法计算转化率")
    if any(visitors == 0 for visitors, _buyers in (*baseline.values(), *current.values())):
        return _totals(visitors_before, visitors_after, buyers_before, buyers_after, "存在访客数为 0 的渠道")

    rate_before = buyers_before / visitors_before
    rate_after = buyers_after / visitors_after
    mix = rate = cross = 0.0
    channels: list[ChannelConversion] = []
    for name in _order(yesterday, baseline):
        visitors_old, buyers_old = baseline[name]
        visitors_new, buyers_new = current[name]
        share_before = visitors_old / visitors_before
        share_after = visitors_new / visitors_after
        channel_before = buyers_old / visitors_old
        channel_after = buyers_new / visitors_new
        mix_effect = (share_after - share_before) * channel_before
        rate_effect = share_before * (channel_after - channel_before)
        interaction = (share_after - share_before) * (channel_after - channel_before)
        mix += mix_effect
        rate += rate_effect
        cross += interaction
        channels.append(
            ChannelConversion(
                channel=name,
                visitors_before=visitors_old,
                visitors_after=visitors_new,
                buyers_before=buyers_old,
                buyers_after=buyers_new,
                share_before=share_before,
                share_after=share_after,
                rate_before=channel_before,
                rate_after=channel_after,
                mix_effect=mix_effect,
                rate_effect=rate_effect,
                interaction=interaction,
            )
        )
    return ConversionAnalysis(
        status="ok",
        visitors_before=visitors_before,
        visitors_after=visitors_after,
        buyers_before=buyers_before,
        buyers_after=buyers_after,
        rate_before=rate_before,
        rate_after=rate_after,
        overall_change=rate_after - rate_before,
        mix_effect=mix,
        rate_effect=rate,
        interaction=cross,
        channels=tuple(channels),
    )


def _totals(
    visitors_before: int,
    visitors_after: int,
    buyers_before: int,
    buyers_after: int,
    reason: str,
) -> ConversionAnalysis:
    return ConversionAnalysis(
        status="undefined",
        reason=reason,
        visitors_before=visitors_before,
        visitors_after=visitors_after,
        buyers_before=buyers_before,
        buyers_after=buyers_after,
    )


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _rows(payload: Mapping[str, Any]) -> tuple[dict[str, tuple[int, int]] | None, str]:
    channels = payload.get("channels")
    if not isinstance(channels, list) or not channels:
        return None, "渠道明细缺失"
    rows: dict[str, tuple[int, int]] = {}
    for item in channels:
        if not isinstance(item, Mapping):
            return None, "渠道明细无效"
        name = item.get("channel")
        visitors = _count(item.get("visitors"))
        buyers = _count(item.get("paying_buyers"))
        if not isinstance(name, str) or not name.strip():
            return None, "渠道名称无效"
        if name in rows:
            return None, "渠道名称重复"
        if visitors is None or buyers is None:
            return None, "渠道数量无效"
        rows[name] = (visitors, buyers)
    return rows, ""


def clear_conversion_analysis_for_new_turn(state: AgentState) -> None:
    """新一轮节点首次进入时丢掉上一轮结果，避免后续步骤误用。"""
    if state.step_count <= 1:
        state.data.pop("conversion_analysis", None)


def record_conversion_analysis(state: AgentState, *, run_id: str | None = None) -> None:
    """用当前用户消息之后的有效回执写入结果。收集过程中不清除本轮已写入的数据。"""
    payload = conversion_analysis_from_messages(state.messages)
    if payload is not None:
        if run_id:
            payload["run_id"] = run_id
        state.data["conversion_analysis"] = payload
        return
    if state.data.get("needs_continue"):
        return
    state.data.pop("conversion_analysis", None)


def conversion_analysis_from_messages(messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    """只接受当前请求里成对、可计算的渠道回执，不读取更早轮次。"""
    text, turn = _current_turn(messages)
    if "转化率" not in text or _WHY_CONVERSION.search(text) is None:
        return None
    metrics = _metrics_in_turn(turn)
    if metrics is None:
        return None
    conv_change = metrics.get("conversion_change_pp")
    if isinstance(conv_change, bool) or not isinstance(conv_change, (int, float)) or conv_change >= 0:
        return None
    current_day = str(metrics.get("day", "")).strip()
    baseline_day = str(metrics.get("previous_day", "")).strip()
    if not current_day or not baseline_day or baseline_day == current_day:
        return None
    channels = _channels_in_turn(turn)
    current = channels.get(current_day)
    baseline = channels.get(baseline_day)
    if current is None or baseline is None:
        return None
    analysis = analyze_channel_conversion(current, baseline)
    if analysis.status != "ok" or analysis.overall_change is None:
        return None
    source = current.get("source")
    if not isinstance(source, str) or source != baseline.get("source"):
        source = "get_channel_metrics"
    return {
        "status": analysis.status,
        "tool": "get_channel_metrics",
        "source": source,
        "current_day": current_day,
        "baseline_day": baseline_day,
        "overall_change": analysis.overall_change,
        "mix_effect": analysis.mix_effect,
        "rate_effect": analysis.rate_effect,
        "interaction": analysis.interaction,
        "rate_before": analysis.rate_before,
        "rate_after": analysis.rate_after,
        "visitors_before": analysis.visitors_before,
        "visitors_after": analysis.visitors_after,
        "buyers_before": analysis.buyers_before,
        "buyers_after": analysis.buyers_after,
    }


def _current_turn(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    start = -1
    for index, message in enumerate(messages):
        if message.get("role") == "user":
            start = index
    if start < 0:
        return "", []
    return str(messages[start].get("content", "")).strip(), messages[start + 1 :]


def _json_object(content: object) -> dict[str, Any] | None:
    if not isinstance(content, str):
        return None
    try:
        row = json.loads(content)
    except (ValueError, TypeError):
        return None
    return row if isinstance(row, dict) else None


def _metrics_in_turn(turn: list[dict[str, Any]]) -> dict[str, Any] | None:
    found: dict[str, Any] | None = None
    for message in turn:
        if message.get("role") != "tool" or message.get("name") != "get_metrics":
            continue
        row = _json_object(message.get("content"))
        if row is None or row.get("found") is False:
            continue
        day = row.get("day")
        gmv = row.get("gmv_yuan")
        if (
            isinstance(day, str)
            and day.strip()
            and not isinstance(gmv, bool)
            and isinstance(gmv, (int, float))
            and math.isfinite(float(gmv))
            and "conversion_pct" in row
        ):
            found = row
    return found


def _channels_in_turn(turn: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for message in turn:
        if message.get("role") != "tool" or message.get("name") != "get_channel_metrics":
            continue
        row = _json_object(message.get("content"))
        if row is None or row.get("found") is False:
            continue
        day = row.get("day")
        channels = row.get("channels")
        if (
            isinstance(day, str)
            and day.strip()
            and isinstance(channels, list)
            and not isinstance(row.get("visitors"), bool)
            and isinstance(row.get("visitors"), int)
            and not isinstance(row.get("paying_buyers"), bool)
            and isinstance(row.get("paying_buyers"), int)
        ):
            found[day.strip()] = row
    return found


def _order(payload: Mapping[str, Any], rows: dict[str, tuple[int, int]]) -> list[str]:
    names: list[str] = []
    for item in payload.get("channels", []):
        if isinstance(item, Mapping) and item.get("channel") in rows:
            names.append(str(item["channel"]))
    return names
