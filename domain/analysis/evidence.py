from __future__ import annotations

import json
import re
from typing import Any

from core.context import AgentState
from core.events import AgentEvent, EventType
from domain.analysis.conversion import analyze_channel_conversion, format_effect_pp, format_percent

_WHY = re.compile(r"为什么|为何|原因|怎么会")
_METRIC = re.compile(
    r"指标|运营数据|日报|访客|流量|转化率|支付人数|买家|成交额|销售额|gmv|uv",
    re.I,
)
_DATE_ONLY = re.compile(r"(?:那|那么)?(?:今天|今日|昨天|昨日)(?:呢|的呢)?[？?。！!]*")
# 这些是固定的操作说明，不是经营结论。其余无回执文本一律不发布。
_OPERATIONAL_REPLIES = frozenset(
    {
        "请问要查询什么指标？",
        "模拟日报仅支持今天或昨天。",
        "当前身份无法使用运营指标查询工具。",
        "当前为只读模式，无法修改运营数据。",
        "已达到步数上限，未取得运营指标。",
        "未取得有效的运营指标，无法分析。",
    }
)

NO_EVIDENCE = "当前请求没有有效的运营指标回执，不能把模型直接生成的数值或归因当作结论。"
INSUFFICIENT_CHANNELS = (
    "渠道证据不足，不能计算流量占比效应、渠道转化率效应或交叉项。"
    "无法确定下降的业务原因。待验证假设需要今天和昨天的完整分渠道回执，不能当作事实。"
)


def requires_evidence(text: str) -> bool:
    stripped = text.strip()
    if "转化率" in stripped and _WHY.search(stripped):
        return True
    if _DATE_ONLY.fullmatch(stripped):
        return True
    return _METRIC.search(stripped) is not None


def change_text(value: float, unit: str) -> str:
    if value == 0:
        return "持平"
    return f"{'上升' if value > 0 else '下降'}{abs(value):g}{unit}"


def metrics_history(messages: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    history: dict[str, dict[str, Any]] = {}
    for message in reversed(messages):
        row = _metrics_row(message)
        if row is None:
            continue
        history.setdefault(str(row["day"]), row)
        if len(history) == 2:
            break
    return history


def report_metrics(content: str, text: str, history: dict[str, dict[str, Any]]) -> str:
    try:
        data = json.loads(content)
        gmv = change_text(data["gmv_change_pct"], "%")
        conversion = change_text(data["conversion_change_pp"], "个百分点")
        day, previous = data["day"], data["previous_day"]
        header = _json_header(data)
        if "转化率" in text and _WHY.search(text):
            facts = _conversion_facts(data)
            if data["conversion_change_pp"] >= 0:
                return header + facts + "数据未显示下降。"
            baseline = history.get(previous)
            if baseline and baseline.get("visitors") and baseline.get("paying_buyers"):
                visitor_change = (data["visitors"] / baseline["visitors"] - 1) * 100
                buyer_change = (data["paying_buyers"] / baseline["paying_buyers"] - 1) * 100
                facts += (
                    f"访客数{change_text(visitor_change, '%')}，"
                    f"支付买家数{change_text(buyer_change, '%')}，"
                    "支付买家在访客中的占比降低。"
                )
            return (
                header + facts + "现有汇总数据无法确定下降原因。"
                "待验证假设是流量渠道占比发生变化，可对比两天各渠道的访客占比和支付转化率。"
            )
        if re.search(r"GMV|成交额|销售额", text, re.I):
            amount = ""
            if previous in history:
                delta = data["gmv_yuan"] - history[previous]["gmv_yuan"]
                amount = f"（{change_text(delta, '元')}）"
            return header + f"{day} GMV 为{data['gmv_yuan']}元，较{previous}{gmv}{amount}。"
        return (
            header + f"{day}有{data['visitors']}名访客，"
            f"其中{data['paying_buyers']}人支付。成交额为{data['gmv_yuan']}元，"
            f"较{previous}{gmv}，支付转化率为{data['conversion_pct']:g}%，{conversion}。"
        )
    except (ValueError, KeyError, TypeError):
        return "未取得有效的运营指标，无法分析。"


def trusted_answer(messages: list[dict[str, Any]]) -> str | None:
    """证据约束下应对外展示的回答。非指标请求返回 None。"""
    text, start = _last_user(messages)
    if not requires_evidence(text):
        return None
    turn = messages[start + 1 :]
    metrics = _last_metrics(turn)
    if metrics is None:
        return NO_EVIDENCE
    history = metrics_history(messages[:start])
    if not ("转化率" in text and _WHY.search(text)):
        return report_metrics(json.dumps(metrics, ensure_ascii=False), text, history)
    if metrics.get("conversion_change_pp", 0) >= 0:
        return _json_header(metrics) + _conversion_facts(metrics) + "数据未显示下降。"
    facts = _movement_facts(metrics, history, _channels(turn).get(str(metrics.get("previous_day"))))
    previous_day = str(metrics.get("previous_day", ""))
    if previous_day not in ("今天", "昨天"):
        return (
            _json_header(metrics) + facts + "分渠道数据不能对照这一天的前一天。"
            "无法确定下降原因。待验证假设仍缺少渠道对照。"
        )
    channels = _channels(turn)
    current = channels.get(str(metrics.get("day")))
    baseline = channels.get(previous_day)
    if current is None or baseline is None:
        return _json_header(metrics) + facts + INSUFFICIENT_CHANNELS
    return _json_header(metrics) + facts + _channel_math(current, baseline)


def revise_final_answer(state: AgentState) -> str | None:
    """返回需要替换的最终回答；不需要替换时返回 None。"""
    if state.data.get("needs_continue"):
        return None
    trusted = trusted_answer(state.messages)
    if trusted is None or state.final_answer == trusted:
        return None
    if trusted == NO_EVIDENCE and state.final_answer in _OPERATIONAL_REPLIES:
        return None
    return trusted


def apply_final_answer(state: AgentState, text: str) -> None:
    state.final_answer = text
    if state.paused_state is not None:
        state.paused_state.partial_text = text
    for message in reversed(state.messages):
        if message.get("role") == "assistant" and not message.get("tool_calls"):
            message["content"] = text
            return
    state.add_assistant_message(content=text)


def controlled_text_event(state: AgentState, ctx_trace: str, ctx_session: str, text: str) -> AgentEvent:
    return AgentEvent(
        type=EventType.TEXT_DONE,
        data={"content": text},
        trace_id=ctx_trace,
        session_id=ctx_session,
        node="operations_agent",
    )


def _json_header(data: dict[str, Any]) -> str:
    body = json.dumps(data, ensure_ascii=False, indent=2)
    return f"```json\n{body}\n```\n按{data['source']}，"


def _conversion_facts(data: dict[str, Any]) -> str:
    conversion = change_text(data["conversion_change_pp"], "个百分点")
    return (
        f"{data['day']}支付转化率为{data['paying_buyers']} ÷ {data['visitors']}"
        f" = {data['conversion_pct']:g}%，较{data['previous_day']}{conversion}。"
    )


def _movement_facts(
    data: dict[str, Any],
    history: dict[str, dict[str, Any]],
    previous_channel: dict[str, Any] | None,
) -> str:
    facts = _conversion_facts(data)
    visitors = buyers = None
    if previous_channel is not None:
        visitors = previous_channel.get("visitors")
        buyers = previous_channel.get("paying_buyers")
    else:
        baseline = history.get(data["previous_day"])
        if baseline:
            visitors = baseline.get("visitors")
            buyers = baseline.get("paying_buyers")
    if visitors and buyers:
        visitor_change = (data["visitors"] / visitors - 1) * 100
        buyer_change = (data["paying_buyers"] / buyers - 1) * 100
        facts += (
            f"访客数{change_text(visitor_change, '%')}，"
            f"支付买家数{change_text(buyer_change, '%')}。"
        )
    return facts


def _channel_math(current: dict[str, Any], previous: dict[str, Any]) -> str:
    analysis = analyze_channel_conversion(current, previous)
    if (
        analysis.status != "ok"
        or analysis.mix_effect is None
        or analysis.rate_effect is None
        or analysis.interaction is None
    ):
        return INSUFFICIENT_CHANNELS
    shares = [
        f"{item.channel}{format_percent(item.share_before)}到{format_percent(item.share_after)}"
        for item in analysis.channels
    ]
    rates = [
        (
            f"{item.channel}{format_percent(item.rate_before)}到{format_percent(item.rate_after)}"
            f"（{change_text((item.rate_after - item.rate_before) * 100, '个百分点')}）"
        )
        for item in analysis.channels
    ]
    return (
        "各渠道流量占比变化：" + "，".join(shares) + "。"
        "各渠道内部转化率变化：" + "，".join(rates) + "。"
        f"数学贡献：流量占比效应{format_effect_pp(analysis.mix_effect)}，"
        f"渠道转化率效应{format_effect_pp(analysis.rate_effect)}，"
        f"交叉项{format_effect_pp(analysis.interaction)}，三者相加等于整体转化率变化。"
        "以上只是模拟回执支持的计算，不是业务原因。"
        "无法确定下降的业务原因。待验证假设是投放或活动策略改变了渠道结构，"
        "该假设尚未证实，不能当作事实。"
    )


def _last_user(messages: list[dict[str, Any]]) -> tuple[str, int]:
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "user":
            return str(messages[index].get("content", "")).strip(), index
    return "", -1


def _metrics_row(message: dict[str, Any]) -> dict[str, Any] | None:
    if message.get("role") != "tool" or message.get("name") != "get_metrics":
        return None
    try:
        row = json.loads(message.get("content", ""))
    except (ValueError, TypeError):
        return None
    if (
        isinstance(row, dict)
        and row.get("day") in ("今天", "昨天")
        and isinstance(row.get("gmv_yuan"), int)
        and "conversion_pct" in row
    ):
        return row
    return None


def _last_metrics(turn: list[dict[str, Any]]) -> dict[str, Any] | None:
    found: dict[str, Any] | None = None
    for message in turn:
        row = _metrics_row(message)
        if row is not None:
            found = row
    return found


def _channels(turn: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for message in turn:
        if message.get("role") != "tool" or message.get("name") != "get_channel_metrics":
            continue
        try:
            row = json.loads(message.get("content", ""))
        except (ValueError, TypeError):
            continue
        channels = row.get("channels") if isinstance(row, dict) else None
        if (
            isinstance(row, dict)
            and row.get("day") in ("今天", "昨天")
            and isinstance(channels, list)
            and isinstance(row.get("visitors"), int)
            and isinstance(row.get("paying_buyers"), int)
        ):
            found[str(row["day"])] = row
    return found
