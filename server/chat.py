from __future__ import annotations

import json
import re
from collections.abc import AsyncGenerator
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from core.context import AgentState, PausedState, RuntimeContext
from core.events import AgentEvent, EventType
from domain.knowledge.citations import CitationsView, project_turn_citations
from domain.operations_view import (
    OperationsView,
    project_session_operations,
    project_turn_operations,
)
from domain.tables_view import TablePreviewView, project_turn_tables
from domain.tools.reports import PUBLISH_REPORT_TOOL_NAME
from server.dependencies import ContainerDep, RuntimeContextDep, ServiceContainer

router = APIRouter(prefix="/api/v1", tags=["chat"])

_DATA_URI_B64_RE = re.compile(r"data:[a-zA-Z0-9/+.-]+;base64,", re.IGNORECASE)
_FORBIDDEN_B64_KEYS = frozenset(
    {"base64", "image_base64", "b64", "b64_json", "data_url", "raw_bytes", "content_base64"}
)


def _contains_inline_base64(value: Any) -> bool:
    if isinstance(value, str):
        return bool(_DATA_URI_B64_RE.search(value))
    if isinstance(value, dict):
        return any(
            str(k).strip().lower() in _FORBIDDEN_B64_KEYS or _contains_inline_base64(v)
            for k, v in value.items()
        )
    if isinstance(value, list):
        return any(_contains_inline_base64(item) for item in value)
    return False


class ChatRequest(BaseModel):
    """SSE / 同步对话请求体（支持普通对话及 paused 态无损续跑）。"""

    message: str | None = Field(
        default=None,
        description="用户输入消息；当 resume_paused=true 直接续跑时可省略或为空字符串",
    )
    session_id: str | None = Field(
        default=None,
        description="会话 ID（同会话自动恢复历史 Checkpoint，并受同会话并发锁保护）",
    )
    resume_paused: bool = Field(
        default=False,
        description="是否从 paused 状态无损续跑（true 时支持不传 message 直接继续，或传入补充要求微调后继续）",
    )
    attachments: list[dict[str, Any]] | None = Field(
        default=None,
        description="可选附件引用列表（仅接受 AttachmentRef，严禁传入 Base64 / data:URI）",
    )
    max_steps: int | None = Field(
        default=None,
        ge=1,
        le=50,
        description="可选覆盖本轮最大执行步数（用于触发或放宽熔断上限）",
    )

    @model_validator(mode="after")
    def _validate_message_or_resume(self) -> ChatRequest:
        cleaned = (self.message or "").strip()
        self.message = cleaned or None
        if not self.resume_paused and not self.message:
            raise ValueError("当 resume_paused=false 时，message 不能为空。")
        return self


class ChatSyncResponse(BaseModel):
    session_id: str
    trace_id: str
    status: str
    answer: str
    total_steps: int
    checkpoint_id: str | None = None
    pending_approval: dict[str, Any] | None = None
    operations: OperationsView
    turn_operations: OperationsView | None = None
    turn_citations: CitationsView | None = None
    turn_tables: TablePreviewView | None = None
    usage: dict[str, int] | None = None


class CancelSessionRequest(BaseModel):
    """显式暂停会话请求体（可选）。"""

    reason: str | None = Field(default=None, description="可选暂停原因说明")


class CancelSessionResponse(BaseModel):
    session_id: str
    cancelled: bool
    status: str
    checkpoint_id: str | None = None
    message: str


def _resolve_optional_file_store(request: Request, container: ServiceContainer) -> Any:
    ext_mgr = container.extension_manager
    if ext_mgr is not None:
        store = ext_mgr.context.metadata.get("files_store")
        if store is not None:
            return store
    return getattr(request.app.state, "files_store", None)


_SESSION_OWNER_USER_KEY = "session_owner_user_id"
_SESSION_OWNER_TENANT_KEY = "session_owner_tenant_id"


def _session_cancel_owner_key(tenant_id: str, user_id: str) -> str:
    return f"{tenant_id}:{user_id}"


def _session_owner_user_id(latest: Any) -> str:
    """返回会话不可变归属人 user_id（跨 admin 审批恢复后仍保持原始发起人，兼容历史快照回退 latest.user_id）。"""
    raw = latest.state.data.get(_SESSION_OWNER_USER_KEY)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return str(latest.user_id)


def _can_access_session(
    latest: Any,
    ctx: RuntimeContext,
    *,
    allow_tenant_admin: bool = False,
) -> bool:
    """同时强制租户隔离与会话归属人隔离；审批等管理场景可显式放行同租户 admin。"""
    if latest.tenant_id != ctx.tenant_id:
        return False
    if _session_owner_user_id(latest) == ctx.user_id:
        return True
    return allow_tenant_admin and ctx.has_role("admin")


def _bind_session_owner(state: AgentState, *, tenant_id: str, user_id: str) -> None:
    if not str(state.data.get(_SESSION_OWNER_USER_KEY) or "").strip():
        state.data[_SESSION_OWNER_USER_KEY] = user_id
    if not str(state.data.get(_SESSION_OWNER_TENANT_KEY) or "").strip():
        state.data[_SESSION_OWNER_TENANT_KEY] = tenant_id


async def _prepare_chat_state(
    request: Request,
    container: ServiceContainer,
    ctx: RuntimeContext,
    session_id: str,
    body: ChatRequest,
) -> tuple[AgentState, bool]:
    """加载会话最新 Checkpoint 并完成租户+归属人隔离、审批拦截、暂停态校验与附件引用归属核验。"""
    file_store = _resolve_optional_file_store(request, container)
    latest = await container.checkpoint_store.get_latest_checkpoint(session_id)
    # A-11：防跨租户或同租户跨用户（如 guest/其他 user）撞 session_id 串读或劫持他人对话
    if latest is not None and not _can_access_session(latest, ctx, allow_tenant_admin=False):
        raise HTTPException(
            status_code=404,
            detail={
                "error": "SESSION_NOT_FOUND",
                "message": f"未找到会话 '{session_id}'。",
            },
        )

    if body.resume_paused:
        if latest is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "SESSION_NOT_FOUND",
                    "message": f"未找到会话 '{session_id}' 的 Checkpoint，无法续跑。",
                },
            )
        state = latest.state
        _bind_session_owner(state, tenant_id=latest.tenant_id, user_id=_session_owner_user_id(latest))
        _guard_no_pending_approval(state, session_id)
        if latest.status != "paused" and state.paused_state is None:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "SESSION_NOT_PAUSED",
                    "message": (
                        f"会话 '{session_id}' 当前状态为 '{latest.status}'，"
                        "仅处于 paused 状态的会话支持 resume_paused=true 无损续跑。"
                    ),
                    "session_id": session_id,
                    "current_status": latest.status,
                },
            )
        if state.paused_state is None:
            state.paused_state = PausedState(
                node=state.current_node or container.engine.graph.entry_point,
                partial_text=state.final_answer,
                step_count=state.step_count,
            )
        _attach_refs_to_state(state, body.attachments, ctx=ctx, file_store=file_store)
        return state, True

    state = latest.state if latest is not None else AgentState()
    if latest is not None:
        _bind_session_owner(state, tenant_id=latest.tenant_id, user_id=_session_owner_user_id(latest))
    else:
        _bind_session_owner(state, tenant_id=ctx.tenant_id, user_id=ctx.user_id)
    _guard_no_pending_approval(state, session_id)
    _attach_refs_to_state(state, body.attachments, ctx=ctx, file_store=file_store)
    return state, False


def _guard_no_pending_approval(state: AgentState, session_id: str) -> None:
    if state.pending_approval is not None:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "PENDING_APPROVAL_EXISTS",
                "message": (
                    f"会话 '{session_id}' 存在挂起的人工审批任务 "
                    f"'{state.pending_approval.approval_id}'，请先调用 POST /api/v1/resume 处理审批。"
                ),
                "session_id": session_id,
                "approval_id": state.pending_approval.approval_id,
                "tool_name": state.pending_approval.tool_name,
            },
        )


_MAX_ATTACHMENTS_PER_TURN = 10


def _attach_refs_to_state(
    state: AgentState,
    attachments: list[dict[str, Any]] | None,
    *,
    ctx: RuntimeContext | None = None,
    file_store: Any = None,
) -> None:
    """仅允许经核验归属的轻量 AttachmentRef 进入 state.data['attachments']，严禁 Base64 与越权引用。"""
    if not attachments:
        return
    if len(attachments) > _MAX_ATTACHMENTS_PER_TURN:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "TOO_MANY_ATTACHMENTS",
                "message": f"单次请求最多挂载 {_MAX_ATTACHMENTS_PER_TURN} 个附件。",
            },
        )

    existing: list[dict[str, Any]] = list(state.data.get("attachments", []))
    seen_ids = {
        str(item.get("attachment_id"))
        for item in existing
        if isinstance(item, dict) and item.get("attachment_id")
    }

    for raw in attachments:
        if _contains_inline_base64(raw):
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "INLINE_BASE64_FORBIDDEN",
                    "message": (
                        "严禁在对话请求或 State 中内联图片/文件 Base64，"
                        "请先调用 POST /api/v1/files/upload 上传后仅传递 AttachmentRef 引用。"
                    ),
                },
            )
        att_id = str(raw.get("attachment_id") or "").strip()
        storage_uri = str(raw.get("storage_uri") or "").strip()
        if not att_id or not storage_uri.startswith("attachment://"):
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "INVALID_ATTACHMENT_REF",
                    "message": "attachments 元素必须包含合法的 attachment_id 与 attachment:// 逻辑引用 URI。",
                },
            )
        # A-09：向 FileStore 强制核验附件存在性、租户隔离与访问权限（并使用服务端元数据，防伪造）
        verified_entry: dict[str, Any] | None = None
        if file_store is not None and ctx is not None:
            ref = file_store.get_ref(att_id)
            if ref is None or ref.owner_tenant_id != ctx.tenant_id:
                raise HTTPException(
                    status_code=404,
                    detail={
                        "error": "ATTACHMENT_NOT_FOUND",
                        "message": f"未找到附件 '{att_id}'（可能已删除或无权访问）。",
                    },
                )
            if not file_store.check_access(ref, ctx):
                raise HTTPException(
                    status_code=403,
                    detail={
                        "error": "ATTACHMENT_FORBIDDEN",
                        "message": f"权限不足：无权挂载附件 '{att_id}'。",
                    },
                )
            verified_entry = ref.to_state_dict()
        if att_id not in seen_ids:
            if verified_entry is not None:
                existing.append(verified_entry)
            else:
                existing.append(
                    {
                        "attachment_id": att_id,
                        "filename": raw.get("filename", ""),
                        "content_type": raw.get("content_type", ""),
                        "kind": raw.get("kind", "binary"),
                        "size_bytes": raw.get("size_bytes", 0),
                        "storage_uri": storage_uri,
                        "metadata": raw.get("metadata", {}),
                    }
                )
            seen_ids.add(att_id)

    state.data["attachments"] = existing


async def _maybe_prewrite_pending_report(
    container: ServiceContainer,
    state: AgentState,
    ctx: RuntimeContext,
    session_id: str,
) -> None:
    pending = state.pending_approval
    report_svc = container.report_service
    if pending is None or report_svc is None or pending.tool_name != PUBLISH_REPORT_TOOL_NAME:
        return
    await report_svc.record_pending(
        tenant_id=ctx.tenant_id,
        session_id=session_id,
        approval_id=pending.approval_id,
        requested_by=pending.requested_by,
        arguments=dict(pending.arguments),
    )


async def _require_owned_session(
    container: ServiceContainer,
    session_id: str,
    ctx: RuntimeContext,
) -> Any:
    latest = await container.checkpoint_store.get_latest_checkpoint(session_id)
    if latest is None or not _can_access_session(latest, ctx, allow_tenant_admin=False):
        raise HTTPException(
            status_code=404,
            detail={"error": "SESSION_NOT_FOUND", "message": f"未找到会话 '{session_id}' 的 Checkpoint。"},
        )
    return latest


@router.post("/chat")
async def chat_sse(
    request: Request,
    body: ChatRequest,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> StreamingResponse:
    """FastAPI SSE 流式对话接口，直接复用 core.events.AgentEvent 契约，支持主动暂停与无缝续跑。"""
    session_id = (body.session_id or "").strip() or ctx.session_id
    run_ctx = ctx.model_copy(update={"session_id": session_id})

    state, is_paused_resume = await _prepare_chat_state(request, container, run_ctx, session_id, body)
    cancel_event = container.cancel_manager.register(
        session_id,
        owner_keys={_session_cancel_owner_key(run_ctx.tenant_id, run_ctx.user_id)},
    )

    async def sse_event_stream() -> AsyncGenerator[str, None]:
        turn_run_id = ""
        seen_trace_ids: set[str] = {run_ctx.trace_id}
        try:
            event_stream = (
                container.engine.aresume_paused(
                    state,
                    run_ctx,
                    user_input=body.message,
                    max_steps=body.max_steps,
                    cancel_event=cancel_event,
                )
                if is_paused_resume
                else container.engine.astream(
                    state,
                    run_ctx,
                    user_input=body.message,
                    max_steps=body.max_steps,
                    cancel_event=cancel_event,
                )
            )
            closing: AgentEvent | None = None
            async for event in event_stream:
                if event.trace_id:
                    seen_trace_ids.add(event.trace_id)
                    if event.type == EventType.RUN_START or not turn_run_id:
                        turn_run_id = event.trace_id
                if event.type == EventType.RUN_END:
                    closing = event
                    continue
                yield event.to_sse()
            await _maybe_prewrite_pending_report(container, state, run_ctx, session_id)
            effective_run_id = turn_run_id or run_ctx.trace_id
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
        sse_event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Session-Id": run_ctx.session_id,
            "X-Trace-Id": run_ctx.trace_id,
        },
    )


@router.post("/chat/sync", response_model=ChatSyncResponse)
async def chat_sync(
    request: Request,
    body: ChatRequest,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> ChatSyncResponse:
    """非流式 JSON 对话便捷接口（内部消费同一引擎事件流，支持暂停态续跑）。"""
    session_id = (body.session_id or "").strip() or ctx.session_id
    run_ctx = ctx.model_copy(update={"session_id": session_id})

    state, is_paused_resume = await _prepare_chat_state(request, container, run_ctx, session_id, body)
    cancel_event = container.cancel_manager.register(
        session_id,
        owner_keys={_session_cancel_owner_key(run_ctx.tenant_id, run_ctx.user_id)},
    )

    last_trace_id = run_ctx.trace_id
    turn_run_id = ""
    seen_trace_ids: set[str] = {run_ctx.trace_id}
    last_status = "completed"
    aggregated_usage: dict[str, int] | None = None
    try:
        event_stream = (
            container.engine.aresume_paused(
                state,
                run_ctx,
                user_input=body.message,
                max_steps=body.max_steps,
                cancel_event=cancel_event,
            )
            if is_paused_resume
            else container.engine.astream(
                state,
                run_ctx,
                user_input=body.message,
                max_steps=body.max_steps,
                cancel_event=cancel_event,
            )
        )
        async for event in event_stream:
            if event.trace_id:
                seen_trace_ids.add(event.trace_id)
                last_trace_id = event.trace_id
                if event.type == EventType.RUN_START or not turn_run_id:
                    turn_run_id = event.trace_id
            if event.type.value == "run_end":
                last_status = str(event.data.get("status", last_status))
        await _maybe_prewrite_pending_report(container, state, run_ctx, session_id)
        aggregated_usage = container.usage_tracker.pop(turn_run_id or last_trace_id)
    finally:
        for tid in seen_trace_ids:
            container.usage_tracker.discard(tid)
        container.cancel_manager.unregister(session_id, cancel_event)

    effective_run_id = turn_run_id or last_trace_id
    return ChatSyncResponse(
        session_id=session_id,
        trace_id=effective_run_id,
        status=last_status,
        answer=state.final_answer,
        total_steps=state.step_count,
        checkpoint_id=state.last_checkpoint_id,
        pending_approval=(
            state.pending_approval.model_dump() if state.pending_approval else None
        ),
        operations=project_session_operations(state),
        turn_operations=project_turn_operations(state, run_id=effective_run_id),
        turn_citations=project_turn_citations(state, run_id=effective_run_id),
        turn_tables=project_turn_tables(state, run_id=effective_run_id),
        usage=aggregated_usage,
    )


@router.post("/sessions/{session_id}/cancel", response_model=CancelSessionResponse)
async def cancel_session_run(
    session_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
    body: CancelSessionRequest | None = None,
) -> CancelSessionResponse:
    """显式暂停指定会话的在途执行任务（强制租户+归属人隔离，客户端点击暂停时立即触发中断并释放锁）。"""
    _ = body
    sid = session_id.strip()
    owner_key = _session_cancel_owner_key(ctx.tenant_id, ctx.user_id)
    if container.cancel_manager.cancel(sid, owner_key=owner_key):
        return CancelSessionResponse(
            session_id=sid,
            cancelled=True,
            status="cancelling",
            message=f"已向会话 '{sid}' 发送暂停信号，引擎将在安全断点落盘并释放会话锁。",
        )

    latest = await container.checkpoint_store.get_latest_checkpoint(sid)
    if latest is None or not _can_access_session(latest, ctx, allow_tenant_admin=False):
        raise HTTPException(
            status_code=404,
            detail={
                "error": "SESSION_NOT_FOUND",
                "message": f"未找到会话 '{sid}' 的在途任务或 Checkpoint。",
            },
        )

    return CancelSessionResponse(
        session_id=sid,
        cancelled=False,
        status=latest.status,
        checkpoint_id=latest.checkpoint_id,
        message=f"会话 '{sid}' 当前无运行中任务（最新状态：{latest.status}）。",
    )


@router.get("/sessions/{session_id}/operations", response_model=OperationsView)
async def get_operations_view(
    session_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> OperationsView:
    """返回会话级聚合业务投影。不包含 Checkpoint、消息历史或 trace。"""
    latest = await _require_owned_session(container, session_id.strip(), ctx)
    return project_session_operations(latest.state)


def _operations_frame(state: AgentState, *, run_id: str, session_id: str) -> str:
    payload = {
        "type": "operations",
        "scope": "turn",
        "run_id": run_id,
        "trace_id": run_id,
        "session_id": session_id,
        "data": project_turn_operations(state, run_id=run_id).model_dump(),
    }
    return f"event: operations\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _citations_frame(state: AgentState, *, run_id: str, session_id: str) -> str:
    payload = {
        "type": "citations",
        "scope": "turn",
        "run_id": run_id,
        "trace_id": run_id,
        "session_id": session_id,
        "data": project_turn_citations(state, run_id=run_id).model_dump(),
    }
    return f"event: citations\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _table_preview_frame(state: AgentState, *, run_id: str, session_id: str) -> str:
    payload = {
        "type": "table_preview",
        "scope": "turn",
        "run_id": run_id,
        "trace_id": run_id,
        "session_id": session_id,
        "data": project_turn_tables(state, run_id=run_id).model_dump(),
    }
    return f"event: table_preview\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.get("/sessions/{session_id}")
async def get_session_state(
    session_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    """查询指定会话的最新 Checkpoint 快照与挂起审批状态（跨租户或非会话归属人返回 404）。"""
    sid = session_id.strip()
    latest = await _require_owned_session(container, sid, ctx)
    pending = await container.checkpoint_store.get_pending_approval(sid)
    return {
        "session_id": sid,
        "checkpoint_id": latest.checkpoint_id,
        "parent_checkpoint_id": latest.parent_checkpoint_id,
        "graph_name": latest.graph_name,
        "user_id": _session_owner_user_id(latest),
        "status": latest.status,
        "created_at": latest.created_at.isoformat(),
        "state_summary": latest.state.summary(),
        "pending_approval": pending.model_dump(mode="json") if pending else None,
    }


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    """清理指定会话的全部 Checkpoint 与审批记录（跨租户或非会话归属人返回 404）。"""
    sid = session_id.strip()
    latest = await container.checkpoint_store.get_latest_checkpoint(sid)
    if latest is not None and not _can_access_session(latest, ctx, allow_tenant_admin=False):
        raise HTTPException(
            status_code=404,
            detail={"error": "SESSION_NOT_FOUND", "message": f"未找到会话 '{sid}'。"},
        )
    deleted = await container.checkpoint_store.delete_session(sid)
    return {"session_id": sid, "deleted_checkpoints": deleted}
