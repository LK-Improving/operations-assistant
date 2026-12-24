from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile

from domain.metrics.models import (
    ChannelBreakdownDTO,
    DataSourceStatusDTO,
    MetricsImportResultDTO,
    MetricsOverviewDTO,
    MetricsTrendDTO,
)
from domain.metrics.service import MAX_IMPORT_BYTES, MetricsError, MetricsService
from server.dependencies import ContainerDep, RuntimeContextDep

router = APIRouter(prefix="/api/v1/metrics", tags=["metrics"])

_UPLOAD_CHUNK_SIZE = 64 * 1024


def _require_service(container: ContainerDep) -> MetricsService:
    svc = container.metrics_service
    if svc is None:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "METRICS_UNAVAILABLE",
                "message": "运营指标服务尚未初始化。",
            },
        )
    return svc


def _raise_http(exc: MetricsError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"error": exc.code, "message": exc.message},
    )


@router.get("/status", response_model=DataSourceStatusDTO)
async def get_metrics_status(
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> DataSourceStatusDTO:
    """返回脱敏后的真实数据源状态（不含 DSN、主机、账号或密钥）。"""
    svc = _require_service(container)
    kb_svc = container.knowledge_service
    embedding_model: str | None = None
    embedding_dims: int | None = None
    if kb_svc is not None and getattr(kb_svc, "is_started", False):
        embedder = getattr(kb_svc, "_embedder", None)
        raw_model = getattr(embedder, "model_name", None)
        raw_dims = getattr(embedder, "dims", None)
        embedding_model = str(raw_model) if raw_model else None
        embedding_dims = int(raw_dims) if isinstance(raw_dims, int) else None
    return await svc.get_data_source_status(
        ctx,
        embedding_model=embedding_model,
        embedding_dims=embedding_dims,
    )


@router.get("/overview", response_model=MetricsOverviewDTO)
async def get_metrics_overview(
    container: ContainerDep,
    ctx: RuntimeContextDep,
    date_param: Annotated[
        str | None,
        Query(alias="date", description="统计日：今天、昨天、前天 或 YYYY-MM-DD（不传定位最新录入日）"),
    ] = None,
) -> MetricsOverviewDTO:
    svc = _require_service(container)
    try:
        return await svc.get_overview(ctx, date_param=date_param)
    except MetricsError as exc:
        raise _raise_http(exc) from exc


@router.get("/trend", response_model=MetricsTrendDTO)
async def get_metrics_trend(
    container: ContainerDep,
    ctx: RuntimeContextDep,
    days: Annotated[int, Query(ge=1, le=90)] = 30,
    start_date: Annotated[str | None, Query(description="可选区间开始 YYYY-MM-DD")] = None,
    end_date: Annotated[str | None, Query(description="可选区间结束 YYYY-MM-DD")] = None,
) -> MetricsTrendDTO:
    svc = _require_service(container)
    try:
        return await svc.get_trend(
            ctx,
            days=days,
            start_date=start_date,
            end_date=end_date,
        )
    except MetricsError as exc:
        raise _raise_http(exc) from exc


@router.get("/channels", response_model=ChannelBreakdownDTO)
async def get_metrics_channels(
    container: ContainerDep,
    ctx: RuntimeContextDep,
    date_param: Annotated[
        str | None,
        Query(alias="date", description="统计日：今天、昨天、前天 或 YYYY-MM-DD（不传定位最新录入日）"),
    ] = None,
    compare_date: Annotated[
        str | None,
        Query(description="可选对比基线日（默认前一日）"),
    ] = None,
) -> ChannelBreakdownDTO:
    svc = _require_service(container)
    try:
        return await svc.get_channels(
            ctx,
            date_param=date_param,
            compare_date_param=compare_date,
        )
    except MetricsError as exc:
        raise _raise_http(exc) from exc


@router.post("/import", response_model=MetricsImportResultDTO)
async def import_metrics_csv(
    container: ContainerDep,
    ctx: RuntimeContextDep,
    file: Annotated[UploadFile, File(description="UTF-8 CSV 运营指标明细（<= 5 MB）")],
    anchor_date: Annotated[
        str | None,
        Form(description="可选基准日 YYYY-MM-DD（仅当 CSV 使用 day_offset 列时生效）"),
    ] = None,
) -> MetricsImportResultDTO:
    svc = _require_service(container)
    if not ctx.has_role("admin"):
        await file.close()
        raise HTTPException(
            status_code=403,
            detail={
                "error": "METRICS_ADMIN_REQUIRED",
                "message": "权限不足：导入运营指标仅限 admin 角色。",
            },
        )

    parsed_anchor: date | None = None
    if anchor_date and anchor_date.strip():
        try:
            parsed_anchor = date.fromisoformat(anchor_date.strip())
        except ValueError as exc:
            await file.close()
            raise HTTPException(
                status_code=400,
                detail={"error": "INVALID_DATE", "message": "anchor_date 必须为 YYYY-MM-DD。"},
            ) from exc

    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            part = await file.read(_UPLOAD_CHUNK_SIZE)
            if not part:
                break
            total += len(part)
            if total > MAX_IMPORT_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail={"error": "FILE_TOO_LARGE", "message": "CSV 文件超过 5 MB 上限。"},
                )
            chunks.append(part)
    finally:
        await file.close()

    if total == 0:
        raise HTTPException(
            status_code=400,
            detail={"error": "EMPTY_FILE", "message": "CSV 文件不能为空。"},
        )

    try:
        return await svc.import_csv_bytes(
            tenant_id=ctx.tenant_id,
            ingested_by=ctx.user_id,
            csv_bytes=b"".join(chunks),
            anchor_date=parsed_anchor,
        )
    except MetricsError as exc:
        raise _raise_http(exc) from exc
