from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from domain.reports.models import OpsReportDTO, OpsReportListDTO
from domain.reports.service import OpsReportError, OpsReportService
from server.dependencies import ContainerDep, RuntimeContextDep

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])


def _require_report_service(container: ContainerDep) -> OpsReportService:
    svc = container.report_service
    if svc is None:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "REPORTS_UNAVAILABLE",
                "message": "运营复盘报告服务尚未初始化。",
            },
        )
    return svc


def _require_user_or_admin(ctx: RuntimeContextDep) -> None:
    if not ctx.has_any_role(("user", "admin")):
        raise HTTPException(
            status_code=403,
            detail={
                "error": "REPORTS_USER_REQUIRED",
                "message": (
                    "权限不足：查看运营复盘报告需要 user 或 admin 角色"
                    "（AUTH_MODE=mock 为 guest）。"
                ),
            },
        )


@router.get("", response_model=OpsReportListDTO)
async def list_reports(
    container: ContainerDep,
    ctx: RuntimeContextDep,
    status: Annotated[str | None, Query(description="可选状态筛选")] = None,
    session_id: Annotated[str | None, Query(description="可选按来源会话筛选")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> OpsReportListDTO:
    """按租户隔离只读分页查询运营复盘报告记录（含待审批/已发布/已拒绝/失败）。"""
    _require_user_or_admin(ctx)
    svc = _require_report_service(container)
    try:
        return await svc.list_reports(
            ctx,
            status=status,
            session_id=session_id,
            limit=limit,
            offset=offset,
        )
    except OpsReportError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.code, "message": exc.message},
        ) from exc


@router.get("/{report_id}", response_model=OpsReportDTO)
async def get_report(
    report_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> OpsReportDTO:
    """按租户隔离查询单条运营复盘报告详情（跨租户或不存在统一返回 404）。"""
    _require_user_or_admin(ctx)
    svc = _require_report_service(container)
    report = await svc.get_report(ctx, report_id)
    if report is None:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "REPORT_NOT_FOUND",
                "message": f"未找到报告 '{report_id}'（可能不存在或无权访问）。",
            },
        )
    return report
