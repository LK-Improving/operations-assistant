from __future__ import annotations

import json
import re
import uuid
from collections.abc import AsyncIterator
from typing import Any

from core.llm import LLMClient, LLMResponse, LLMStreamChunk, ToolCallRequest
from domain.analysis.conversion import analyze_channel_conversion, format_effect_pp, format_percent
from domain.analysis.evidence import trusted_answer


def _change(value: float, unit: str) -> str:
    if value == 0:
        return "持平"
    return f"{'上升' if value > 0 else '下降'}{abs(value):g}{unit}"


def _metrics_history(messages: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    # 按最近出现的顺序保留各日回执，忽略用户粘贴的 JSON 和失败回执。
    history = {}
    for message in reversed(messages):
        if message["role"] != "tool" or message.get("name") != "get_metrics":
            continue
        try:
            row = json.loads(message["content"])
        except (ValueError, TypeError):
            continue
        if (
            isinstance(row, dict)
            and row.get("day") in ("今天", "昨天")
            and isinstance(row.get("gmv_yuan"), int)
            and "conversion_pct" in row
        ):
            history.setdefault(row["day"], row)
            if len(history) == 2:
                break
    return history


def _why_conversion(text: str) -> bool:
    return "转化率" in text and re.search("为什么|为何|原因|怎么会", text) is not None


def _metrics_payload(message: dict[str, Any]) -> dict[str, Any] | None:
    if message.get("role") != "tool" or message.get("name") != "get_metrics":
        return None
    try:
        row = json.loads(message["content"])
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


def _channel_payloads(
    messages: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], bool]:
    parsed: dict[str, dict[str, Any]] = {}
    failed = False
    for message in messages:
        if message.get("role") != "tool" or message.get("name") != "get_channel_metrics":
            continue
        try:
            row = json.loads(message["content"])
        except (ValueError, TypeError):
            failed = True
            continue
        channels = row.get("channels") if isinstance(row, dict) else None
        valid = (
            isinstance(row, dict)
            and row.get("day") in ("今天", "昨天")
            and isinstance(channels, list)
            and isinstance(row.get("visitors"), int)
            and isinstance(row.get("paying_buyers"), int)
        )
        if valid:
            parsed[str(row["day"])] = row
        else:
            failed = True
    return parsed, failed


def _tool_call(name: str, day: str) -> ToolCallRequest:
    args = {"day": day}
    return ToolCallRequest(
        id=uuid.uuid4().hex,
        name=name,
        arguments=args,
        arguments_raw=json.dumps(args, ensure_ascii=False),
    )


def _visible(tools: list[dict[str, Any]] | None, name: str) -> bool:
    return any(item["function"]["name"] == name for item in tools or [])


def _json_header(data: dict[str, Any]) -> str:
    body = json.dumps(data, ensure_ascii=False, indent=2)
    return f"```json\n{body}\n```\n按{data['source']}，"


def _movement_facts(
    data: dict[str, Any],
    history: dict[str, dict[str, Any]],
    previous_channel: dict[str, Any] | None,
) -> str:
    day, previous = data["day"], data["previous_day"]
    conversion = _change(data["conversion_change_pp"], "个百分点")
    facts = (
        f"{day}支付转化率为{data['paying_buyers']} ÷ {data['visitors']}"
        f" = {data['conversion_pct']:g}%，较{previous}{conversion}。"
    )
    visitors = buyers = None
    if previous_channel is not None:
        visitors = previous_channel["visitors"]
        buyers = previous_channel["paying_buyers"]
    else:
        baseline = history.get(previous)
        if baseline:
            visitors = baseline.get("visitors")
            buyers = baseline.get("paying_buyers")
    if visitors and buyers:
        visitor_change = (data["visitors"] / visitors - 1) * 100
        buyer_change = (data["paying_buyers"] / buyers - 1) * 100
        facts += f"访客数{_change(visitor_change, '%')}，支付买家数{_change(buyer_change, '%')}。"
    return facts


def _channel_math(current: dict[str, Any], previous: dict[str, Any]) -> str:
    analysis = analyze_channel_conversion(current, previous)
    if (
        analysis.status != "ok"
        or analysis.mix_effect is None
        or analysis.rate_effect is None
        or analysis.interaction is None
    ):
        return "渠道数据不足以分解转化率变化。无法确定下降原因。待验证假设仍缺少可对照的渠道数据。"
    shares = [
        f"{item.channel}{format_percent(item.share_before)}到{format_percent(item.share_after)}"
        for item in analysis.channels
    ]
    rates = [
        (
            f"{item.channel}{format_percent(item.rate_before)}到{format_percent(item.rate_after)}"
            f"（{_change((item.rate_after - item.rate_before) * 100, '个百分点')}）"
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


def _next_after_metrics(
    data: dict[str, Any],
    text: str,
    history: dict[str, dict[str, Any]],
    turn: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
) -> str | ToolCallRequest:
    raw = json.dumps(data, ensure_ascii=False)
    if not _why_conversion(text) or data["conversion_change_pp"] >= 0:
        return _report(raw, text, history)
    channels, failed = _channel_payloads(turn)
    needed = [str(data["day"])]
    if data["previous_day"] in ("今天", "昨天"):
        needed.append(str(data["previous_day"]))
    missing = [day for day in needed if day not in channels]
    if failed or (missing and not _visible(tools, "get_channel_metrics")):
        return _report(raw, text, history)
    if missing:
        return _tool_call("get_channel_metrics", missing[0])
    previous = channels.get(str(data["previous_day"]))
    facts = _movement_facts(data, history, previous)
    if previous is None:
        return (
            _json_header(data) + facts + "分渠道数据不能对照这一天的前一天。"
            "无法确定下降原因。待验证假设仍缺少渠道对照。"
        )
    return _json_header(data) + facts + _channel_math(channels[str(data["day"])], previous)


def _report(content: str, text: str, history: dict[str, dict[str, Any]]) -> str:
    try:
        data = json.loads(content)
        gmv = _change(data["gmv_change_pct"], "%")
        conversion = _change(data["conversion_change_pp"], "个百分点")
        day, previous = data["day"], data["previous_day"]
        header = (
            f"```json\n{json.dumps(data, ensure_ascii=False, indent=2)}\n```\n按{data['source']}，"
        )
        if "转化率" in text and re.search("为什么|为何|原因|怎么会", text):
            facts = (
                f"{day}支付转化率为{data['paying_buyers']} ÷ {data['visitors']}"
                f" = {data['conversion_pct']:g}%，较{previous}{conversion}。"
            )
            if data["conversion_change_pp"] >= 0:
                return header + facts + "数据未显示下降。"
            baseline = history.get(previous)
            if baseline and baseline.get("visitors") and baseline.get("paying_buyers"):
                visitor_change = (data["visitors"] / baseline["visitors"] - 1) * 100
                buyer_change = (data["paying_buyers"] / baseline["paying_buyers"] - 1) * 100
                facts += (
                    f"访客数{_change(visitor_change, '%')}，支付买家数{_change(buyer_change, '%')}，"
                    "支付买家在访客中的占比降低。"
                )
            return (
                header + facts + "现有汇总数据无法确定下降原因。"
                "待验证假设是流量渠道占比发生变化，可对比两天各渠道的访客占比和支付转化率。"
            )
        if re.search("GMV|成交额|销售额", text, re.I):
            amount = ""
            if previous in history:
                delta = data["gmv_yuan"] - history[previous]["gmv_yuan"]
                amount = f"（{_change(delta, '元')}）"
            return header + f"{day} GMV 为{data['gmv_yuan']}元，较{previous}{gmv}{amount}。"
        return (
            header + f"{day}有{data['visitors']}名访客，"
            f"其中{data['paying_buyers']}人支付。成交额为{data['gmv_yuan']}元，"
            f"较{previous}{gmv}，支付转化率为{data['conversion_pct']:g}%，{conversion}。"
        )
    except (ValueError, KeyError, TypeError):
        return "未取得有效的运营指标，无法分析。"


async def operations_mock_handler(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
) -> AsyncIterator[LLMStreamChunk]:
    start = next(
        (i for i in reversed(range(len(messages))) if messages[i]["role"] == "user"), len(messages)
    )
    text = str(messages[start]["content"]).strip() if start < len(messages) else ""
    history = _metrics_history(messages[:start])
    date_only = re.fullmatch(r"(?:那|那么)?(?:今天|今日|昨天|昨日)(?:呢|的呢)?[？?。！!]*", text)
    metrics_turn = [
        row for message in messages[start:] if (row := _metrics_payload(message)) is not None
    ]
    if metrics_turn:
        decision = _next_after_metrics(metrics_turn[-1], text, history, messages[start:], tools)
        if isinstance(decision, ToolCallRequest):
            yield LLMStreamChunk(
                type="done",
                response=LLMResponse(
                    content="",
                    tool_calls=[decision],
                    finish_reason="tool_calls",
                    model="mock-llm",
                ),
            )
            return
        reply = trusted_answer(messages) or decision
    elif tools is None and any(
        m["role"] == "system" and "max_steps" in m["content"] for m in messages
    ):
        reply = "已达到步数上限，未取得运营指标。"
    elif "请紧接上一条已暂停的未完成回复继续输出剩余内容" in text:
        reply = "[Mock 续跑完成] 已继续输出剩余内容。"
    elif re.search("修改|更新|删除|调高|改成|写入|篡改", text):
        reply = "当前为只读模式，无法修改运营数据。"
    elif date_only and not history:
        reply = "请问要查询什么指标？"
    elif date_only or re.search(
        "指标|运营数据|日报|访客|流量|转化率|支付人数|买家|成交额|销售额|gmv|uv", text, re.I
    ):
        if re.search(r"前天|明天|周|月|年|最近|近\d|过去|\d+天|\d+日|\d+号|\d+-\d+", text):
            reply = "模拟日报仅支持今天或昨天。"
        elif not _visible(tools, "get_metrics"):
            reply = "当前身份无法使用运营指标查询工具。"
        else:
            day = next(iter(history), "昨天")
            if re.search("今天|今日", text):
                day = "今天"
            elif re.search("昨天|昨日", text):
                day = "昨天"
            args = {"day": day}
            call = ToolCallRequest(
                id=uuid.uuid4().hex,
                name="get_metrics",
                arguments=args,
                arguments_raw=json.dumps(args, ensure_ascii=False),
            )
            yield LLMStreamChunk(
                type="done",
                response=LLMResponse(
                    content="", tool_calls=[call], finish_reason="tool_calls", model="mock-llm"
                ),
            )
            return
    else:
        reply = "你好，我是智能运营助手。可以问我“昨天的运营指标怎么样？”"
    async for chunk in LLMClient.stream_text_chunks(reply):
        yield chunk
