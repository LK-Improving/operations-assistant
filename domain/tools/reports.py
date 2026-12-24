from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field

from core.context import RuntimeContext
from core.registry import ToolRegistry
from domain.reports.service import OpsReportService

PUBLISH_REPORT_TOOL_NAME = "publish_operations_report"


def register_report_tools(
    target_registry: ToolRegistry,
    report_service: OpsReportService,
) -> tuple[str]:
    """注册需要人工审批与幂等执行的运营复盘报告发布工具。"""
    target_registry.unregister_tool(PUBLISH_REPORT_TOOL_NAME)

    @target_registry.register_tool(
        name=PUBLISH_REPORT_TOOL_NAME,
        description=(
            "提交一份待人工审批发布的运营复盘报告（写操作，requires_approval=True）。"
            "仅在用户明确要求生成并发布/提交复盘报告时调用；调用前须先通过 get_metrics / "
            "search_knowledge_base / query_table 获取真实依据。"
            "user 与 admin 可发起提交（guest/mock 禁用），仅 admin 可批准或拒绝；"
            "批准后按 approval_id 幂等落库 ops_reports，严禁盲重试。"
        ),
        roles=["user", "admin"],
        tags=["operations", "reports", "write"],
        requires_approval=True,
    )
    async def publish_operations_report(
        ctx: RuntimeContext,
        title: Annotated[str, Field(min_length=1, max_length=255, description="报告标题")],
        period_label: Annotated[
            str,
            Field(min_length=1, max_length=64, description="统计周期标签，例如 昨天 或 2026-12-19"),
        ],
        target_channel: Annotated[
            str,
            Field(
                min_length=1,
                max_length=64,
                description="发布目标渠道/位置，例如 管理层日报 或 ops_daily_digest",
            ),
        ],
        content_markdown: Annotated[
            str,
            Field(
                min_length=1,
                max_length=50000,
                description="Markdown 格式复盘正文（引用规则须带真实 [S1] 角标，严禁编造数值）",
            ),
        ],
        citations: Annotated[
            list[dict[str, Any]],
            Field(description="可选：本次报告引用的真实知识库来源条目列表（不含 Base64）"),
        ] = [],  # noqa: B006
        metrics_snapshot: Annotated[
            dict[str, Any],
            Field(description="可选：关联的关键运营指标精简快照 JSON 对象（不含 Base64）"),
        ] = {},  # noqa: B006
    ) -> dict[str, Any]:
        return await report_service.publish(
            ctx,
            title=title,
            period_label=period_label,
            target_channel=target_channel,
            content_markdown=content_markdown,
            citations=citations,
            metrics_snapshot=metrics_snapshot,
        )

    return (PUBLISH_REPORT_TOOL_NAME,)
