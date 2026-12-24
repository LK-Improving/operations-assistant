from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

from core.context import AgentState
from core.events import AgentEvent, EventType

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "live_conversion_check.py"


def _module():
    spec = importlib.util.spec_from_file_location("live_conversion_check", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_summary_accepts_evidence_backed_conversion_run() -> None:
    module = _module()
    state = AgentState()
    state.final_answer = "按PostgreSQL，流量占比效应负0.5个百分点。"
    state.data["conversion_analysis"] = {
        "status": "ok",
        "source": "PostgreSQL",
        "overall_change": -0.005,
        "mix_effect": -0.005,
        "rate_effect": 0,
        "interaction": 0,
    }
    events = [
        AgentEvent(type=EventType.TOOL_CALL, data={"tool_name": "get_metrics", "arguments": {"day": "今天"}}),
        AgentEvent(type=EventType.TOOL_RESULT, data={"tool_name": "get_metrics", "ok": True}),
        AgentEvent(
            type=EventType.TOOL_CALL,
            data={"tool_name": "get_channel_metrics", "arguments": {"day": "今天"}},
        ),
        AgentEvent(type=EventType.TOOL_RESULT, data={"tool_name": "get_channel_metrics", "ok": True}),
        AgentEvent(
            type=EventType.TOOL_CALL,
            data={"tool_name": "get_channel_metrics", "arguments": {"day": "昨天"}},
        ),
        AgentEvent(type=EventType.TOOL_RESULT, data={"tool_name": "get_channel_metrics", "ok": True}),
        AgentEvent(type=EventType.RUN_END, data={"status": "completed"}),
    ]

    report = module.summarize(state, events)

    assert report["passed"] is True
    assert report["conversion_analysis"]["status"] == "ok"
    assert "sk-" not in json.dumps(report)


def test_summary_rejects_model_text_without_receipts() -> None:
    module = _module()
    state = AgentState()
    state.final_answer = "当前请求没有有效的运营指标回执，不能把模型直接生成的数值或归因当作结论。"
    events = [AgentEvent(type=EventType.RUN_END, data={"status": "completed"})]

    report = module.summarize(state, events)

    assert report["passed"] is False
    assert report["tool_calls"] == []
    assert report["conversion_analysis"] is None


def test_cli_blocks_without_real_key() -> None:
    env = os.environ.copy()
    for name in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "LLM_MOCK_MODE"):
        env.pop(name, None)
    env["LLM_API_KEY"] = "sk-your-api-key-here"
    env["LLM_MOCK_MODE"] = "false"
    env["LLM_BASE_URL"] = "https://api.openai.com/v1"
    env["PYTHONPATH"] = str(ROOT)
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 2
    payload = json.loads(completed.stdout)
    assert payload["readiness"]["ready"] is False
    assert payload["readiness"]["reason"] == "missing_api_key"
    assert "sk-" not in completed.stdout
    assert "sk-" not in completed.stderr
