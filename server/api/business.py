from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from core.context import RuntimeContext
from domain.business.service import BusinessDataService, BusinessQueryError, FilterOp
from server.dependencies import ContainerDep, RuntimeContextDep

router = APIRouter(prefix="/api/v1/business", tags=["business"])

_UPLOAD_CHUNK_SIZE = 64 * 1024
_MAX_IMPORT_BYTES = 20 * 1024 * 1024


class BusinessFilterCondition(BaseModel):
    column: str = Field(..., min_length=1, max_length=128)
    op: FilterOp
    value: Any = None


class BusinessQueryRequest(BaseModel):
    page: int = Field(default=1, ge=1, le=100_000)
    page_size: int = Field(default=20, ge=1, le=100)
    sort_by: str | None = None
    sort_dir: Literal["asc", "desc"] = "asc"
    search: str | None = Field(default=None, max_length=200)
    filters: list[BusinessFilterCondition] = Field(default_factory=list, max_length=20)


class BusinessFacetsRequest(BaseModel):
    columns: list[str] | None = Field(default=None, max_length=12)
    max_values: int = Field(default=50, ge=2, le=100)


class BusinessSeedRequest(BaseModel):
    force: bool = False


def _resolve_business_service(container: ContainerDep) -> BusinessDataService:
    svc = container.business_service
    if svc is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "BUSINESS_SERVICE_UNAVAILABLE", "message": "核心业务数据库服务未初始化。"},
        )
    return svc


def _require_writer_role(ctx: RuntimeContext) -> None:
    if not ctx.has_any_role(["user", "admin"]):
        raise HTTPException(
            status_code=403,
            detail={
                "error": "BUSINESS_WRITE_FORBIDDEN",
                "message": "权限不足：仅授权业务账号或管理员可执行业务数据初始化与导入操作。",
            },
        )


@router.get("/status")
async def get_business_status(
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    """获取当前租户在 PostgreSQL 业务库中 5 张核心业务表的记录数与状态。"""
    svc = _resolve_business_service(container)
    return await svc.status(ctx)


@router.post("/seed")
async def seed_business_tables(
    container: ContainerDep,
    ctx: RuntimeContextDep,
    body: BusinessSeedRequest | None = None,
) -> dict[str, Any]:
    """幂等初始化当前租户的 5 张核心电商业务表到 PostgreSQL（users/products/orders/order_items/refunds）。"""
    _require_writer_role(ctx)
    svc = _resolve_business_service(container)
    return await svc.seed_ecommerce(ctx, force=bool(body.force if body else False))


@router.post("/{resource}/query")
async def query_business_resource(
    resource: str,
    body: BusinessQueryRequest,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    """查询指定业务模块记录（强租户隔离、多条件筛选、排序与服务端分页）。"""
    svc = _resolve_business_service(container)
    try:
        return await svc.query_resource(
            ctx,
            resource,
            page=body.page,
            page_size=body.page_size,
            sort_by=body.sort_by,
            sort_dir=body.sort_dir,
            search=body.search,
            filters=[c.model_dump() for c in body.filters],
        )
    except BusinessQueryError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.code, "message": exc.message},
        ) from exc


@router.post("/{resource}/facets")
async def get_business_facets(
    resource: str,
    body: BusinessFacetsRequest,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    """获取指定业务模块分类字段的去重值与计数（用于下拉筛选项与快捷状态标签）。"""
    svc = _resolve_business_service(container)
    try:
        return await svc.get_facets(
            ctx,
            resource,
            columns=body.columns,
            max_values=body.max_values,
        )
    except BusinessQueryError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.code, "message": exc.message},
        ) from exc


@router.get("/{resource}/{record_id}")
async def get_business_record_detail(
    resource: str,
    record_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    """查询单条业务记录及其关联业务数据（如订单对应的客户、商品明细与退款单）。"""
    svc = _resolve_business_service(container)
    try:
        detail = await svc.get_record_detail(ctx, resource, record_id)
    except BusinessQueryError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.code, "message": exc.message},
        ) from exc
    if detail is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "RECORD_NOT_FOUND", "message": f"未找到记录 '{record_id}'。"},
        )
    return detail


@router.post("/{resource}/import", status_code=201)
async def import_business_resource(
    resource: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
    file: Annotated[UploadFile, File(description="待导入的 CSV / TSV / XLSX 业务数据文件")],
) -> dict[str, Any]:
    """导入 CSV / TSV / XLSX 文件并按主键增量更新到 PostgreSQL 核心业务表。"""
    _require_writer_role(ctx)
    svc = _resolve_business_service(container)
    chunks: list[bytes] = []
    total_size = 0
    try:
        while True:
            chunk = await file.read(_UPLOAD_CHUNK_SIZE)
            if not chunk:
                break
            total_size += len(chunk)
            if total_size > _MAX_IMPORT_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail={"error": "FILE_TOO_LARGE", "message": "导入文件超过 20 MB 上限。"},
                )
            chunks.append(chunk)
    finally:
        await file.close()

    if total_size == 0:
        raise HTTPException(
            status_code=400,
            detail={"error": "EMPTY_FILE", "message": "导入文件不能为空。"},
        )

    try:
        return await svc.import_resource_bytes(
            ctx,
            resource,
            b"".join(chunks),
            file.filename or f"{resource}.csv",
        )
    except BusinessQueryError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.code, "message": exc.message},
        ) from exc
