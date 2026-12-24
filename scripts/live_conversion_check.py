"""一次性真实模型联调：为什么今天转化率下降。

复用现有 LLMClient 与运营图，查询真实数据库指标，使用内存 Checkpoint。
输出不含 API Key、请求头或完整 Base URL。
"""

# 直接运行 scripts/ 下的文件时，解释器只把 scripts 放进 sys.path。
# ruff: noqa: E402

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.settings import Settings, get_settings
from core.checkpoint import MemoryCheckpointStore
from core.context import AgentState, RuntimeContext
from core.engine import GraphEngine
from core.events import EventType
from core.llm import LLMClient
from core.observability import Tracer
from core.prompts import PromptManager
from core.registry import registry
from domain.bootstrap import build_business_assembly

QUESTION = "为什么今天转化率下降？"
PLACEHOLDER_KEYS = {"", "sk-your-api-key-here"}


def readiness(settings: Settings) -> dict[str, Any]:
    """判断能否发起真实请求。不返回密钥本身。"""
    key = settings.llm_api_key.strip()
    host = ""
    if settings.llm_base_url.strip():
        host = urlsplit(settings.llm_base_url.strip()).netloc
    if settings.llm_mock_mode:
        reason: str | None = "mock_mode"
    elif key in PLACEHOLDER_KEYS:
        reason = "missing_api_key"
    else:
        reason = None
    return {
        "ready": reason is None,
        "reason": reason,
        "model": settings.llm_model,
        "base_url_host": host,
        "mock_mode": bool(settings.llm_mock_mode),
    }


def _safe_text(value: object, limit: int = 240) -> str:
    text = str(value or "")
    lowered = text.lower()
    if "sk-" in lowered or "api_key" in lowered or "authorization" in lowered or "bearer " in lowered:
        return "redacted"
    return text if len(text) <= limit else text[:limit]


def _day(arguments: object) -> str | None:
    if not isinstance(arguments, dict):
        return None
    day = arguments.get("day")
    return day if isinstance(day, str) else None


def summarize(state: AgentState, events: list[Any]) -> dict[str, Any]:
    calls: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    run_status = None
    for event in events:
        data = event.data
        if event.type == EventType.TOOL_CALL:
            calls.append({"tool_name": data.get("tool_name"), "day": _day(data.get("arguments"))})
        elif event.type == EventType.TOOL_RESULT:
            results.append(
                {
                    "tool_name": data.get("tool_name"),
                    "ok": bool(data.get("ok")),
                    "error_code": data.get("error_code"),
                }
            )
        elif event.type == EventType.ERROR:
            errors.append(
                {
                    "code": str(data.get("code") or ""),
                    "message": _safe_text(data.get("message")),
                }
            )
        elif event.type == EventType.RUN_END:
            run_status = data.get("status")
    analysis = state.data.get("conversion_analysis")
    public_analysis = None
    if isinstance(analysis, dict):
        public_analysis = {
            "status": analysis.get("status"),
            "source": analysis.get("source"),
            "reason": _safe_text(analysis.get("reason"), 120),
            "overall_change": analysis.get("overall_change"),
            "mix_effect": analysis.get("mix_effect"),
            "rate_effect": analysis.get("rate_effect"),
            "interaction": analysis.get("interaction"),
        }
    answer = state.final_answer or ""
    return {
        "run_status": run_status,
        "tool_calls": calls,
        "tool_results": results,
        "conversion_analysis": public_analysis,
        "final_answer": answer,
        "errors": errors,
        "passed": _passed(calls, results, public_analysis, answer, run_status, errors),
    }


def _passed(
    calls: list[dict[str, Any]],
    results: list[dict[str, Any]],
    analysis: dict[str, Any] | None,
    answer: str,
    run_status: object,
    errors: list[dict[str, str]],
) -> bool:
    seen = {(item.get("tool_name"), item.get("day")) for item in calls}
    required = {
        ("get_metrics", "今天"),
        ("get_channel_metrics", "今天"),
        ("get_channel_metrics", "昨天"),
    }
    return (
        run_status == "completed"
        and not errors
        and required <= seen
        and bool(results)
        and all(item["ok"] for item in results)
        and analysis is not None
        and analysis.get("status") == "ok"
        and bool(analysis.get("source"))
        and "流量占比效应" in answer
        and "```json" not in answer
    )


async def run_question(settings: Settings) -> dict[str, Any]:
    from domain.db import create_domain_db_resources
    from domain.metrics.service import MetricsService
    from domain.tools.metrics import register_metrics_tools

    assembly = build_business_assembly(mock_mode=False)
    domain_db = create_domain_db_resources(settings)
    metrics_service = MetricsService(
        domain_db,
        app_env=settings.app_env,
        llm_mock_mode=False,
        rag_enabled="rag" in settings.enabled_extensions_list,
    )
    registered = register_metrics_tools(registry, metrics_service)
    llm = LLMClient.from_settings(settings, mock_mode=False, mock_handler=None)
    prompts = PromptManager(settings.prompts_path)
    prompts.reload()
    engine = GraphEngine(
        assembly.graph,
        llm=llm,
        registry=registry,
        prompts=prompts,
        max_steps=settings.engine_max_steps,
        fallback_prompt_name=assembly.fallback_prompt_name,
        checkpoint_store=MemoryCheckpointStore(),
        tracer=Tracer(enabled=False),
    )
    state = AgentState()
    ctx = RuntimeContext(
        user_id=settings.engine_default_user_id,
        roles=tuple(settings.default_roles_list),
    )
    try:
        events = [event async for event in engine.astream(state, ctx, QUESTION)]
        return summarize(state, events)
    finally:
        for name in registered:
            registry.unregister_tool(name)
        await domain_db.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检查真实模型能否完成今天转化率下降联调")
    parser.add_argument("--check", action="store_true", help="只检查配置，不发起请求")
    args = parser.parse_args(argv)
    settings = get_settings()
    status = readiness(settings)
    if args.check or not status["ready"]:
        print(json.dumps({"readiness": status}, ensure_ascii=False))
        return 0 if status["ready"] and args.check else 2
    report = asyncio.run(run_question(settings))
    print(json.dumps({"readiness": status, "result": report}, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
