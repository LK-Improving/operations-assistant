from __future__ import annotations

import json
import re
import uuid
from collections.abc import AsyncIterator
from typing import Any

from core.llm import LLMClient, LLMResponse, LLMStreamChunk, ToolCallRequest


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
    result = next(
        (
            m
            for m in reversed(messages[start:])
            if m["role"] == "tool" and m.get("name") == "get_metrics"
        ),
        None,
    )
    if result:
        reply = _report(result["content"], text, history)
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
        elif not any(t["function"]["name"] == "get_metrics" for t in tools or []):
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
