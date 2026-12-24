from __future__ import annotations

import asyncio
import math
from typing import Annotated, Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from extensions.files.ecommerce_seed import ECOMMERCE_DATASET_GROUP, seed_ecommerce_into_store
from extensions.files.models import AttachmentRef
from extensions.files.storage import AttachmentValidationError
from extensions.files.table_query import (
    ReadOnlySQLViolationError,
    TableMemoryExceededError,
    TableQueryTimeoutError,
    TableSource,
    execute_readonly_multi_table_query,
    execute_readonly_table_query,
)
from server.api.files import _require_user_or_admin, _resolve_file_store
from server.dependencies import ContainerDep, RuntimeContextDep

router = APIRouter(prefix="/api/v1/datasets", tags=["datasets"])

_UPLOAD_CHUNK_SIZE = 64 * 1024

FilterOp = Literal[
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "contains",
    "in",
    "is_null",
    "not_null",
]


class DatasetFilterCondition(BaseModel):
    column: str = Field(..., min_length=1, max_length=128)
    op: FilterOp
    value: Any = None


class DatasetQueryRequest(BaseModel):
    sheet: str | None = None
    page: int = Field(default=1, ge=1, le=100_000)
    page_size: int = Field(default=20, ge=1, le=100)
    sort_by: str | None = None
    sort_dir: Literal["asc", "desc"] = "asc"
    search: str | None = Field(default=None, max_length=200)
    filters: list[DatasetFilterCondition] = Field(default_factory=list, max_length=20)
    columns: list[str] | None = Field(default=None, max_length=100)


class DatasetUpdateRequest(BaseModel):
    table_alias: str | None = Field(default=None, max_length=48)
    dataset_group: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=255)
    persistent: bool | None = None


class DatasetFacetsRequest(BaseModel):
    sheet: str | None = None
    columns: list[str] | None = Field(default=None, max_length=12)
    max_values: int = Field(default=30, ge=2, le=100)


class JoinTableSpec(BaseModel):
    alias: str = Field(..., min_length=1, max_length=48)
    attachment_id: str = Field(..., min_length=1, max_length=64)
    sheet: str | None = None


class JoinPreviewRequest(BaseModel):
    tables: list[JoinTableSpec] = Field(..., min_length=1, max_length=12)
    sql: str = Field(..., min_length=1, max_length=4000)
    max_rows: int = Field(default=50, ge=1, le=200)


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _escape_sql_string(raw: str) -> str:
    return raw.replace("'", "''")


def _escape_like_pattern(raw: str) -> str:
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("'", "''")


def _is_numeric_type(col_type: str) -> bool:
    upper = col_type.upper()
    return any(tok in upper for tok in ("INT", "DOUBLE", "FLOAT", "DECIMAL", "NUMERIC", "REAL", "HUGEINT"))


def _format_literal(raw: Any, col_type: str) -> str:
    if raw is None:
        return "NULL"
    if isinstance(raw, bool):
        return "TRUE" if raw else "FALSE"
    if _is_numeric_type(col_type):
        try:
            num = float(str(raw).strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"error": "INVALID_FILTER_VALUE", "message": f"数值列筛选值非法：{raw!r}"},
            ) from exc
        if not math.isfinite(num):
            raise HTTPException(
                status_code=400,
                detail={"error": "INVALID_FILTER_VALUE", "message": f"数值列筛选值必须为有限数值：{raw!r}"},
            )
        if num.is_integer() and "INT" in col_type.upper():
            return str(int(num))
        return repr(num)
    escaped = _escape_sql_string(str(raw))
    upper = col_type.upper()
    if upper == "DATE":
        return f"CAST('{escaped}' AS DATE)"
    if "TIMESTAMP" in upper:
        return f"CAST('{escaped}' AS TIMESTAMP)"
    return f"'{escaped}'"


def _build_where_clause(
    *,
    filters: list[DatasetFilterCondition],
    search: str | None,
    col_type_map: dict[str, str],
) -> str:
    clauses: list[str] = []
    for cond in filters:
        if cond.column not in col_type_map:
            raise HTTPException(
                status_code=400,
                detail={"error": "UNKNOWN_COLUMN", "message": f"字段 '{cond.column}' 不存在。"},
            )
        col_type = col_type_map[cond.column]
        q_col = _quote_ident(cond.column)
        op = cond.op
        if op == "is_null":
            clauses.append(f"{q_col} IS NULL")
        elif op == "not_null":
            clauses.append(f"{q_col} IS NOT NULL")
        elif op == "contains":
            if cond.value is None or str(cond.value).strip() == "":
                continue
            pat = _escape_like_pattern(str(cond.value).strip().lower())
            clauses.append(f"LOWER(CAST({q_col} AS VARCHAR)) LIKE '%{pat}%' ESCAPE '\\'")
        elif op == "in":
            raw_list = (
                cond.value
                if isinstance(cond.value, list)
                else [p.strip() for p in str(cond.value or "").split(",") if p.strip()]
            )
            if not raw_list:
                continue
            if len(raw_list) > 50:
                raise HTTPException(
                    status_code=400,
                    detail={"error": "TOO_MANY_FILTER_VALUES", "message": "IN 筛选最多支持 50 个值。"},
                )
            lits = ", ".join(_format_literal(v, col_type) for v in raw_list)
            clauses.append(f"{q_col} IN ({lits})")
        else:
            if cond.value is None or str(cond.value).strip() == "":
                continue
            sql_op = {"eq": "=", "neq": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op]
            lit = _format_literal(cond.value, col_type)
            clauses.append(f"{q_col} {sql_op} {lit}")

    cleaned_search = (search or "").strip()
    if cleaned_search:
        pat = _escape_like_pattern(cleaned_search.lower())
        search_cols = list(col_type_map.keys())[:20]
        if search_cols:
            or_parts = [
                f"LOWER(CAST({_quote_ident(c)} AS VARCHAR)) LIKE '%{pat}%' ESCAPE '\\'"
                for c in search_cols
            ]
            clauses.append("(" + " OR ".join(or_parts) + ")")

    return f" WHERE {' AND '.join(clauses)}" if clauses else ""


@router.get("")
async def list_datasets(
    request: Request,
    container: ContainerDep,
    ctx: RuntimeContextDep,
    dataset_group: str | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    """列出当前身份有权访问的表格数据集（支持按分组与关键词筛选）。"""
    store = _resolve_file_store(request, container)
    refs = [r for r in store.list_refs(ctx) if r.kind == "table"]
    cleaned_group = (dataset_group or "").strip()
    cleaned_q = (q or "").strip().lower()

    groups = sorted(
        {
            str(r.metadata.get("dataset_group") or "").strip()
            for r in refs
            if str(r.metadata.get("dataset_group") or "").strip()
        }
    )

    filtered: list[AttachmentRef] = []
    for ref in refs:
        grp = str(ref.metadata.get("dataset_group") or "").strip()
        if cleaned_group and grp != cleaned_group:
            continue
        if cleaned_q:
            alias = str(ref.metadata.get("table_alias") or "").lower()
            desc = str(ref.metadata.get("description") or "").lower()
            cols = " ".join(str(c) for c in (ref.metadata.get("columns_preview") or [])).lower()
            if (
                cleaned_q not in ref.filename.lower()
                and cleaned_q not in alias
                and cleaned_q not in desc
                and cleaned_q not in grp.lower()
                and cleaned_q not in cols
            ):
                continue
        filtered.append(ref)

    return {
        "count": len(filtered),
        "groups": groups,
        "datasets": [r.model_dump(mode="json") for r in filtered],
    }


@router.post("/import", response_model=AttachmentRef, status_code=201)
async def import_dataset(
    request: Request,
    container: ContainerDep,
    ctx: RuntimeContextDep,
    file: Annotated[UploadFile, File(description="待导入的 CSV/TSV/Parquet/XLSX 表格文件")],
    table_alias: Annotated[str | None, Form(description="英文表别名（多表 JOIN 使用）")] = None,
    dataset_group: Annotated[str | None, Form(description="可选数据集分组名")] = None,
    description: Annotated[str | None, Form(description="可选表说明")] = None,
    persistent: Annotated[bool, Form(description="是否设为常驻表（免 24h TTL 自动清理）")] = True,
) -> AttachmentRef:
    _require_user_or_admin(ctx)
    store = _resolve_file_store(request, container)
    max_bytes = store.config.max_upload_bytes
    chunks: list[bytes] = []
    total_size = 0
    try:
        while True:
            chunk = await file.read(_UPLOAD_CHUNK_SIZE)
            if not chunk:
                break
            total_size += len(chunk)
            if total_size > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail={
                        "error": "FILE_TOO_LARGE",
                        "message": f"导入文件超过大小上限（最大 {store.config.max_upload_mb} MB）。",
                    },
                )
            chunks.append(chunk)
    finally:
        await file.close()

    if total_size == 0:
        raise HTTPException(
            status_code=400,
            detail={"error": "EMPTY_FILE", "message": "导入文件不能为空。"},
        )

    filename = file.filename or "unnamed_table.csv"
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in {".csv", ".tsv", ".parquet", ".xlsx"}:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "UNSUPPORTED_FILE_TYPE",
                "message": "数据表管理仅支持导入 .csv / .tsv / .parquet / .xlsx 文件。",
            },
        )

    data = b"".join(chunks)
    try:
        return await asyncio.to_thread(
            store.save_bytes,
            data,
            filename=filename,
            content_type=file.content_type,
            ctx=ctx,
            extra_metadata={
                "table_alias": table_alias or "",
                "dataset_group": (dataset_group or "").strip(),
                "description": (description or "").strip(),
                "persistent": persistent,
            },
        )
    except AttachmentValidationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.code, "message": exc.message},
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "INVALID_DATASET", "message": str(exc)},
        ) from exc


@router.post("/seed-ecommerce")
async def seed_ecommerce(
    request: Request,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    """幂等一键导入 5 张关联电商测试表（users / products / orders / order_items / refunds）。"""
    _require_user_or_admin(ctx)
    store = _resolve_file_store(request, container)
    try:
        refs, skipped = await asyncio.to_thread(
            seed_ecommerce_into_store,
            store,
            ctx,
            dataset_group=ECOMMERCE_DATASET_GROUP,
        )
    except AttachmentValidationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.code, "message": exc.message},
        ) from exc
    return {
        "dataset_group": ECOMMERCE_DATASET_GROUP,
        "total_tables": len(refs),
        "created_count": len(refs) - len(skipped),
        "skipped_aliases": skipped,
        "datasets": [r.model_dump(mode="json") for r in refs],
    }


@router.patch("/{attachment_id}", response_model=AttachmentRef)
async def update_dataset(
    attachment_id: str,
    body: DatasetUpdateRequest,
    request: Request,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> AttachmentRef:
    _require_user_or_admin(ctx)
    store = _resolve_file_store(request, container)
    try:
        return store.update_metadata(
            attachment_id,
            ctx,
            table_alias=body.table_alias,
            dataset_group=body.dataset_group,
            description=body.description,
            persistent=body.persistent,
        )
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail={"error": "DATASET_NOT_FOUND", "message": str(exc)},
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail={"error": "DATASET_FORBIDDEN", "message": str(exc)},
        ) from exc
    except AttachmentValidationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.code, "message": exc.message},
        ) from exc


@router.delete("/{attachment_id}")
async def delete_dataset(
    attachment_id: str,
    request: Request,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    _require_user_or_admin(ctx)
    store = _resolve_file_store(request, container)
    try:
        deleted = store.delete(attachment_id, ctx)
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail={"error": "DATASET_FORBIDDEN", "message": str(exc)},
        ) from exc
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail={"error": "DATASET_NOT_FOUND", "message": f"未找到数据表 '{attachment_id}'。"},
        )
    return {"attachment_id": attachment_id, "deleted": True}


@router.post("/{attachment_id}/query")
async def query_dataset_browser(
    attachment_id: str,
    body: DatasetQueryRequest,
    request: Request,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    """后台数据浏览接口：支持动态多条件 AND 筛选、关键词搜索、排序与服务端分页。"""
    store = _resolve_file_store(request, container)
    try:
        ref, blob_path = store.resolve_blob(attachment_id, ctx)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail={"error": "DATASET_NOT_FOUND", "message": str(exc)},
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail={"error": "DATASET_FORBIDDEN", "message": str(exc)},
        ) from exc

    if ref.kind != "table":
        raise HTTPException(
            status_code=400,
            detail={"error": "NOT_A_TABLE", "message": "仅表格类型支持数据浏览。"},
        )

    def _run_browser() -> dict[str, Any]:
        # 1. 获取权威列清单（DuckDB DESCRIBE，零行扫描）
        probe = execute_readonly_table_query(
            blob_path,
            "SELECT * FROM data LIMIT 1",
            sheet=body.sheet,
            config=store.config,
            max_rows=1,
            hard_max_rows=1,
            timeout_seconds=store.config.query_timeout_seconds,
        )
        table_columns: list[dict[str, str]] = list(probe.get("table_columns") or [])
        col_type_map = {c["name"]: c["type"] for c in table_columns}
        if not col_type_map:
            return {
                "attachment_id": ref.attachment_id,
                "filename": ref.filename,
                "table_alias": ref.metadata.get("table_alias"),
                "sheet_name": probe.get("sheet_name"),
                "sheet_names": probe.get("sheet_names", []),
                "table_columns": [],
                "columns": [],
                "rows": [],
                "total_filtered_rows": 0,
                "total_table_rows": int(probe.get("total_table_rows") or 0),
                "page": body.page,
                "page_size": body.page_size,
                "duration_ms": probe.get("duration_ms", 0.0),
                "sql_executed": "",
            }

        where_sql = _build_where_clause(
            filters=body.filters,
            search=body.search,
            col_type_map=col_type_map,
        )

        # 2. 选择列校验
        if body.columns:
            unknown = [c for c in body.columns if c not in col_type_map]
            if unknown:
                raise HTTPException(
                    status_code=400,
                    detail={"error": "UNKNOWN_COLUMN", "message": f"未知字段：{unknown}"},
                )
            select_sql = ", ".join(_quote_ident(c) for c in body.columns)
        else:
            select_sql = "*"

        # 3. 排序列校验
        order_sql = ""
        if body.sort_by and body.sort_by.strip():
            sort_col = body.sort_by.strip()
            if sort_col not in col_type_map:
                raise HTTPException(
                    status_code=400,
                    detail={"error": "UNKNOWN_COLUMN", "message": f"排序字段 '{sort_col}' 不存在。"},
                )
            direction = "DESC" if body.sort_dir == "desc" else "ASC"
            order_sql = f" ORDER BY {_quote_ident(sort_col)} {direction}"

        # 4. 计算过滤后总行数 + 拉取分页结果
        count_res = execute_readonly_table_query(
            blob_path,
            f"SELECT COUNT(*) AS __cnt FROM data{where_sql}",
            sheet=body.sheet,
            config=store.config,
            max_rows=1,
            hard_max_rows=1,
            timeout_seconds=store.config.query_timeout_seconds,
        )
        total_filtered = int((count_res["rows"][0] or {}).get("__cnt", 0)) if count_res["rows"] else 0

        offset = (body.page - 1) * body.page_size
        page_sql = f"SELECT {select_sql} FROM data{where_sql}{order_sql} LIMIT {body.page_size} OFFSET {offset}"
        page_res = execute_readonly_table_query(
            blob_path,
            page_sql,
            sheet=body.sheet,
            config=store.config,
            max_rows=body.page_size,
            hard_max_rows=100,
            cell_max_chars=500,
            max_response_chars=60000,
            timeout_seconds=store.config.query_timeout_seconds,
        )
        return {
            "attachment_id": ref.attachment_id,
            "filename": ref.filename,
            "table_alias": ref.metadata.get("table_alias"),
            "sheet_name": page_res.get("sheet_name"),
            "sheet_names": page_res.get("sheet_names", []),
            "table_columns": table_columns,
            "columns": page_res.get("columns", []),
            "rows": page_res.get("rows", []),
            "total_filtered_rows": total_filtered,
            "total_table_rows": int(page_res.get("total_table_rows") or 0),
            "page": body.page,
            "page_size": body.page_size,
            "duration_ms": round(
                float(count_res.get("duration_ms") or 0.0) + float(page_res.get("duration_ms") or 0.0),
                2,
            ),
            "sql_executed": page_res.get("sql_executed", page_sql),
        }

    try:
        return await asyncio.to_thread(_run_browser)
    except HTTPException:
        raise
    except ReadOnlySQLViolationError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "SQL_SECURITY_VIOLATION", "message": str(exc)},
        ) from exc
    except TableMemoryExceededError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "TABLE_MEMORY_EXCEEDED", "message": str(exc)},
        ) from exc
    except TableQueryTimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail={"error": "TABLE_QUERY_TIMEOUT", "message": str(exc)},
        ) from exc
    except AttachmentValidationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.code, "message": exc.message},
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "DATASET_QUERY_ERROR", "message": str(exc)},
        ) from exc


@router.post("/{attachment_id}/facets")
async def get_dataset_facets(
    attachment_id: str,
    body: DatasetFacetsRequest,
    request: Request,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    """获取表格分类字段的去重枚举值及计数，用于业务管理页下拉选项与状态统计标签。"""
    store = _resolve_file_store(request, container)
    try:
        ref, blob_path = store.resolve_blob(attachment_id, ctx)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail={"error": "DATASET_NOT_FOUND", "message": str(exc)},
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail={"error": "DATASET_FORBIDDEN", "message": str(exc)},
        ) from exc

    if ref.kind != "table":
        raise HTTPException(
            status_code=400,
            detail={"error": "NOT_A_TABLE", "message": "仅表格类型支持字段值统计。"},
        )

    def _run_facets() -> dict[str, Any]:
        probe = execute_readonly_table_query(
            blob_path,
            "SELECT * FROM data LIMIT 1",
            sheet=body.sheet,
            config=store.config,
            max_rows=1,
            hard_max_rows=1,
            timeout_seconds=store.config.query_timeout_seconds,
        )
        table_columns: list[dict[str, str]] = list(probe.get("table_columns") or [])
        total_table_rows = int(probe.get("total_table_rows") or 0)
        col_type_map = {c["name"]: c["type"] for c in table_columns}
        if not col_type_map or total_table_rows == 0:
            return {
                "attachment_id": ref.attachment_id,
                "sheet_name": probe.get("sheet_name"),
                "sheet_names": probe.get("sheet_names", []),
                "table_columns": table_columns,
                "total_table_rows": total_table_rows,
                "facets": {},
            }

        explicit = body.columns is not None
        if explicit:
            candidate_cols: list[str] = []
            seen: set[str] = set()
            for col in body.columns or []:
                if col not in col_type_map:
                    raise HTTPException(
                        status_code=400,
                        detail={"error": "UNKNOWN_COLUMN", "message": f"字段 '{col}' 不存在。"},
                    )
                if col not in seen:
                    seen.add(col)
                    candidate_cols.append(col)
        else:
            candidate_cols = [
                c["name"]
                for c in table_columns
                if not _is_numeric_type(c["type"])
                and "DATE" not in c["type"].upper()
                and "TIME" not in c["type"].upper()
            ][:12]

        if not candidate_cols:
            return {
                "attachment_id": ref.attachment_id,
                "sheet_name": probe.get("sheet_name"),
                "sheet_names": probe.get("sheet_names", []),
                "table_columns": table_columns,
                "total_table_rows": total_table_rows,
                "facets": {},
            }

        distinct_parts = [
            f"COUNT(DISTINCT {_quote_ident(col)}) AS __d{idx}"
            for idx, col in enumerate(candidate_cols)
        ]
        dist_res = execute_readonly_table_query(
            blob_path,
            f"SELECT {', '.join(distinct_parts)} FROM data",
            sheet=body.sheet,
            config=store.config,
            max_rows=1,
            hard_max_rows=1,
            timeout_seconds=store.config.query_timeout_seconds,
        )
        dist_row = dist_res["rows"][0] if dist_res["rows"] else {}
        min_distinct = 1 if explicit else 2
        qualifying: list[str] = []
        for idx, col in enumerate(candidate_cols):
            cnt = int(dist_row.get(f"__d{idx}") or 0)
            if min_distinct <= cnt <= body.max_values:
                qualifying.append(col)

        if not qualifying:
            return {
                "attachment_id": ref.attachment_id,
                "sheet_name": probe.get("sheet_name"),
                "sheet_names": probe.get("sheet_names", []),
                "table_columns": table_columns,
                "total_table_rows": total_table_rows,
                "facets": {},
            }

        branches = [
            (
                f"SELECT {idx} AS __idx, CAST({_quote_ident(col)} AS VARCHAR) AS __val, "
                f"COUNT(*) AS __cnt FROM data "
                f"WHERE {_quote_ident(col)} IS NOT NULL "
                f"AND TRIM(CAST({_quote_ident(col)} AS VARCHAR)) != '' "
                f"GROUP BY CAST({_quote_ident(col)} AS VARCHAR)"
            )
            for idx, col in enumerate(qualifying)
        ]
        row_cap = min(1000, len(qualifying) * (body.max_values + 1))
        union_res = execute_readonly_table_query(
            blob_path,
            " UNION ALL ".join(branches),
            sheet=body.sheet,
            config=store.config,
            max_rows=row_cap,
            hard_max_rows=1000,
            cell_max_chars=200,
            max_response_chars=80000,
            timeout_seconds=store.config.query_timeout_seconds,
        )

        grouped: dict[str, list[dict[str, Any]]] = {col: [] for col in qualifying}
        for row in union_res.get("rows") or []:
            idx_val = row.get("__idx")
            if not isinstance(idx_val, int) or idx_val < 0 or idx_val >= len(qualifying):
                continue
            val = row.get("__val")
            if val is None or str(val).strip() == "":
                continue
            grouped[qualifying[idx_val]].append(
                {"value": str(val), "count": int(row.get("__cnt") or 0)}
            )

        facets: dict[str, list[dict[str, Any]]] = {}
        for col, items in grouped.items():
            items.sort(key=lambda item: (-item["count"], item["value"]))
            facets[col] = items[: body.max_values]

        return {
            "attachment_id": ref.attachment_id,
            "sheet_name": probe.get("sheet_name"),
            "sheet_names": probe.get("sheet_names", []),
            "table_columns": table_columns,
            "total_table_rows": total_table_rows,
            "facets": facets,
        }

    try:
        return await asyncio.to_thread(_run_facets)
    except HTTPException:
        raise
    except ReadOnlySQLViolationError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "SQL_SECURITY_VIOLATION", "message": str(exc)},
        ) from exc
    except TableMemoryExceededError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "TABLE_MEMORY_EXCEEDED", "message": str(exc)},
        ) from exc
    except TableQueryTimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail={"error": "TABLE_QUERY_TIMEOUT", "message": str(exc)},
        ) from exc
    except AttachmentValidationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.code, "message": exc.message},
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "DATASET_FACETS_ERROR", "message": str(exc)},
        ) from exc


@router.post("/join-preview")
async def join_preview(
    body: JoinPreviewRequest,
    request: Request,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    """在数据表管理台执行多表 JOIN 只读 SQL 试查（强租户隔离与 AST 白名单）。"""
    store = _resolve_file_store(request, container)
    sources: list[TableSource] = []
    for spec in body.tables:
        try:
            ref, blob_path = store.resolve_blob(spec.attachment_id, ctx)
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=404,
                detail={"error": "DATASET_NOT_FOUND", "message": str(exc)},
            ) from exc
        except PermissionError as exc:
            raise HTTPException(
                status_code=403,
                detail={"error": "DATASET_FORBIDDEN", "message": str(exc)},
            ) from exc
        if ref.kind != "table":
            raise HTTPException(
                status_code=400,
                detail={"error": "NOT_A_TABLE", "message": f"附件 '{spec.attachment_id}' 不是表格类型。"},
            )
        sources.append(TableSource(alias=spec.alias, path=blob_path, sheet=spec.sheet))

    try:
        return await asyncio.to_thread(
            execute_readonly_multi_table_query,
            sources,
            body.sql,
            config=store.config,
            max_rows=body.max_rows,
            hard_max_rows=200,
            cell_max_chars=400,
            max_response_chars=40000,
            timeout_seconds=store.config.query_timeout_seconds,
        )
    except ReadOnlySQLViolationError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "SQL_SECURITY_VIOLATION", "message": str(exc)},
        ) from exc
    except TableMemoryExceededError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "TABLE_MEMORY_EXCEEDED", "message": str(exc)},
        ) from exc
    except TableQueryTimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail={"error": "TABLE_QUERY_TIMEOUT", "message": str(exc)},
        ) from exc
    except AttachmentValidationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.code, "message": exc.message},
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "JOIN_QUERY_ERROR", "message": str(exc)},
        ) from exc
