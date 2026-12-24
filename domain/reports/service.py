from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import desc, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from core.context import RuntimeContext
from domain.db import DomainDBResources
from domain.reports.models import (
    OpsReportDTO,
    OpsReportListDTO,
    OpsReportORM,
    OpsReportStatus,
    new_report_id,
    orm_to_dto,
    utc_now,
)

if TYPE_CHECKING:
    from core.checkpoint import BaseCheckpointStore

logger = logging.getLogger(__name__)

APPROVER_ROLES: tuple[str, ...] = ("admin",)
MAX_REPORT_MARKDOWN_CHARS = 50_000
MAX_REPORT_ERROR_CHARS = 300
_DATA_URI_B64_RE = re.compile(r"data:[a-zA-Z0-9/+.-]+;base64,", re.IGNORECASE)
_FORBIDDEN_B64_KEYS = frozenset(
    {"base64", "image_base64", "b64", "b64_json", "data_url", "raw_bytes", "content_base64"}
)


class OpsReportError(Exception):
    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class ApprovalExecutionContext:
    """在 POST /api/v1/resume 推进 aresume() 之前绑定的原始审批元数据。"""

    tenant_id: str
    session_id: str
    approval_id: str
    requested_by: str
    tool_call_id: str
    review_comment: str | None = None


_APPROVAL_EXEC_CTX: ContextVar[ApprovalExecutionContext | None] = ContextVar(
    "ops_report_approval_exec_ctx",
    default=None,
)


@contextmanager
def bind_approval_execution_context(
    exec_ctx: ApprovalExecutionContext,
) -> Iterator[None]:
    """绑定当前恢复执行的原始 approval_id 与 requested_by（兼容 asyncio task 继承）。"""
    token = _APPROVAL_EXEC_CTX.set(exec_ctx)
    try:
        yield
    finally:
        _APPROVAL_EXEC_CTX.reset(token)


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


def _sanitize_error_message(exc: Exception) -> str:
    text = f"{type(exc).__name__}: {exc}".strip()
    text = re.sub(r"[\r\n\t]+", " ", text)
    if len(text) > MAX_REPORT_ERROR_CHARS:
        return text[:MAX_REPORT_ERROR_CHARS] + "..."
    return text or "报告发布过程出现未知异常"


def _normalize_payload(
    *,
    title: str,
    period_label: str,
    target_channel: str,
    content_markdown: str,
    citations: list[dict[str, Any]] | None,
    metrics_snapshot: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "title": title.strip(),
        "period_label": period_label.strip(),
        "target_channel": target_channel.strip(),
        "content_markdown": content_markdown.strip(),
        "citations": [item for item in (citations or []) if isinstance(item, dict)],
        "metrics_snapshot": dict(metrics_snapshot or {}),
    }


def compute_args_hash(
    *,
    title: str,
    period_label: str,
    target_channel: str,
    content_markdown: str,
    citations: list[dict[str, Any]] | None = None,
    metrics_snapshot: dict[str, Any] | None = None,
) -> str:
    payload = _normalize_payload(
        title=title,
        period_label=period_label,
        target_channel=target_channel,
        content_markdown=content_markdown,
        citations=citations,
        metrics_snapshot=metrics_snapshot,
    )
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_idempotency_key(
    *,
    tenant_id: str,
    session_id: str,
    approval_id: str | None,
    args_hash: str,
) -> str:
    raw = f"{tenant_id}:{session_id}:{approval_id or 'direct'}:{args_hash}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    return f"rpt_{digest}"


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _is_valid_status(status: str | None) -> bool:
    if not status:
        return False
    return status in {s.value for s in OpsReportStatus}


BeforeFinalizeHook = Callable[[str, RuntimeContext], Any]


class OpsReportService:
    """运营复盘报告存储、权限兜底与严格一次（once）发布幂等服务。"""

    def __init__(
        self,
        db: DomainDBResources,
        *,
        checkpoint_store: BaseCheckpointStore | None = None,
        require_four_eyes: bool | None = None,
        before_finalize_hook: BeforeFinalizeHook | None = None,
    ) -> None:
        self._db = db
        self._checkpoint_store = checkpoint_store
        self.require_four_eyes = (
            _env_flag("REPORTS_REQUIRE_FOUR_EYES", False)
            if require_four_eyes is None
            else bool(require_four_eyes)
        )
        # 仅限单测注入，用于模拟「认领 publishing 之后、提交 published 之前」故障/超时
        self._before_finalize_hook = before_finalize_hook
        # 内存 SQLite 使用单连接 StaticPool，仅在该模式下串行化短事务防共享连接回滚冲突
        self._sqlite_memory_lock = (
            asyncio.Lock() if isinstance(self._db.engine.pool, StaticPool) else None
        )

    def _validate_report_inputs(
        self,
        *,
        title: str,
        period_label: str,
        target_channel: str,
        content_markdown: str,
        citations: list[dict[str, Any]] | None,
        metrics_snapshot: dict[str, Any] | None,
    ) -> dict[str, Any]:
        normalized = _normalize_payload(
            title=title,
            period_label=period_label,
            target_channel=target_channel,
            content_markdown=content_markdown,
            citations=citations,
            metrics_snapshot=metrics_snapshot,
        )
        if not normalized["title"] or len(normalized["title"]) > 255:
            raise OpsReportError("INVALID_REPORT_TITLE", "报告标题长度必须在 1..255 字符之间。")
        if not normalized["period_label"] or len(normalized["period_label"]) > 64:
            raise OpsReportError("INVALID_PERIOD_LABEL", "统计周期长度必须在 1..64 字符之间。")
        if not normalized["target_channel"] or len(normalized["target_channel"]) > 64:
            raise OpsReportError("INVALID_TARGET_CHANNEL", "写入目标长度必须在 1..64 字符之间。")
        if (
            not normalized["content_markdown"]
            or len(normalized["content_markdown"]) > MAX_REPORT_MARKDOWN_CHARS
        ):
            raise OpsReportError(
                "INVALID_REPORT_CONTENT",
                f"报告正文长度必须在 1..{MAX_REPORT_MARKDOWN_CHARS} 字符之间。",
            )
        if _contains_inline_base64(normalized["citations"]) or _contains_inline_base64(
            normalized["metrics_snapshot"]
        ):
            raise OpsReportError(
                "INLINE_BASE64_FORBIDDEN",
                "报告引用或指标快照中严禁内联 Base64 数据。",
            )
        return normalized

    async def _resolve_approval_metadata(
        self,
        ctx: RuntimeContext,
    ) -> tuple[str | None, str | None, str | None]:
        """优先读取 resume 前经 contextvars 绑定的原始审批信息，否则回退 list_checkpoints。"""
        bound = _APPROVAL_EXEC_CTX.get()
        if (
            bound is not None
            and bound.tenant_id == ctx.tenant_id
            and bound.session_id == ctx.session_id
        ):
            return bound.approval_id, bound.requested_by, bound.review_comment

        if self._checkpoint_store is not None:
            records = await self._checkpoint_store.list_checkpoints(ctx.session_id, limit=1)
            if records:
                latest = records[0]
                pending = latest.state.pending_approval
                if (
                    latest.tenant_id == ctx.tenant_id
                    and pending is not None
                    and pending.tool_name == "publish_operations_report"
                ):
                    return pending.approval_id, pending.requested_by, None
        return None, None, None

    async def _find_existing_row(
        self,
        session: Any,
        *,
        tenant_id: str,
        idempotency_key: str,
        approval_id: str | None,
    ) -> OpsReportORM | None:
        row = (
            await session.execute(
                select(OpsReportORM).where(
                    OpsReportORM.tenant_id == tenant_id,
                    OpsReportORM.idempotency_key == idempotency_key,
                )
            )
        ).scalar_one_or_none()
        if row is not None:
            return row
        if approval_id:
            return (
                await session.execute(
                    select(OpsReportORM).where(
                        OpsReportORM.tenant_id == tenant_id,
                        OpsReportORM.approval_id == approval_id,
                    )
                )
            ).scalar_one_or_none()
        return None

    async def record_pending(
        self,
        *,
        tenant_id: str,
        session_id: str,
        approval_id: str,
        requested_by: str,
        arguments: dict[str, Any],
    ) -> OpsReportDTO | None:
        """在 awaiting_approval 挂起收尾时幂等预写 pending_approval 记录（零 published 写入）。"""
        raw_title = str(arguments.get("title") or "").strip()
        raw_period = str(arguments.get("period_label") or "").strip()
        raw_channel = str(arguments.get("target_channel") or "").strip()
        raw_markdown = str(arguments.get("content_markdown") or "").strip()
        raw_citations = arguments.get("citations") if isinstance(arguments.get("citations"), list) else []
        raw_snapshot = (
            arguments.get("metrics_snapshot")
            if isinstance(arguments.get("metrics_snapshot"), dict)
            else {}
        )
        try:
            normalized = self._validate_report_inputs(
                title=raw_title,
                period_label=raw_period,
                target_channel=raw_channel,
                content_markdown=raw_markdown,
                citations=raw_citations,
                metrics_snapshot=raw_snapshot,
            )
        except OpsReportError as exc:
            logger.warning("Skipping pending ops_reports prewrite due to invalid args: %s", exc.code)
            return None

        args_hash = compute_args_hash(**normalized)
        idem_key = compute_idempotency_key(
            tenant_id=tenant_id,
            session_id=session_id,
            approval_id=approval_id,
            args_hash=args_hash,
        )
        now = utc_now()

        async def _op() -> OpsReportDTO:
            async with self._db.session_factory() as db:
                existing = await self._find_existing_row(
                    db,
                    tenant_id=tenant_id,
                    idempotency_key=idem_key,
                    approval_id=approval_id,
                )
                if existing is not None:
                    return orm_to_dto(existing)

                orm = OpsReportORM(
                    id=new_report_id(),
                    tenant_id=tenant_id,
                    session_id=session_id,
                    approval_id=approval_id,
                    idempotency_key=idem_key,
                    args_hash=args_hash,
                    title=normalized["title"],
                    period_label=normalized["period_label"],
                    target_channel=normalized["target_channel"],
                    content_markdown=normalized["content_markdown"],
                    citations_json=json.dumps(normalized["citations"], ensure_ascii=False),
                    metrics_snapshot_json=json.dumps(
                        normalized["metrics_snapshot"], ensure_ascii=False
                    ),
                    status=OpsReportStatus.PENDING_APPROVAL.value,
                    created_by=requested_by,
                    approved_by=None,
                    review_comment=None,
                    created_at=now,
                    updated_at=now,
                    published_at=None,
                )
                db.add(orm)
                try:
                    await db.commit()
                    return orm_to_dto(orm)
                except IntegrityError:
                    await db.rollback()
                    raced = await self._find_existing_row(
                        db,
                        tenant_id=tenant_id,
                        idempotency_key=idem_key,
                        approval_id=approval_id,
                    )
                    if raced is not None:
                        return orm_to_dto(raced)
                    raise

        if self._sqlite_memory_lock is not None:
            async with self._sqlite_memory_lock:
                return await _op()
        return await _op()

    async def mark_rejected(
        self,
        *,
        tenant_id: str,
        session_id: str,
        approval_id: str,
        reviewer_id: str,
        comment: str | None = None,
        requested_by: str | None = None,
        arguments: dict[str, Any] | None = None,
    ) -> OpsReportDTO | None:
        """在拒绝分支幂等落库 rejected 终态（仅转换 pending_approval 或补记缺失记录）。"""
        now = utc_now()
        clean_comment = comment.strip() if isinstance(comment, str) and comment.strip() else None

        async def _op() -> OpsReportDTO | None:
            async with self._db.session_factory() as db:
                res = await db.execute(
                    update(OpsReportORM)
                    .where(
                        OpsReportORM.tenant_id == tenant_id,
                        OpsReportORM.approval_id == approval_id,
                        OpsReportORM.status == OpsReportStatus.PENDING_APPROVAL.value,
                    )
                    .values(
                        status=OpsReportStatus.REJECTED.value,
                        approved_by=reviewer_id,
                        review_comment=clean_comment,
                        updated_at=now,
                    )
                )
                if res.rowcount == 1:
                    await db.commit()
                    updated = (
                        await db.execute(
                            select(OpsReportORM).where(
                                OpsReportORM.tenant_id == tenant_id,
                                OpsReportORM.approval_id == approval_id,
                            )
                        )
                    ).scalar_one_or_none()
                    return orm_to_dto(updated) if updated is not None else None

                existing = (
                    await db.execute(
                        select(OpsReportORM).where(
                            OpsReportORM.tenant_id == tenant_id,
                            OpsReportORM.approval_id == approval_id,
                        )
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    return orm_to_dto(existing)

                if not arguments:
                    return None

                raw_citations = (
                    arguments.get("citations") if isinstance(arguments.get("citations"), list) else []
                )
                raw_snapshot = (
                    arguments.get("metrics_snapshot")
                    if isinstance(arguments.get("metrics_snapshot"), dict)
                    else {}
                )
                normalized = _normalize_payload(
                    title=str(arguments.get("title") or "未命名复盘报告"),
                    period_label=str(arguments.get("period_label") or "未指定"),
                    target_channel=str(arguments.get("target_channel") or "ops_digest"),
                    content_markdown=str(arguments.get("content_markdown") or ""),
                    citations=raw_citations,
                    metrics_snapshot=raw_snapshot,
                )
                args_hash = compute_args_hash(**normalized)
                idem_key = compute_idempotency_key(
                    tenant_id=tenant_id,
                    session_id=session_id,
                    approval_id=approval_id,
                    args_hash=args_hash,
                )
                orm = OpsReportORM(
                    id=new_report_id(),
                    tenant_id=tenant_id,
                    session_id=session_id,
                    approval_id=approval_id,
                    idempotency_key=idem_key,
                    args_hash=args_hash,
                    title=normalized["title"][:255],
                    period_label=normalized["period_label"][:64],
                    target_channel=normalized["target_channel"][:64],
                    content_markdown=normalized["content_markdown"][:MAX_REPORT_MARKDOWN_CHARS],
                    citations_json=json.dumps(normalized["citations"], ensure_ascii=False),
                    metrics_snapshot_json=json.dumps(
                        normalized["metrics_snapshot"], ensure_ascii=False
                    ),
                    status=OpsReportStatus.REJECTED.value,
                    created_by=requested_by or reviewer_id,
                    approved_by=reviewer_id,
                    review_comment=clean_comment,
                    created_at=now,
                    updated_at=now,
                    published_at=None,
                )
                db.add(orm)
                try:
                    await db.commit()
                    return orm_to_dto(orm)
                except IntegrityError:
                    await db.rollback()
                    raced = await self._find_existing_row(
                        db,
                        tenant_id=tenant_id,
                        idempotency_key=idem_key,
                        approval_id=approval_id,
                    )
                    return orm_to_dto(raced) if raced is not None else None

        if self._sqlite_memory_lock is not None:
            async with self._sqlite_memory_lock:
                return await _op()
        return await _op()

    @staticmethod
    def _existing_outcome(row: OpsReportORM, *, args_hash: str) -> dict[str, Any]:
        if row.status == OpsReportStatus.PUBLISHED.value:
            if row.args_hash != args_hash:
                return {
                    "ok": False,
                    "error_code": "IDEMPOTENCY_ARGS_MISMATCH",
                    "report_id": row.id,
                    "status": row.status,
                    "message": "相同审批/幂等键已发布过其他内容的报告，拒绝覆盖写入。",
                }
            return {
                "ok": True,
                "replayed": True,
                "status": OpsReportStatus.PUBLISHED.value,
                "report_id": row.id,
                "approval_id": row.approval_id,
                "title": row.title,
                "period_label": row.period_label,
                "target_channel": row.target_channel,
                "approved_by": row.approved_by,
                "published_at": row.published_at.isoformat() if row.published_at else None,
                "message": "该审批报告已发布，已幂等回放原发布回执（未重复写入）。",
            }
        if row.status == OpsReportStatus.PUBLISHING.value:
            return {
                "ok": False,
                "error_code": "REPORT_OUTCOME_UNKNOWN",
                "report_id": row.id,
                "approval_id": row.approval_id,
                "status": OpsReportStatus.PUBLISHING.value,
                "message": "报告发布正在执行中或上次执行中断结果不明，严禁盲重试，请人工核实。",
            }
        if row.status == OpsReportStatus.FAILED.value:
            return {
                "ok": False,
                "error_code": "REPORT_PREVIOUS_FAILED",
                "report_id": row.id,
                "approval_id": row.approval_id,
                "status": OpsReportStatus.FAILED.value,
                "message": (
                    f"上次报告发布失败（{row.error_code or 'FAILED'}），"
                    "严禁自动盲重试，请人工排查后重新发起审批。"
                ),
            }
        if row.status == OpsReportStatus.REJECTED.value:
            return {
                "ok": False,
                "error_code": "REPORT_ALREADY_REJECTED",
                "report_id": row.id,
                "approval_id": row.approval_id,
                "status": OpsReportStatus.REJECTED.value,
                "message": "该审批单已被拒绝，禁止执行发布。",
            }
        return {
            "ok": False,
            "error_code": "IDEMPOTENCY_ARGS_MISMATCH",
            "report_id": row.id,
            "approval_id": row.approval_id,
            "status": row.status,
            "message": "待审批记录参数与当前执行参数不一致，已拒绝执行。",
        }

    async def publish(
        self,
        ctx: RuntimeContext,
        *,
        title: str,
        period_label: str,
        target_channel: str,
        content_markdown: str,
        citations: list[dict[str, Any]] | None = None,
        metrics_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """双层 RBAC 校验 + 原子认领 publishing + 严格一次 published 写入（严禁盲重试）。"""
        if not ctx.has_any_role(APPROVER_ROLES):
            return {
                "ok": False,
                "error_code": "APPROVAL_PERMISSION_DENIED",
                "status": OpsReportStatus.FAILED.value,
                "message": (
                    f"权限不足：用户 '{ctx.user_id}'（角色 {list(ctx.roles)}）"
                    "无权批准或执行运营复盘报告发布，仅限 admin 角色。"
                ),
            }

        try:
            normalized = self._validate_report_inputs(
                title=title,
                period_label=period_label,
                target_channel=target_channel,
                content_markdown=content_markdown,
                citations=citations,
                metrics_snapshot=metrics_snapshot,
            )
        except OpsReportError as exc:
            return {
                "ok": False,
                "error_code": exc.code,
                "status": OpsReportStatus.FAILED.value,
                "message": exc.message,
            }

        approval_id, requested_by, review_comment = await self._resolve_approval_metadata(ctx)
        if self.require_four_eyes and requested_by and requested_by == ctx.user_id:
            return {
                "ok": False,
                "error_code": "FOUR_EYES_REQUIRED",
                "status": OpsReportStatus.FAILED.value,
                "message": "已启用四眼审批策略（REPORTS_REQUIRE_FOUR_EYES=true），发起人与审批人不能为同一账号。",
            }

        args_hash = compute_args_hash(**normalized)
        idem_key = compute_idempotency_key(
            tenant_id=ctx.tenant_id,
            session_id=ctx.session_id,
            approval_id=approval_id,
            args_hash=args_hash,
        )
        now = utc_now()
        clean_comment = (
            review_comment.strip()
            if isinstance(review_comment, str) and review_comment.strip()
            else None
        )

        # ---- Transaction 1: 原子认领为 publishing ----
        async def _claim() -> tuple[str | None, dict[str, Any] | None]:
            async with self._db.session_factory() as db:
                res = await db.execute(
                    update(OpsReportORM)
                    .where(
                        OpsReportORM.tenant_id == ctx.tenant_id,
                        OpsReportORM.idempotency_key == idem_key,
                        OpsReportORM.status == OpsReportStatus.PENDING_APPROVAL.value,
                    )
                    .values(
                        status=OpsReportStatus.PUBLISHING.value,
                        approved_by=ctx.user_id,
                        review_comment=clean_comment,
                        error_code=None,
                        error_message=None,
                        updated_at=now,
                    )
                )
                if res.rowcount == 1:
                    await db.commit()
                    claimed_id = await db.scalar(
                        select(OpsReportORM.id).where(
                            OpsReportORM.tenant_id == ctx.tenant_id,
                            OpsReportORM.idempotency_key == idem_key,
                        )
                    )
                    return str(claimed_id), None

                existing = await self._find_existing_row(
                    db,
                    tenant_id=ctx.tenant_id,
                    idempotency_key=idem_key,
                    approval_id=approval_id,
                )
                if existing is not None:
                    return None, self._existing_outcome(existing, args_hash=args_hash)

                report_id = new_report_id()
                orm = OpsReportORM(
                    id=report_id,
                    tenant_id=ctx.tenant_id,
                    session_id=ctx.session_id,
                    approval_id=approval_id,
                    idempotency_key=idem_key,
                    args_hash=args_hash,
                    title=normalized["title"],
                    period_label=normalized["period_label"],
                    target_channel=normalized["target_channel"],
                    content_markdown=normalized["content_markdown"],
                    citations_json=json.dumps(normalized["citations"], ensure_ascii=False),
                    metrics_snapshot_json=json.dumps(
                        normalized["metrics_snapshot"], ensure_ascii=False
                    ),
                    status=OpsReportStatus.PUBLISHING.value,
                    created_by=requested_by or ctx.user_id,
                    approved_by=ctx.user_id,
                    review_comment=clean_comment,
                    created_at=now,
                    updated_at=now,
                    published_at=None,
                )
                db.add(orm)
                try:
                    await db.commit()
                    return report_id, None
                except IntegrityError:
                    await db.rollback()
                    raced = await self._find_existing_row(
                        db,
                        tenant_id=ctx.tenant_id,
                        idempotency_key=idem_key,
                        approval_id=approval_id,
                    )
                    if raced is not None:
                        return None, self._existing_outcome(raced, args_hash=args_hash)
                    raise

        if self._sqlite_memory_lock is not None:
            async with self._sqlite_memory_lock:
                claimed_report_id, early_result = await _claim()
        else:
            claimed_report_id, early_result = await _claim()

        if early_result is not None:
            return early_result
        assert claimed_report_id is not None

        # ---- Transaction 2: 执行收尾并推进 publishing -> published / failed ----
        try:
            if self._before_finalize_hook is not None:
                maybe = self._before_finalize_hook(claimed_report_id, ctx)
                if inspect.isawaitable(maybe):
                    await maybe

            pub_ts = utc_now()

            async def _finalize_published() -> None:
                async with self._db.session_factory() as db:
                    updated = await db.execute(
                        update(OpsReportORM)
                        .where(
                            OpsReportORM.id == claimed_report_id,
                            OpsReportORM.tenant_id == ctx.tenant_id,
                            OpsReportORM.status == OpsReportStatus.PUBLISHING.value,
                        )
                        .values(
                            status=OpsReportStatus.PUBLISHED.value,
                            approved_by=ctx.user_id,
                            published_at=pub_ts,
                            updated_at=pub_ts,
                            error_code=None,
                            error_message=None,
                        )
                    )
                    if updated.rowcount != 1:
                        raise RuntimeError("报告认领状态已变化，无法提交 published。")
                    await db.commit()

            if self._sqlite_memory_lock is not None:
                async with self._sqlite_memory_lock:
                    await _finalize_published()
            else:
                await _finalize_published()

            return {
                "ok": True,
                "replayed": False,
                "status": OpsReportStatus.PUBLISHED.value,
                "report_id": claimed_report_id,
                "approval_id": approval_id,
                "title": normalized["title"],
                "period_label": normalized["period_label"],
                "target_channel": normalized["target_channel"],
                "created_by": requested_by or ctx.user_id,
                "approved_by": ctx.user_id,
                "published_at": pub_ts.isoformat(),
                "message": (
                    f"运营复盘报告《{normalized['title']}》已成功发布"
                    f"（report_id={claimed_report_id}，目标={normalized['target_channel']}）。"
                ),
            }
        except asyncio.CancelledError:
            # 取消/断连时严禁回退为 pending_approval；保留 publishing 供人工核实，防止盲重试
            logger.warning(
                "ops_report_publish_cancelled report_id=%s tenant_id=%s",
                claimed_report_id,
                ctx.tenant_id,
            )
            raise
        except Exception as exc:
            err_code = "REPORT_PUBLISH_TIMEOUT" if isinstance(exc, TimeoutError) else "REPORT_PUBLISH_FAILED"
            safe_msg = _sanitize_error_message(exc)
            logger.warning(
                "ops_report_publish_failed report_id=%s tenant_id=%s code=%s",
                claimed_report_id,
                ctx.tenant_id,
                err_code,
            )
            try:
                fail_ts = utc_now()

                async def _mark_failed() -> None:
                    async with self._db.session_factory() as db:
                        await db.execute(
                            update(OpsReportORM)
                            .where(
                                OpsReportORM.id == claimed_report_id,
                                OpsReportORM.tenant_id == ctx.tenant_id,
                                OpsReportORM.status == OpsReportStatus.PUBLISHING.value,
                            )
                            .values(
                                status=OpsReportStatus.FAILED.value,
                                error_code=err_code,
                                error_message=safe_msg,
                                updated_at=fail_ts,
                            )
                        )
                        await db.commit()

                if self._sqlite_memory_lock is not None:
                    async with self._sqlite_memory_lock:
                        await _mark_failed()
                else:
                    await _mark_failed()
            except Exception:
                # 即使标记 failed 失败，行仍停留在 publishing，后续重试仍会被 fail-closed 拦截
                logger.exception("Failed to transition publishing -> failed for %s", claimed_report_id)

            return {
                "ok": False,
                "error_code": err_code,
                "report_id": claimed_report_id,
                "approval_id": approval_id,
                "status": OpsReportStatus.FAILED.value,
                "message": f"报告发布失败（{err_code}）：{safe_msg}。严禁自动盲重试，请人工排查。",
            }

    async def list_reports(
        self,
        ctx: RuntimeContext,
        *,
        status: str | None = None,
        session_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> OpsReportListDTO:
        if status and not _is_valid_status(status):
            raise OpsReportError("INVALID_REPORT_STATUS", f"不支持的状态筛选值: {status}")
        safe_limit = max(1, min(100, int(limit)))
        safe_offset = max(0, int(offset))

        filters = [OpsReportORM.tenant_id == ctx.tenant_id]
        if status:
            filters.append(OpsReportORM.status == status)
        if session_id and session_id.strip():
            filters.append(OpsReportORM.session_id == session_id.strip())

        async with self._db.session_factory() as db:
            total = int(
                (await db.execute(select(func.count()).select_from(OpsReportORM).where(*filters))).scalar_one()
            )
            rows = (
                await db.execute(
                    select(OpsReportORM)
                    .where(*filters)
                    .order_by(desc(OpsReportORM.created_at), desc(OpsReportORM.id))
                    .limit(safe_limit)
                    .offset(safe_offset)
                )
            ).scalars().all()
            return OpsReportListDTO(
                total=total,
                limit=safe_limit,
                offset=safe_offset,
                items=[orm_to_dto(r) for r in rows],
            )

    async def get_report(self, ctx: RuntimeContext, report_id: str) -> OpsReportDTO | None:
        async with self._db.session_factory() as db:
            row = (
                await db.execute(
                    select(OpsReportORM).where(
                        OpsReportORM.tenant_id == ctx.tenant_id,
                        OpsReportORM.id == report_id.strip(),
                    )
                )
            ).scalar_one_or_none()
            return orm_to_dto(row) if row is not None else None

    async def get_report_by_approval(
        self,
        tenant_id: str,
        session_id: str,
        approval_id: str,
    ) -> OpsReportDTO | None:
        async with self._db.session_factory() as db:
            row = (
                await db.execute(
                    select(OpsReportORM).where(
                        OpsReportORM.tenant_id == tenant_id,
                        OpsReportORM.session_id == session_id,
                        OpsReportORM.approval_id == approval_id,
                    )
                )
            ).scalar_one_or_none()
            return orm_to_dto(row) if row is not None else None
