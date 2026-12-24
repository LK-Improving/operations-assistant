from __future__ import annotations

import json
import math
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
_DATE_ONLY = re.compile(r"(?:那|那么)?(?:今天|今日|昨天|昨日|前天|前日)(?:呢|的呢)?[？?。！!]*")
# 这些是固定的操作说明，不是经营结论。其余无回执文本一律不发布。
_OPERATIONAL_REPLIES = frozenset(
    {
        "请问要查询什么指标？",
        "当前仅支持查询今天、昨天、前天、近7天、近30天或 YYYY-MM-DD 格式日期。",
        "当前身份无法使用运营指标查询工具。",
        "当前为只读模式，无法修改运营数据。",
        "已达到步数上限，未取得运营指标。",
        "未取得有效的运营指标，无法分析。",
    }
)

NO_EVIDENCE = "当前请求没有有效的运营指标回执，不能把模型直接生成的数值或归因当作结论。"
INSUFFICIENT_CHANNELS = (
    "渠道证据不足，不能计算流量占比效应、渠道转化率效应或交叉项。"
    "无法确定下降的业务原因。待验证假设需要当天和前一天的完整分渠道回执，不能当作事实。"
)


_KNOWLEDGE_HINT = re.compile(
    r"口径|规则|规定|定义|公式|规范|制度|政策|标准|说明|怎么算|如何计算|怎么核算|如何核算|"
    r"是什么意思|是什么|哪些要求|SOP|手册|阈值|复核|审批|人审|扣减|退款怎么",
    re.I,
)
_LIVE_DAY_RE = re.compile(r"今天|今日|昨天|昨日|前天|前日|近\d+天|最近\d+天|\d{4}-\d{2}-\d{2}")


def requires_evidence(text: str) -> bool:
    stripped = text.strip()
    if "转化率" in stripped and _WHY.search(stripped):
        return True
    if _DATE_ONLY.fullmatch(stripped):
        return True
    # 业务口径/规则/定义问答（不含今天/昨天/前天实时查数）不强行覆写为 NO_EVIDENCE
    if _KNOWLEDGE_HINT.search(stripped) and not _LIVE_DAY_RE.search(stripped):
        return False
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


def _format_num(value: int | float) -> str:
    if isinstance(value, int):
        return str(value)
    if value.is_integer():
        return str(int(value))
    return f"{value:g}"


def _source_prefix(data: dict[str, Any]) -> str:
    source = str(data.get("source") or "").strip()
    return f"按{source}，" if source else ""


def _missing_answer(row: dict[str, Any]) -> str:
    prefix = _source_prefix(row)
    message = str(row.get("message") or "").strip()
    if not message:
        day = str(row.get("metric_date") or row.get("day") or "该日期").strip()
        message = f"数据库暂无 {day} 的运营指标记录。"
    return f"{prefix}{message}当前无可用数据，不编造数值。"


def report_metrics(content: str, text: str, history: dict[str, dict[str, Any]]) -> str:
    try:
        data = json.loads(content)
        if not isinstance(data, dict):
            return "未取得有效的运营指标，无法分析。"
        if data.get("found") is False:
            return _missing_answer(data)
        header = _source_prefix(data)
        day = str(data["day"])
        if data.get("days_with_data") is not None:
            conv = data.get("conversion_pct")
            conv_text = f"加权支付转化率为{conv:g}%" if isinstance(conv, (int, float)) else "加权支付转化率暂无"
            net_part = (
                f"，净成交额为{_format_num(data['net_gmv_yuan'])}元"
                if isinstance(data.get("net_gmv_yuan"), (int, float))
                and not isinstance(data.get("net_gmv_yuan"), bool)
                else ""
            )
            chg_part = ""
            if isinstance(data.get("net_gmv_change_pct"), (int, float)):
                chg_part += f"，净成交额较上一等长周期{change_text(float(data['net_gmv_change_pct']), '%')}"
            if isinstance(data.get("conversion_change_pp"), (int, float)):
                chg_part += f"，加权转化率{change_text(float(data['conversion_change_pp']), '个百分点')}"
            return (
                header
                + f"{day}（{data.get('range_start', '')}至{data.get('range_end', '')}，"
                f"共{data['days_with_data']}天有数据）累计访客{data['visitors']}人、"
                f"支付买家{data['paying_buyers']}人，GMV 为{_format_num(data['gmv_yuan'])}元"
                f"{net_part}，{conv_text}{chg_part}。"
            )

        previous = data.get("previous_day")
        gmv_chg_raw = data.get("gmv_change_pct")
        conv_chg_raw = data.get("conversion_change_pp")
        has_prev = isinstance(previous, str) and bool(previous.strip())
        gmv_desc = (
            f"，较{previous}{change_text(float(gmv_chg_raw), '%')}"
            if has_prev and isinstance(gmv_chg_raw, (int, float)) and not isinstance(gmv_chg_raw, bool)
            else ""
        )
        conv_desc = (
            f"，{change_text(float(conv_chg_raw), '个百分点')}"
            if isinstance(conv_chg_raw, (int, float)) and not isinstance(conv_chg_raw, bool)
            else ""
        )
        net_val = data.get("net_gmv_yuan")
        net_desc = (
            f"，净成交额为{_format_num(net_val)}元"
            if isinstance(net_val, (int, float)) and not isinstance(net_val, bool)
            else ""
        )
        if "转化率" in text and _WHY.search(text):
            facts = _conversion_facts(data)
            if not isinstance(conv_chg_raw, (int, float)) or isinstance(conv_chg_raw, bool):
                return header + facts + "缺少前一日对比基线，无法判断转化率是否下降。"
            if conv_chg_raw >= 0:
                return header + facts + "数据未显示下降。"
            baseline = history.get(str(previous)) if has_prev else None
            if baseline and baseline.get("visitors") and baseline.get("paying_buyers"):
                visitor_change = round((data["visitors"] / baseline["visitors"] - 1) * 100, 2)
                buyer_change = round((data["paying_buyers"] / baseline["paying_buyers"] - 1) * 100, 2)
                facts += (
                    f"访客数{change_text(visitor_change, '%')}，"
                    f"支付买家数{change_text(buyer_change, '%')}，"
                    "支付买家在访客中的占比降低。"
                )
            return (
                header
                + facts
                + "现有汇总数据无法确定下降原因。"
                "待验证假设是流量渠道占比发生变化，可对比两天各渠道的访客占比和支付转化率。"
            )
        net_change = data.get("net_gmv_change_pct")
        if net_desc and has_prev and type(net_change) in (int, float):
            net_desc += f"，较{previous}{change_text(net_change, '%')}"
        if "净成交" in text and not re.search(r"GMV|(?<!净)成交额|销售额", text, re.I):
            return header + day + (net_desc.lstrip("，") or "净成交额暂无") + "。"
        if re.search(r"GMV|成交额|净成交|销售额", text, re.I):
            amount = ""
            if has_prev and str(previous) in history:
                delta = data["gmv_yuan"] - history[str(previous)]["gmv_yuan"]
                amount = f"（{change_text(delta, '元')}）"
            return header + f"{day} GMV 为{_format_num(data['gmv_yuan'])}元{gmv_desc}{amount}{net_desc}。"
        return (
            header
            + f"{day}有{data['visitors']}名访客，"
            f"其中{data['paying_buyers']}人支付。成交额为{_format_num(data['gmv_yuan'])}元"
            f"{gmv_desc}{net_desc}，支付转化率为{data['conversion_pct']:g}%{conv_desc}。"
        )
    except (ValueError, KeyError, TypeError):
        return "未取得有效的运营指标，无法分析。"


def is_channel_query(text: str) -> bool:
    return "渠道" in text and not _WHY.search(text) and not re.search(r"(?:近|过去)\s*\d+\s*天", text)


def trusted_answer(messages: list[dict[str, Any]]) -> str | None:
    """证据约束下应对外展示的回答。非指标请求或本轮已由表格工具/发布审批回执收口时返回 None。"""
    text, start = _last_user(messages)
    if not requires_evidence(text):
        return None
    turn = messages[start + 1 :]
    # M4：人工审批恢复后（发布成功/幂等回放/拒绝/失败）保留模型基于真实回执的收口说明，不被 raw report_metrics 覆盖
    if _has_report_publish_receipt(turn):
        return None
    metrics = _last_metrics(turn)
    if is_channel_query(text):
        receipts = _channels(turn)
        if receipts:
            lines = []
            for day, row in receipts.items():
                lines.append(f"{_source_prefix(row)}{day}共{row['visitors']}名访客。")
                for ch in row["channels"]:
                    lines.append(
                        f"{ch['channel']}：访客{ch['visitors']}人，占比{ch['visitor_share_pct']:g}%，"
                        f"支付买家{ch['paying_buyers']}人，转化率{ch['conversion_pct']:g}%，"
                        f"GMV {_format_num(ch['gmv_yuan'])}元，"
                        f"净成交额{_format_num(ch['net_gmv_yuan'])}元。"
                    )
            return "\n".join(lines)
    if metrics is None:
        missing = _last_missing_metrics(turn)
        if missing is not None:
            return _missing_answer(missing)
        # M3b：仅当本轮真实执行了表格工具（query_table / inspect_table）且未声称查询固定日报时放行
        if _has_table_tool_receipt(turn):
            return None
        return NO_EVIDENCE
    history = metrics_history(messages[:start])
    # 同时问净成交口径/规则时保留模型带 [S1] 的回答（只要未编造 JSON 块），交由引用校验收口
    if _KNOWLEDGE_HINT.search(text) and _has_search_kb_hit(turn):
        return None
    if metrics.get("days_with_data") is not None:
        return report_metrics(json.dumps(metrics, ensure_ascii=False), text, history)
    if not ("转化率" in text and _WHY.search(text)):
        return report_metrics(json.dumps(metrics, ensure_ascii=False), text, history)
    header = _source_prefix(metrics)
    conv_chg = metrics.get("conversion_change_pp")
    if not isinstance(conv_chg, (int, float)) or isinstance(conv_chg, bool):
        return header + _conversion_facts(metrics) + "缺少前一日对比基线，无法判断转化率是否下降。"
    if conv_chg >= 0:
        return header + _conversion_facts(metrics) + "数据未显示下降。"
    facts = _movement_facts(metrics, history, _channels(turn).get(str(metrics.get("previous_day"))))
    previous_day = str(metrics.get("previous_day") or "").strip()
    if not previous_day:
        return (
            header + facts + "分渠道数据不能对照这一天的前一天。"
            "无法确定下降原因。待验证假设仍缺少渠道对照。"
        )
    channels = _channels(turn)
    current = channels.get(str(metrics.get("day")))
    baseline = channels.get(previous_day)
    if current is None or baseline is None:
        return header + facts + INSUFFICIENT_CHANNELS
    return header + facts + _channel_math(current, baseline)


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
        if message.get("role") == "user":
            break
        if message.get("role") == "assistant" and not message.get("tool_calls"):
            message["content"] = text
            return
    state.add_assistant_message(content=text)


def controlled_text_event(
    state: AgentState,
    ctx_trace: str,
    ctx_session: str,
    text: str,
    *,
    usage: dict[str, int] | None = None,
    replaced: bool = False,
) -> AgentEvent:
    _ = state
    data: dict[str, Any] = {"content": text}
    if usage is not None:
        data["usage"] = dict(usage)
    if replaced:
        data["replaced"] = True
    return AgentEvent(
        type=EventType.TEXT_DONE,
        data=data,
        trace_id=ctx_trace,
        session_id=ctx_session,
        node="operations_agent",
    )


def _conversion_facts(data: dict[str, Any]) -> str:
    previous = data.get("previous_day")
    conv_chg = data.get("conversion_change_pp")
    tail = (
        f"，较{previous}{change_text(float(conv_chg), '个百分点')}"
        if isinstance(previous, str)
        and previous
        and isinstance(conv_chg, (int, float))
        and not isinstance(conv_chg, bool)
        else ""
    )
    return (
        f"{data['day']}支付转化率为{data['paying_buyers']} ÷ {data['visitors']}"
        f" = {data['conversion_pct']:g}%{tail}。"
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
        visitor_change = round((data["visitors"] / visitors - 1) * 100, 2)
        buyer_change = round((data["paying_buyers"] / buyers - 1) * 100, 2)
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
        "以上只是工具回执支持的计算，不是业务原因。"
        "无法确定下降的业务原因。待验证假设是投放或活动策略改变了渠道结构，"
        "该假设尚未证实，不能当作事实。"
    )


def _last_user(messages: list[dict[str, Any]]) -> tuple[str, int]:
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "user":
            return str(messages[index].get("content", "")).strip(), index
    return "", -1


def _has_report_publish_receipt(turn: list[dict[str, Any]]) -> bool:
    """检查本轮是否包含 publish_operations_report 的审批决议或发布结果回执。"""
    for message in turn:
        if message.get("role") != "tool" or message.get("name") != "publish_operations_report":
            continue
        raw = str(message.get("content") or "")
        if "人工审批已拒绝执行工具" in raw or "审批后已取消" in raw or "执行结果未知" in raw:
            return True
        try:
            row = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if isinstance(row, dict) and (
            row.get("status") in {"published", "publishing", "failed", "rejected"}
            or isinstance(row.get("report_id"), str)
            or row.get("error_code") in {
                "APPROVAL_PERMISSION_DENIED",
                "FOUR_EYES_REQUIRED",
                "IDEMPOTENCY_ARGS_MISMATCH",
                "REPORT_OUTCOME_UNKNOWN",
                "REPORT_PREVIOUS_FAILED",
                "REPORT_ALREADY_REJECTED",
                "REPORT_PUBLISH_FAILED",
                "REPORT_PUBLISH_TIMEOUT",
            }
        ):
            return True
    return False


def _has_table_tool_receipt(turn: list[dict[str, Any]]) -> bool:
    """检查本轮是否真实调用过表格分析或业务库查询工具（避免误杀带真实查库回执的回答，但不放过无证据编造）。"""
    for message in turn:
        if message.get("role") != "tool" or message.get("name") not in {
            "query_table",
            "inspect_table",
            "query_business_db",
        }:
            continue
        try:
            row = json.loads(message.get("content", ""))
        except (ValueError, TypeError):
            continue
        if isinstance(row, dict) and (
            row.get("ok") is True
            or row.get("error_code") in {
                "ATTACHMENT_NOT_FOUND",
                "ATTACHMENT_FORBIDDEN",
                "SHEET_NOT_FOUND",
                "TABLE_QUERY_TIMEOUT",
                "SQL_SECURITY_VIOLATION",
                "BUSINESS_DB_QUERY_ERROR",
            }
        ):
            return True
    return False


def _has_search_kb_hit(turn: list[dict[str, Any]]) -> bool:
    for message in turn:
        if message.get("role") != "tool" or message.get("name") != "search_knowledge_base":
            continue
        try:
            row = json.loads(message.get("content", ""))
        except (ValueError, TypeError):
            continue
        if isinstance(row, dict) and row.get("ok") and isinstance(row.get("results"), list) and row["results"]:
            return True
    return False


def _metrics_row(message: dict[str, Any]) -> dict[str, Any] | None:
    if message.get("role") != "tool" or message.get("name") != "get_metrics":
        return None
    try:
        row = json.loads(message.get("content", ""))
    except (ValueError, TypeError):
        return None
    if not isinstance(row, dict) or row.get("found") is False:
        return None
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
        return row
    return None


def _last_missing_metrics(turn: list[dict[str, Any]]) -> dict[str, Any] | None:
    found: dict[str, Any] | None = None
    for message in turn:
        if message.get("role") != "tool" or message.get("name") != "get_metrics":
            continue
        try:
            row = json.loads(message.get("content", ""))
        except (ValueError, TypeError):
            continue
        if isinstance(row, dict) and row.get("found") is False:
            found = row
    return found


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
        if not isinstance(row, dict) or row.get("found") is False:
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
