from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from core.checkpoint import SQLAlchemyCheckpointStore
from core.context import AgentState, RuntimeContext
from core.engine import GraphEngine
from core.events import EventType
from core.llm import LLMClient, LLMResponse, LLMStreamChunk, ToolCallRequest
from core.prompts import PromptManager
from core.registry import ToolRegistry
from domain.analysis.evidence import trusted_answer
from domain.db import DomainDBResources, build_domain_engine
from domain.graphs.operations import build_operations_graph
from domain.reports.models import OpsReportORM, OpsReportStatus
from domain.reports.service import (
    ApprovalExecutionContext,
    OpsReportService,
    bind_approval_execution_context,
)
from domain.tools.metrics import register_metrics_tools
from domain.tools.reports import PUBLISH_REPORT_TOOL_NAME, register_report_tools
from tests.metrics_helpers import create_seeded_metrics_service

_PROMPTS = Path(__file__).resolve().parents[1] / "domain" / "prompts"


async def _make_db(tmp_path: Path, name: str = "reports.db") -> DomainDBResources:
    url = f"sqlite+aiosqlite:///{(tmp_path / name).as_posix()}"
    engine = build_domain_engine(url)
    db = DomainDBResources(
        database_url=url,
        engine=engine,
        session_factory=async_sessionmaker(engine, expire_on_commit=False),
    )
    await db.create_tables_for_tests()
    return db


async def _count_reports(db: DomainDBResources, *, status: str | None = None) -> int:
    async with db.session_factory() as session:
        stmt = select(func.count()).select_from(OpsReportORM)
        if status is not None:
            stmt = stmt.where(OpsReportORM.status == status)
        return int((await session.execute(stmt)).scalar_one())


def _report_kwargs(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "昨日运营复盘报告",
        "period_label": "昨天",
        "target_channel": "管理层日报",
        "content_markdown": "### 摘要\n净成交额口径已核对 [S1]。",
        "citations": [{"id": "S1", "citation_id": "S0123456789", "title": "净成交口径"}],
        "metrics_snapshot": {"gmv_yuan": 118500, "visitors": 12400},
    }
    base.update(overrides)
    return base


@pytest.mark.asyncio
async def test_publish_idempotency_args_mismatch_and_four_eyes(tmp_path: Path) -> None:
    db = await _make_db(tmp_path)
    try:
        svc = OpsReportService(db)
        admin_ctx = RuntimeContext(
            user_id="admin_1", tenant_id="tenant-a", roles=("admin",), session_id="sess_1"
        )
        user_ctx = RuntimeContext(
            user_id="analyst_1", tenant_id="tenant-a", roles=("user",), session_id="sess_1"
        )
        exec_ctx = ApprovalExecutionContext(
            tenant_id="tenant-a",
            session_id="sess_1",
            approval_id="appr_1",
            requested_by="analyst_1",
            tool_call_id="tc_1",
            review_comment="确认发布",
        )

        # 普通 user 不能执行发布
        with bind_approval_execution_context(exec_ctx):
            denied = await svc.publish(user_ctx, **_report_kwargs())
        assert denied["ok"] is False
        assert denied["error_code"] == "APPROVAL_PERMISSION_DENIED"
        assert await _count_reports(db) == 0

        # 预写 pending_approval -> 挂起期 published 严格为 0
        pending = await svc.record_pending(
            tenant_id="tenant-a",
            session_id="sess_1",
            approval_id="appr_1",
            requested_by="analyst_1",
            arguments=_report_kwargs(),
        )
        assert pending is not None and pending.status == OpsReportStatus.PENDING_APPROVAL.value
        assert await _count_reports(db, status="published") == 0

        # 并发两次 publish 严格仅 1 条 published 记录（一次新建 + 一次幂等回放或冲突拦截）
        async def _call() -> dict[str, Any]:
            with bind_approval_execution_context(exec_ctx):
                return await svc.publish(admin_ctx, **_report_kwargs())

        first, second = await asyncio.gather(_call(), _call())
        assert await _count_reports(db) == 1
        assert await _count_reports(db, status="published") == 1
        outcomes = [first, second]
        assert any(r["ok"] is True and r.get("replayed") is False for r in outcomes)

        # 重放返回 replayed=True 且 report_id 一致
        with bind_approval_execution_context(exec_ctx):
            replayed = await svc.publish(admin_ctx, **_report_kwargs())
        assert replayed["ok"] is True and replayed["replayed"] is True
        winner = first if first["ok"] and not first.get("replayed") else second
        assert replayed["report_id"] == winner["report_id"]

        # 同一 approval_id 篡改参数必须 fail-closed 拦截
        with bind_approval_execution_context(exec_ctx):
            mismatch = await svc.publish(admin_ctx, **_report_kwargs(title="被篡改标题"))
        assert mismatch["ok"] is False
        assert mismatch["error_code"] == "IDEMPOTENCY_ARGS_MISMATCH"

        # 四眼原则默认关闭（单 admin 可自审）；开启后拦截同人发起与审批
        four_eyes_svc = OpsReportService(db, require_four_eyes=True)
        self_admin_ctx = RuntimeContext(
            user_id="admin_1", tenant_id="tenant-a", roles=("admin",), session_id="sess_2"
        )
        self_exec = ApprovalExecutionContext(
            tenant_id="tenant-a",
            session_id="sess_2",
            approval_id="appr_2",
            requested_by="admin_1",
            tool_call_id="tc_2",
        )
        with bind_approval_execution_context(self_exec):
            blocked = await four_eyes_svc.publish(self_admin_ctx, **_report_kwargs())
        assert blocked["ok"] is False
        assert blocked["error_code"] == "FOUR_EYES_REQUIRED"
        assert await _count_reports(db, status="published") == 1
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_publish_failure_and_cancellation_never_blind_retry(tmp_path: Path) -> None:
    db = await _make_db(tmp_path, name="faults.db")
    try:
        # 场景 1：认领 publishing 后抛异常 -> 落 failed，后续重试拒绝盲重试
        admin_fail_ctx = RuntimeContext(
            user_id="admin_1", tenant_id="tenant-a", roles=("admin",), session_id="sess_fail"
        )

        async def _boom(_report_id: str, _ctx: RuntimeContext) -> None:
            raise TimeoutError("downstream write timed out")

        fail_svc = OpsReportService(db, before_finalize_hook=_boom)
        exec_fail = ApprovalExecutionContext(
            tenant_id="tenant-a",
            session_id="sess_fail",
            approval_id="appr_fail",
            requested_by="analyst_1",
            tool_call_id="tc_f1",
        )
        await fail_svc.record_pending(
            tenant_id="tenant-a",
            session_id="sess_fail",
            approval_id="appr_fail",
            requested_by="analyst_1",
            arguments=_report_kwargs(),
        )
        with bind_approval_execution_context(exec_fail):
            res_fail = await fail_svc.publish(admin_fail_ctx, **_report_kwargs())
        assert res_fail["ok"] is False
        assert res_fail["error_code"] == "REPORT_PUBLISH_TIMEOUT"
        assert res_fail["status"] == "failed"

        # 即使恢复正常 hook，同一 approval_id 仍严禁盲重试
        healthy_svc = OpsReportService(db)
        with bind_approval_execution_context(exec_fail):
            retry_fail = await healthy_svc.publish(admin_fail_ctx, **_report_kwargs())
        assert retry_fail["ok"] is False
        assert retry_fail["error_code"] == "REPORT_PREVIOUS_FAILED"
        assert await _count_reports(db, status="published") == 0

        # 场景 2：认领 publishing 后 CancelledError / 硬中断 -> 停留在 publishing，严禁回退或盲重试
        admin_cancel_ctx = RuntimeContext(
            user_id="admin_1", tenant_id="tenant-a", roles=("admin",), session_id="sess_cancel"
        )

        async def _cancel(_report_id: str, _ctx: RuntimeContext) -> None:
            raise asyncio.CancelledError()

        cancel_svc = OpsReportService(db, before_finalize_hook=_cancel)
        exec_cancel = ApprovalExecutionContext(
            tenant_id="tenant-a",
            session_id="sess_cancel",
            approval_id="appr_cancel",
            requested_by="analyst_1",
            tool_call_id="tc_c1",
        )
        await cancel_svc.record_pending(
            tenant_id="tenant-a",
            session_id="sess_cancel",
            approval_id="appr_cancel",
            requested_by="analyst_1",
            arguments=_report_kwargs(),
        )
        with pytest.raises(asyncio.CancelledError), bind_approval_execution_context(exec_cancel):
            await cancel_svc.publish(admin_cancel_ctx, **_report_kwargs())

        with bind_approval_execution_context(exec_cancel):
            retry_unknown = await healthy_svc.publish(admin_cancel_ctx, **_report_kwargs())
        assert retry_unknown["ok"] is False
        assert retry_unknown["error_code"] == "REPORT_OUTCOME_UNKNOWN"
        assert retry_unknown["status"] == "publishing"
        assert await _count_reports(db, status="published") == 0
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_reject_and_resubmit_in_same_session(tmp_path: Path) -> None:
    db = await _make_db(tmp_path, name="reject.db")
    try:
        svc = OpsReportService(db)
        admin_ctx = RuntimeContext(
            user_id="admin_1", tenant_id="tenant-a", roles=("admin",), session_id="sess_same"
        )
        await svc.record_pending(
            tenant_id="tenant-a",
            session_id="sess_same",
            approval_id="appr_old",
            requested_by="analyst_1",
            arguments=_report_kwargs(),
        )
        rejected = await svc.mark_rejected(
            tenant_id="tenant-a",
            session_id="sess_same",
            approval_id="appr_old",
            reviewer_id="admin_1",
            comment="口径待补充",
        )
        assert rejected is not None and rejected.status == "rejected"

        # 同会话重新提交新审批单（新 approval_id），不得与旧 rejected 记录冲突
        exec_new = ApprovalExecutionContext(
            tenant_id="tenant-a",
            session_id="sess_same",
            approval_id="appr_new",
            requested_by="analyst_1",
            tool_call_id="tc_new",
        )
        await svc.record_pending(
            tenant_id="tenant-a",
            session_id="sess_same",
            approval_id="appr_new",
            requested_by="analyst_1",
            arguments=_report_kwargs(title="昨日运营复盘报告 v2"),
        )
        with bind_approval_execution_context(exec_new):
            pub = await svc.publish(admin_ctx, **_report_kwargs(title="昨日运营复盘报告 v2"))
        assert pub["ok"] is True and pub["status"] == "published"
        assert await _count_reports(db, status="rejected") == 1
        assert await _count_reports(db, status="published") == 1
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_operations_agent_preserves_message_pairing_on_pending_approval_and_evidence(
    tmp_path: Path,
) -> None:
    """回归：挂起时不追加伪 assistant 消息破坏 tool_calls 配对；恢复后 evidence 不覆写发布回执。"""
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'graph_hitl.db').as_posix()}"
    db, metrics_svc = await create_seeded_metrics_service(db_url)
    ckpt_store = SQLAlchemyCheckpointStore(db_url)
    await ckpt_store.initialize(auto_create_tables=True)
    report_svc = OpsReportService(db, checkpoint_store=ckpt_store)
    reg = ToolRegistry()
    register_metrics_tools(reg, metrics_svc)
    register_report_tools(reg, report_svc)

    async def mock_llm(messages: list[dict[str, Any]], _tools: Any):
        names = [m.get("name") for m in messages if m.get("role") == "tool"]
        if "get_metrics" not in names:
            call = ToolCallRequest(
                id="tc_m1",
                name="get_metrics",
                arguments_raw='{"day":"昨天"}',
                arguments={"day": "昨天"},
            )
            yield LLMStreamChunk(
                type="done",
                response=LLMResponse(content="", tool_calls=[call], finish_reason="tool_calls"),
            )
            return
        if PUBLISH_REPORT_TOOL_NAME not in names:
            args = _report_kwargs()
            call = ToolCallRequest(
                id="tc_r1",
                name=PUBLISH_REPORT_TOOL_NAME,
                arguments_raw=json.dumps(args, ensure_ascii=False),
                arguments=args,
            )
            yield LLMStreamChunk(
                type="done",
                response=LLMResponse(content="", tool_calls=[call], finish_reason="tool_calls"),
            )
            return
        reply = "报告《昨日运营复盘报告》已完成发布处理。"
        yield LLMStreamChunk(type="text_delta", delta=reply)
        yield LLMStreamChunk(
            type="done",
            response=LLMResponse(content=reply, tool_calls=[], finish_reason="stop"),
        )

    try:
        engine = GraphEngine(
            build_operations_graph(),
            llm=LLMClient(mock_mode=True, mock_handler=mock_llm),
            registry=reg,
            prompts=PromptManager(_PROMPTS),
            checkpoint_store=ckpt_store,
        )
        ctx = RuntimeContext(user_id="analyst_1", tenant_id="tenant-a", roles=("user",), session_id="s_pair")
        state = AgentState()
        events = [ev async for ev in engine.astream(state, ctx, "结合昨日 GMV 生成并发布复盘报告")]
        assert any(ev.type == EventType.APPROVAL_REQUIRED for ev in events)
        assert state.pending_approval is not None
        # 关键断言：最后一条消息必须是 assistant(tool_calls=[publish_operations_report])，不得被伪 assistant 破坏
        assert state.messages[-1]["role"] == "assistant"
        assert state.messages[-1]["tool_calls"][0]["function"]["name"] == PUBLISH_REPORT_TOOL_NAME
        assert not any(ev.type == EventType.TEXT_DONE for ev in events)

        # 恢复时 evidence.py 不得用 raw report_metrics 覆写发布/拒绝说明
        admin_ctx = RuntimeContext(user_id="admin_1", tenant_id="tenant-a", roles=("admin",), session_id="s_pair")
        resumed = [ev async for ev in engine.aresume(state, admin_ctx, approved=True)]
        assert resumed[-1].data["status"] == "completed"
        assert "已完成发布处理" in state.final_answer
        assert trusted_answer(state.messages) is None
        assert await _count_reports(db, status="published") == 1

        # 模拟拒绝回执同样不被 evidence.py 覆写
        rejected_msgs = [
            {"role": "user", "content": "结合昨日 GMV 发布复盘报告"},
            {"role": "tool", "name": "get_metrics", "content": '{"day":"昨天","gmv_yuan":118500,"conversion_pct":5.0}'},
            {"role": "tool", "name": PUBLISH_REPORT_TOOL_NAME, "content": "人工审批已拒绝执行工具 'publish_operations_report'（审批人：admin_1）。"},
        ]
        assert trusted_answer(rejected_msgs) is None
    finally:
        await ckpt_store.close()
        await db.dispose()
