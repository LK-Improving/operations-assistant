from __future__ import annotations

import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from core.events import AgentEvent
from core.observability import BaseSpanExporter, Tracer, TraceSpan, create_tracer

if TYPE_CHECKING:
    from config.settings import Settings


def _non_negative_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def normalize_usage(raw: Any) -> dict[str, int] | None:
    """规范化单次 LLM 调用返回的 Token usage；缺失或全为 0 时返回 None。"""
    if not isinstance(raw, Mapping):
        return None
    prompt_tokens = _non_negative_int(raw.get("prompt_tokens"))
    completion_tokens = _non_negative_int(raw.get("completion_tokens"))
    total_tokens = _non_negative_int(raw.get("total_tokens"))
    if total_tokens == 0:
        total_tokens = prompt_tokens + completion_tokens
    if total_tokens == 0 and prompt_tokens == 0 and completion_tokens == 0:
        return None
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


class RunUsageTracker:
    """按单轮 trace_id 线程安全累加 LLM Token 消耗（仅保存真实上报值，不造假）。"""

    def __init__(self, *, max_entries: int = 1024) -> None:
        self._lock = threading.Lock()
        self._totals: dict[str, dict[str, int]] = {}
        self._max_entries = max(1, max_entries)

    def record(self, trace_id: str, raw_usage: Any) -> None:
        if not trace_id:
            return
        usage = normalize_usage(raw_usage)
        if usage is None:
            return
        with self._lock:
            entry = self._totals.get(trace_id)
            if entry is None:
                # 防御性淘汰最老条目，避免直接调用 engine 绕过 HTTP finally 时无限增长
                while len(self._totals) >= self._max_entries:
                    oldest_key = next(iter(self._totals))
                    self._totals.pop(oldest_key, None)
                entry = {
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "llm_calls": 0,
                }
                self._totals[trace_id] = entry
            entry["prompt_tokens"] += usage["prompt_tokens"]
            entry["completion_tokens"] += usage["completion_tokens"]
            entry["total_tokens"] += usage["total_tokens"]
            entry["llm_calls"] += 1

    def pop(self, trace_id: str) -> dict[str, int] | None:
        if not trace_id:
            return None
        with self._lock:
            entry = self._totals.pop(trace_id, None)
        if entry is None or entry["total_tokens"] <= 0:
            return None
        return dict(entry)

    def discard(self, trace_id: str) -> None:
        if not trace_id:
            return
        with self._lock:
            self._totals.pop(trace_id, None)

    def clear(self) -> None:
        with self._lock:
            self._totals.clear()

    def tracked_count(self) -> int:
        with self._lock:
            return len(self._totals)


class UsageTrackingSpanExporter(BaseSpanExporter):
    """包装既有导出器：同步拦截 kind='llm' Span 的 usage，原样委托所有导出行为。

    依赖前提：`core.observability.Tracer.span()` 在退出 `async with` 时同步调用
    `export_span()`；`core.engine.EngineRuntime.run_llm_step()` 的 LLM Span 在
    产出 `TEXT_DONE` 与 `RUN_END` 前已退出，因此无竞态漏算。
    """

    def __init__(self, inner: BaseSpanExporter, tracker: RunUsageTracker) -> None:
        self._inner = inner
        self._tracker = tracker

    @property
    def backend_name(self) -> str:  # type: ignore[override]
        return self._inner.backend_name

    def export_span(self, span: TraceSpan) -> None:
        if span.kind == "llm" and span.trace_id:
            self._tracker.record(span.trace_id, span.attributes.get("usage"))
        self._inner.export_span(span)

    def export_event(self, event: AgentEvent) -> None:
        self._inner.export_event(event)

    def close(self) -> None:
        self._tracker.clear()
        self._inner.close()


def build_tracked_tracer(settings: Settings, tracker: RunUsageTracker) -> Tracer:
    """复用核心 create_tracer 的后端选择逻辑，并为其挂载 UsageTrackingSpanExporter。"""
    base = create_tracer(settings)
    wrapped_exporter = UsageTrackingSpanExporter(base._exporter, tracker)
    tracked = Tracer(
        enabled=base.enabled,
        exporter=wrapped_exporter,
        log_level=settings.log_level,
    )
    tracked.degraded = base.degraded
    return tracked
