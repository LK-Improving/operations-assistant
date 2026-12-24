from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from core.events import AgentEvent, EventType
from domain.knowledge.citations import CitationsView, project_turn_citations
from domain.operations_view import OperationsView, project_turn_operations
from domain.reports.service import (
    APPROVER_ROLES,
    ApprovalExecutionContext,
    bind_approval_execution_context,
)
from domain.tables_view import TablePreviewView, project_turn_tables
from domain.tools.reports import PUBLISH_REPORT_TOOL_NAME
from server.chat import (
    _bind_session_owner,
    _can_access_session,
    _citations_frame,
    _operations_frame,
    _session_cancel_owner_key,
    _session_owner_user_id,
    _table_preview_frame,
)
from server.dependencies import ContainerDep, RuntimeContextDep

router = APIRouter(prefix="/api/v1", tags=["approval"])


class ResumeRequest(BaseModel):
    """人工审批恢复请求体。"""

    session_id: str = Field(..., min_length=1, description="被中断挂起的会话 ID")
    approved: bool = Field(..., description="true=批准执行挂起工具；false=拒绝执行")
    approval_id: str | None = Field(
        default=None,
        description="可选审批单号（传入时需与当前挂起审批单一致，防止并发误批）",
    )
    comment: str | None = Field(default=None, description="审批意见或拒绝原因")
    edited_arguments: dict[str, Any] | None = Field(
        default=None,
        description="批准时可选覆盖工具入参（publish_operations_report 禁用覆盖以保障所批即所发）",
    )
    stream: bool = Field(default=True, description="默认返回 SSE 事件流；false 时返回 JSON")
    max_steps: int | None = Field(default=None, ge=1, le=50)


class ResumeSyncResponse(BaseModel):
    session_id: str
    trace_id: str
    approval_id: str
    decision: str
    status: str
    answer: str
    checkpoint_id: str | None = None
    turn_operations: OperationsView | None = None
    turn_citations: CitationsView | None = None
    turn_tables: TablePreviewView | None = None
    usage: dict[str, int] | None = None


async def _next_event_with_approval_ctx(
    stream: AsyncIterator[AgentEvent],
    exec_ctx: ApprovalExecutionContext,
) -> tuple[bool, AgentEvent | None]:
    """仅在拉取下一步事件期间绑定 ContextVar，避免跨 yield 切换协程上下文报错。"""
    with bind_approval_execution_context(exec_ctx):
        try:
            return True, await anext(stream)
        except StopAsyncIteration:
            return False, None


@router.get("/approvals/{session_id}")
async def get_pending_approval(
    session_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    """查询指定会话当前待人工审批的挂起任务详情（仅限同租户会话归属人或同租户 admin，否则返回 404）。"""
    sid = session_id.strip()
    latest = await container.checkpoint_store.get_latest_checkpoint(sid)
    if latest is None or not _can_access_session(latest, ctx, allow_tenant_admin=True):
        raise HTTPException(
            status_code=404,
            detail={
                "error": "NO_PENDING_APPROVAL",
                "message": f"会话 '{sid}' 当前没有待人工审批的任务。",
            },
        )
    pending = await container.checkpoint_store.get_pending_approval(sid)
    if pending is None:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "NO_PENDING_APPROVAL",
                "message": f"会话 '{sid}' 当前没有待人工审批的任务。",
            },
        )
    return pending.model_dump(mode="json")


@router.get("/approvals/{session_id}/{approval_id}")
async def get_approval_detail(
    session_id: str,
    approval_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    """查询指定审批单终态及关联报告状态（仅限同租户会话归属人或同租户 admin，否则返回 404）。"""
    sid = session_id.strip()
    aid = approval_id.strip()
    latest = await container.checkpoint_store.get_latest_checkpoint(sid)
    if latest is None or not _can_access_session(latest, ctx, allow_tenant_admin=True):
        raise HTTPException(
            status_code=404,
            detail={
                "error": "APPROVAL_NOT_FOUND",
                "message": f"未找到审批单 '{aid}'。",
            },
        )
    record = await container.checkpoint_store.get_approval(aid)
    if record is None or record.session_id != sid:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "APPROVAL_NOT_FOUND",
                "message": f"未找到审批单 '{aid}'。",
            },
        )
    payload = record.model_dump(mode="json")
    report_svc = container.report_service
    if report_svc is not None and record.tool_name == PUBLISH_REPORT_TOOL_NAME:
        report = await report_svc.get_report_by_approval(ctx.tenant_id, sid, aid)
        if report is not None:
            payload["report_id"] = report.id
            payload["report_status"] = report.status
            payload["report_error_code"] = report.error_code
            payload["report_error_message"] = report.error_message
            payload["report_published_at"] = (
                report.published_at.isoformat() if report.published_at else None
            )
    return payload


@router.post("/resume")
async def resume_approval(
    body: ResumeRequest,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> Any:
    """人工审批恢复接口：校验租户与审批人 RBAC -> 禁用覆盖 -> 绑定原始审批单 -> 恢复图并补发单轮帧。"""
    session_id = body.session_id.strip()
    latest = await container.checkpoint_store.get_latest_checkpoint(session_id)
    if (
        latest is None
        or not _can_access_session(latest, ctx, allow_tenant_admin=True)
        or latest.state.pending_approval is None
    ):
        raise HTTPException(
            status_code=404,
            detail={
                "error": "NO_PENDING_APPROVAL",
                "message": f"会话 '{session_id}' 不存在或当前没有待审批中断状态。",
            },
        )

    state = latest.state
    session_owner = _session_owner_user_id(latest)
    _bind_session_owner(state, tenant_id=latest.tenant_id, user_id=session_owner)
    pending = state.pending_approval
    if body.approval_id is not None and body.approval_id != pending.approval_id:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "APPROVAL_ID_MISMATCH",
                "message": (
                    f"approval_id 不匹配：传入 '{body.approval_id}'，"
                    f"当前待审批为 '{pending.approval_id}'。"
                ),
            },
        )

    reviewer_ctx = ctx.model_copy(update={"session_id": session_id})
    # A-13：publish_operations_report 允许 user/admin 发起，但严格限定仅 admin 可批准或拒绝
    if pending.tool_name == PUBLISH_REPORT_TOOL_NAME:
        if not reviewer_ctx.has_any_role(APPROVER_ROLES):
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "APPROVAL_PERMISSION_DENIED",
                    "message": (
                        f"审批人 '{reviewer_ctx.user_id}'（角色 {list(reviewer_ctx.roles)}）"
                        f"无权审批工具 '{pending.tool_name}'（仅限 admin 角色）。"
                    ),
                    "tool_name": pending.tool_name,
                    "required_roles": list(APPROVER_ROLES),
                    "reviewer_roles": list(reviewer_ctx.roles),
                },
            )
        if body.edited_arguments is not None:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "EDITED_ARGUMENTS_FORBIDDEN",
                    "message": (
                        "运营复盘报告发布禁止通过 edited_arguments 覆盖参数，以确保所批即所发。"
                    ),
                },
            )
    else:
        spec = container.engine.registry.get_tool(pending.tool_name)
        if spec is not None and not spec.is_allowed(reviewer_ctx):
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "APPROVAL_PERMISSION_DENIED",
                    "message": (
                        f"审批人 '{reviewer_ctx.user_id}'（角色 {list(reviewer_ctx.roles)}）"
                        f"无权审批工具 '{pending.tool_name}'（需要角色 {list(spec.roles)}）。"
                    ),
                    "tool_name": pending.tool_name,
                    "required_roles": list(spec.roles),
                    "reviewer_roles": list(reviewer_ctx.roles),
                },
            )

    # 在推进 aresume() 前提取并绑定原始 approval_id / requested_by / tool_call_id
    exec_ctx = ApprovalExecutionContext(
        tenant_id=latest.tenant_id,
        session_id=session_id,
        approval_id=pending.approval_id,
        requested_by=pending.requested_by,
        tool_call_id=pending.tool_call_id,
        review_comment=body.comment,
    )
    pending_tool_name = pending.tool_name
    pending_arguments = dict(pending.arguments)

    resume_cancel_owners = {
        _session_cancel_owner_key(latest.tenant_id, session_owner),
        _session_cancel_owner_key(latest.tenant_id, reviewer_ctx.user_id),
    }

    if body.stream:
        cancel_event = container.cancel_manager.register(
            session_id,
            owner_keys=resume_cancel_owners,
        )

        async def sse_resume_stream() -> AsyncGenerator[str, None]:
            turn_run_id = ""
            seen_trace_ids: set[str] = {reviewer_ctx.trace_id}
            closing: AgentEvent | None = None
            rejected_synced = False
            event_stream = container.engine.aresume(
                state,
                reviewer_ctx,
                approved=body.approved,
                approval_id=exec_ctx.approval_id,
                comment=body.comment,
                edited_arguments=body.edited_arguments,
                max_steps=body.max_steps,
                cancel_event=cancel_event,
            )
            try:
                while True:
                    has_item, event = await _next_event_with_approval_ctx(event_stream, exec_ctx)
                    if not has_item or event is None:
                        break
                    if event.trace_id:
                        seen_trace_ids.add(event.trace_id)
                        if event.type == EventType.RUN_START or not turn_run_id:
                            turn_run_id = event.trace_id
                    if (
                        event.type == EventType.APPROVAL_RESOLVED
                        and not body.approved
                        and not rejected_synced
                        and pending_tool_name == PUBLISH_REPORT_TOOL_NAME
                        and container.report_service is not None
                    ):
                        await container.report_service.mark_rejected(
                            tenant_id=latest.tenant_id,
                            session_id=session_id,
                            approval_id=exec_ctx.approval_id,
                            reviewer_id=reviewer_ctx.user_id,
                            comment=body.comment,
                            requested_by=exec_ctx.requested_by,
                            arguments=pending_arguments,
                        )
                        rejected_synced = True
                    if event.type == EventType.RUN_END:
                        closing = event
                        continue
                    yield event.to_sse()
                effective_run_id = turn_run_id or reviewer_ctx.trace_id
                yield _operations_frame(state, run_id=effective_run_id, session_id=session_id)
                yield _citations_frame(state, run_id=effective_run_id, session_id=session_id)
                yield _table_preview_frame(state, run_id=effective_run_id, session_id=session_id)
                if closing is not None:
                    closing_trace_id = closing.trace_id or effective_run_id
                    aggregated_usage = container.usage_tracker.pop(closing_trace_id)
                    if aggregated_usage is not None:
                        closing = closing.model_copy(
                            update={"data": {**closing.data, "usage": aggregated_usage}}
                        )
                    yield closing.to_sse()
            finally:
                for tid in seen_trace_ids:
                    container.usage_tracker.discard(tid)
                container.cancel_manager.unregister(session_id, cancel_event)

        return StreamingResponse(
            sse_resume_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
                "X-Session-Id": session_id,
                "X-Approval-Id": exec_ctx.approval_id,
            },
        )

    last_trace_id = reviewer_ctx.trace_id
    turn_run_id = ""
    seen_trace_ids: set[str] = {reviewer_ctx.trace_id}
    last_status = "completed"
    aggregated_usage: dict[str, int] | None = None
    rejected_synced = False
    cancel_event = container.cancel_manager.register(
        session_id,
        owner_keys=resume_cancel_owners,
    )
    event_stream = container.engine.aresume(
        state,
        reviewer_ctx,
        approved=body.approved,
        approval_id=exec_ctx.approval_id,
        comment=body.comment,
        edited_arguments=body.edited_arguments,
        max_steps=body.max_steps,
        cancel_event=cancel_event,
    )
    try:
        while True:
            has_item, event = await _next_event_with_approval_ctx(event_stream, exec_ctx)
            if not has_item or event is None:
                break
            if event.trace_id:
                seen_trace_ids.add(event.trace_id)
                last_trace_id = event.trace_id
                if event.type == EventType.RUN_START or not turn_run_id:
                    turn_run_id = event.trace_id
            if (
                event.type == EventType.APPROVAL_RESOLVED
                and not body.approved
                and not rejected_synced
                and pending_tool_name == PUBLISH_REPORT_TOOL_NAME
                and container.report_service is not None
            ):
                await container.report_service.mark_rejected(
                    tenant_id=latest.tenant_id,
                    session_id=session_id,
                    approval_id=exec_ctx.approval_id,
                    reviewer_id=reviewer_ctx.user_id,
                    comment=body.comment,
                    requested_by=exec_ctx.requested_by,
                    arguments=pending_arguments,
                )
                rejected_synced = True
            if event.type.value == "run_end":
                last_status = str(event.data.get("status", last_status))
        effective_run_id = turn_run_id or last_trace_id
        aggregated_usage = container.usage_tracker.pop(effective_run_id)
    finally:
        for tid in seen_trace_ids:
            container.usage_tracker.discard(tid)
        container.cancel_manager.unregister(session_id, cancel_event)

    return ResumeSyncResponse(
        session_id=session_id,
        trace_id=effective_run_id,
        approval_id=exec_ctx.approval_id,
        decision="approved" if body.approved else "rejected",
        status=last_status,
        answer=state.final_answer,
        checkpoint_id=state.last_checkpoint_id,
        turn_operations=project_turn_operations(state, run_id=effective_run_id),
        turn_citations=project_turn_citations(state, run_id=effective_run_id),
        turn_tables=project_turn_tables(state, run_id=effective_run_id),
        usage=aggregated_usage,
    )
