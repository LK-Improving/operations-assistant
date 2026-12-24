from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field

from core.context import RuntimeContext
from core.registry import ToolRegistry
from domain.metrics.service import MetricsError, MetricsService


def register_metrics_tools(
    target_registry: ToolRegistry,
    metrics_service: MetricsService,
) -> tuple[str, str]:
    """将运营指标只读工具绑定到真实 MetricsService（无硬编码或 Mock 回退）。"""
    for existing in ("get_metrics", "get_channel_metrics"):
        target_registry.unregister_tool(existing)

    @target_registry.register_tool(
        name="get_metrics",
        roles=["guest", "user", "admin"],
        tags=["operations", "read"],
    )
    async def get_metrics(
        ctx: RuntimeContext,
        day: Annotated[
            str,
            Field(
                description=(
                    "统计日或相对区间，支持：今天、昨天、前天、近7天、近30天 或 YYYY-MM-DD（默认昨天）。"
                )
            ),
        ] = "昨天",
        start_date: Annotated[
            str | None,
            Field(description="可选区间开始日期（YYYY-MM-DD，需与 end_date 同时提供）。"),
        ] = None,
        end_date: Annotated[
            str | None,
            Field(description="可选区间结束日期（YYYY-MM-DD，需与 start_date 同时提供）。"),
        ] = None,
    ) -> dict[str, Any]:
        """只读查询真实数据库中的运营日报或区间汇总指标，未录入日期如实返回 found=false。"""
        try:
            return await metrics_service.query_metrics_for_tool(
                ctx,
                day=day,
                start_date=start_date,
                end_date=end_date,
            )
        except MetricsError as exc:
            raise ValueError(exc.message) from exc

    @target_registry.register_tool(
        name="get_channel_metrics",
        roles=["guest", "user", "admin"],
        tags=["operations", "read"],
    )
    async def get_channel_metrics(
        ctx: RuntimeContext,
        day: Annotated[
            str,
            Field(description="统计日，支持：今天、昨天、前天 或 YYYY-MM-DD（默认昨天）。"),
        ] = "昨天",
    ) -> dict[str, Any]:
        """只读查询真实数据库中的分渠道运营指标明细（按互斥归因，未跨渠道去重）。"""
        try:
            return await metrics_service.query_channels_for_tool(ctx, day=day)
        except MetricsError as exc:
            raise ValueError(exc.message) from exc

    return ("get_metrics", "get_channel_metrics")
