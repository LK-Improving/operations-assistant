from __future__ import annotations

import json

import pytest

from core.context import AgentState
from domain.analysis.conversion import (
    analyze_channel_conversion,
    clear_conversion_analysis_for_new_turn,
    format_effect_pp,
    record_conversion_analysis,
)


def _day(*rows: tuple[str, int, int]) -> dict[str, list[dict[str, int | str]]]:
    return {
        "channels": [
            {"channel": name, "visitors": visitors, "paying_buyers": buyers}
            for name, visitors, buyers in rows
        ]
    }


SNAPSHOT_YESTERDAY = _day(("自然流量", 8000, 480), ("广告流量", 3000, 90), ("活动流量", 1000, 30))
SNAPSHOT_TODAY = _day(("自然流量", 7500, 375), ("广告流量", 6000, 240), ("活动流量", 1500, 60))


def test_channel_totals_and_effects_match_overall_change() -> None:
    result = analyze_channel_conversion(SNAPSHOT_TODAY, SNAPSHOT_YESTERDAY)

    assert result.status == "ok"
    assert (result.visitors_before, result.buyers_before) == (12000, 600)
    assert (result.visitors_after, result.buyers_after) == (15000, 675)
    assert result.overall_change == pytest.approx(675 / 15000 - 600 / 12000)
    assert result.mix_effect is not None
    assert result.rate_effect is not None
    assert result.interaction is not None
    assert result.mix_effect + result.rate_effect + result.interaction == pytest.approx(
        result.overall_change
    )


def test_exact_binary_effects_sum_without_rounding() -> None:
    yesterday = _day(("自然流量", 4, 2), ("广告流量", 4, 0))
    today = _day(("自然流量", 2, 1), ("广告流量", 6, 3))

    result = analyze_channel_conversion(today, yesterday)

    assert result.status == "ok"
    assert result.overall_change == 0.25
    assert result.mix_effect == -0.125
    assert result.rate_effect == 0.25
    assert result.interaction == 0.125
    assert result.mix_effect + result.rate_effect + result.interaction == result.overall_change


def test_zero_visitors_and_missing_channels_do_not_invent_effects() -> None:
    empty = analyze_channel_conversion(_day(("自然流量", 0, 0)), _day(("自然流量", 4, 1)))
    assert empty.status == "undefined"
    assert empty.overall_change is None
    assert empty.mix_effect is None

    zero_channel = analyze_channel_conversion(
        _day(("自然流量", 0, 0), ("广告流量", 4, 1)),
        _day(("自然流量", 4, 1), ("广告流量", 4, 1)),
    )
    assert zero_channel.status == "undefined"
    assert zero_channel.mix_effect is None

    missing = analyze_channel_conversion(
        _day(("自然流量", 4, 1)),
        _day(("自然流量", 4, 1), ("广告流量", 4, 1)),
    )
    assert missing.status == "incomplete"
    assert missing.missing_channels == ("广告流量",)
    assert missing.overall_change is None


def test_display_rounding_does_not_change_calculated_effects() -> None:
    result = analyze_channel_conversion(SNAPSHOT_TODAY, SNAPSHOT_YESTERDAY)
    assert result.rate_effect is not None
    assert result.interaction is not None

    assert result.rate_effect != round(result.rate_effect, 2)
    assert result.rate_effect * 100 != round(result.rate_effect * 100, 2)
    assert format_effect_pp(result.rate_effect) == "负0.33个百分点"
    assert format_effect_pp(result.interaction) == "正0.33个百分点"
    displayed = round(result.rate_effect * 100, 2) + round(result.interaction * 100, 2)
    assert result.rate_effect * 100 + result.interaction * 100 != displayed


def test_pre_rounded_share_fields_are_ignored() -> None:
    today = {
        "channels": [
            {
                "channel": "自然流量",
                "visitors": 2,
                "paying_buyers": 1,
                "visitor_share_pct": 99,
                "conversion_pct": 1,
            }
        ]
    }
    yesterday = {
        "channels": [
            {
                "channel": "自然流量",
                "visitors": 4,
                "paying_buyers": 1,
                "visitor_share_pct": 1,
                "conversion_pct": 99,
            }
        ]
    }

    result = analyze_channel_conversion(today, yesterday)

    assert result.status == "ok"
    assert result.channels[0].share_after == 1
    assert result.channels[0].rate_after == 0.5
    assert result.overall_change == pytest.approx(0.5 - 0.25)


def _tool(name: str, payload: dict | str) -> dict[str, str]:
    content = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return {"role": "tool", "name": name, "content": content}


def _metrics(day: str, *, change: float) -> dict:
    visitors, buyers, gmv = (15000, 675, 121500) if day == "今天" else (12000, 600, 108000)
    return {
        "source": "PostgreSQL",
        "day": day,
        "visitors": visitors,
        "paying_buyers": buyers,
        "gmv_yuan": gmv,
        "conversion_pct": 4.5 if day == "今天" else 5,
        "previous_day": "昨天" if day == "今天" else "前天",
        "conversion_change_pp": change,
    }


def _channel(day: str) -> dict:
    rows = SNAPSHOT_TODAY if day == "今天" else SNAPSHOT_YESTERDAY
    return {"source": "PostgreSQL", "day": day, **rows, "visitors": 1, "paying_buyers": 1}


def test_incomplete_or_failed_turn_does_not_keep_success() -> None:
    state = AgentState()
    state.step_count = 1
    state.data["conversion_analysis"] = {"status": "ok", "mix_effect": 1}
    state.data["needs_continue"] = False
    state.messages = [
        {"role": "user", "content": "为什么今天转化率下降？"},
        _tool("get_metrics", _metrics("今天", change=-0.5)),
        _tool("get_channel_metrics", "工具执行失败"),
        _tool("get_channel_metrics", _channel("昨天")),
    ]
    clear_conversion_analysis_for_new_turn(state)
    record_conversion_analysis(state)
    assert "conversion_analysis" not in state.data

    state.step_count = 3
    state.data["needs_continue"] = True
    state.data["conversion_analysis"] = {"status": "ok", "marker": "current-turn"}
    record_conversion_analysis(state)
    assert state.data["conversion_analysis"]["marker"] == "current-turn"


def test_history_channels_do_not_satisfy_the_current_request() -> None:
    state = AgentState()
    state.step_count = 1
    state.data["needs_continue"] = False
    state.data["conversion_analysis"] = {"status": "ok"}
    state.messages = [
        {"role": "user", "content": "为什么今天转化率下降？"},
        _tool("get_metrics", _metrics("今天", change=-0.5)),
        _tool("get_channel_metrics", _channel("今天")),
        _tool("get_channel_metrics", _channel("昨天")),
        {"role": "user", "content": "GMV 增长了多少？"},
        _tool("get_metrics", _metrics("今天", change=-0.5)),
    ]
    clear_conversion_analysis_for_new_turn(state)
    record_conversion_analysis(state)
    assert "conversion_analysis" not in state.data
