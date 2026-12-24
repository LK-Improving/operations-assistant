from __future__ import annotations

import csv
import importlib
import io
import json
import math
import time
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from sqlalchemy import asc, desc, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import make_url

from core.context import RuntimeContext
from domain.business.models import (
    BizOrderItemORM,
    BizOrderORM,
    BizProductORM,
    BizRefundORM,
    BizUserORM,
    utc_now,
)
from domain.business.seed_data import generate_ecommerce_records
from domain.business.sql_guard import BusinessSQLSecurityError, prepare_tenant_scoped_sql
from domain.db import DomainDBResources

BusinessResource = Literal["users", "products", "orders", "order_items", "refunds"]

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


@dataclass(frozen=True)
class ResourceSpec:
    name: BusinessResource
    model: type[Any]
    pk_col: str
    columns: tuple[tuple[str, str], ...]  # (column_name, sql_type_label)
    default_facet_cols: tuple[str, ...]
    search_cols: tuple[str, ...]


RESOURCE_SPECS: dict[BusinessResource, ResourceSpec] = {
    "users": ResourceSpec(
        name="users",
        model=BizUserORM,
        pk_col="user_id",
        columns=(
            ("user_id", "VARCHAR"),
            ("username", "VARCHAR"),
            ("city", "VARCHAR"),
            ("region", "VARCHAR"),
            ("member_level", "VARCHAR"),
            ("signup_date", "DATE"),
            ("acquisition_channel", "VARCHAR"),
        ),
        default_facet_cols=("member_level", "region", "acquisition_channel"),
        search_cols=("user_id", "username", "city", "region", "member_level", "acquisition_channel"),
    ),
    "products": ResourceSpec(
        name="products",
        model=BizProductORM,
        pk_col="sku_id",
        columns=(
            ("sku_id", "VARCHAR"),
            ("product_name", "VARCHAR"),
            ("category", "VARCHAR"),
            ("sub_category", "VARCHAR"),
            ("brand", "VARCHAR"),
            ("list_price", "DECIMAL"),
            ("unit_cost", "DECIMAL"),
            ("status", "VARCHAR"),
        ),
        default_facet_cols=("status", "category", "sub_category", "brand"),
        search_cols=("sku_id", "product_name", "category", "sub_category", "brand", "status"),
    ),
    "orders": ResourceSpec(
        name="orders",
        model=BizOrderORM,
        pk_col="order_id",
        columns=(
            ("order_id", "VARCHAR"),
            ("user_id", "VARCHAR"),
            ("order_date", "DATE"),
            ("order_status", "VARCHAR"),
            ("channel", "VARCHAR"),
            ("payment_method", "VARCHAR"),
            ("shipping_city", "VARCHAR"),
            ("paid_amount", "DECIMAL"),
        ),
        default_facet_cols=("order_status", "channel", "payment_method"),
        search_cols=("order_id", "user_id", "order_status", "channel", "payment_method", "shipping_city"),
    ),
    "order_items": ResourceSpec(
        name="order_items",
        model=BizOrderItemORM,
        pk_col="item_id",
        columns=(
            ("item_id", "VARCHAR"),
            ("order_id", "VARCHAR"),
            ("sku_id", "VARCHAR"),
            ("quantity", "INTEGER"),
            ("unit_price", "DECIMAL"),
            ("discount_amount", "DECIMAL"),
            ("line_amount", "DECIMAL"),
        ),
        default_facet_cols=(),
        search_cols=("item_id", "order_id", "sku_id"),
    ),
    "refunds": ResourceSpec(
        name="refunds",
        model=BizRefundORM,
        pk_col="refund_id",
        columns=(
            ("refund_id", "VARCHAR"),
            ("order_id", "VARCHAR"),
            ("refund_date", "DATE"),
            ("refund_amount", "DECIMAL"),
            ("refund_reason", "VARCHAR"),
            ("refund_status", "VARCHAR"),
        ),
        default_facet_cols=("refund_status", "refund_reason"),
        search_cols=("refund_id", "order_id", "refund_reason", "refund_status"),
    ),
}

_RESOURCE_ORDER: tuple[BusinessResource, ...] = (
    "users",
    "products",
    "orders",
    "order_items",
    "refunds",
)


class BusinessQueryError(ValueError):
    """业务查询参数非法、字段不存在或格式解析失败。"""

    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _serialize_scalar(val: Any, *, cell_max_chars: int = 500) -> Any:
    if val is None or isinstance(val, bool):
        return val
    if isinstance(val, Decimal):
        fval = float(val)
        return round(fval, 6)
    if isinstance(val, float):
        if not math.isfinite(val):
            return None
        return round(val, 6)
    if isinstance(val, int):
        return val
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    text_val = str(val)
    if len(text_val) > cell_max_chars:
        return text_val[:cell_max_chars] + "...(truncated)"
    return text_val


def _coerce_filter_value(raw: Any, col_type: str) -> Any:
    if raw is None:
        return None
    if col_type == "INTEGER":
        try:
            num = float(str(raw).strip())
        except ValueError as exc:
            raise BusinessQueryError("INVALID_FILTER_VALUE", f"整数筛选值非法：{raw!r}") from exc
        if not math.isfinite(num):
            raise BusinessQueryError("INVALID_FILTER_VALUE", f"整数筛选值必须为有限数值：{raw!r}")
        return int(round(num))
    if col_type == "DECIMAL":
        try:
            d = Decimal(str(raw).strip())
        except (InvalidOperation, ValueError) as exc:
            raise BusinessQueryError("INVALID_FILTER_VALUE", f"金额/数值筛选值非法：{raw!r}") from exc
        if not d.is_finite():
            raise BusinessQueryError("INVALID_FILTER_VALUE", f"数值筛选值必须为有限数值：{raw!r}")
        return d
    if col_type == "DATE":
        text_val = str(raw).strip()[:10]
        try:
            return date.fromisoformat(text_val)
        except ValueError as exc:
            raise BusinessQueryError(
                "INVALID_FILTER_VALUE",
                f"日期筛选值必须为 YYYY-MM-DD 格式：{raw!r}",
            ) from exc
    return str(raw)


def _decode_csv_bytes(data: bytes) -> str:
    if b"\x00" in data[:4096]:
        raise BusinessQueryError("INVALID_FILE", "检测到二进制内容，请上传有效的 CSV / TSV / XLSX 表格。")
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise BusinessQueryError("INVALID_ENCODING", "文件编码不支持，请保存为 UTF-8 或 GB18030/GBK 格式。")


def _parse_uploaded_rows(data: bytes, filename: str) -> list[dict[str, Any]]:
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext in {".csv", ".tsv"}:
        delimiter = "\t" if ext == ".tsv" else ","
        text_content = _decode_csv_bytes(data)
        reader = csv.DictReader(io.StringIO(text_content), delimiter=delimiter)
        if not reader.fieldnames:
            raise BusinessQueryError("EMPTY_FILE", "导入文件缺少表头行。")
        return [
            {(k or "").strip(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k}
            for row in reader
            if any(v is not None and str(v).strip() != "" for v in row.values())
        ]
    if ext == ".xlsx":
        try:
            openpyxl = importlib.import_module("openpyxl")
        except ModuleNotFoundError as exc:
            raise BusinessQueryError(
                "XLSX_UNSUPPORTED",
                "解析 Excel 文件需要可选依赖 openpyxl，请先安装或转换为 CSV 导入。",
                status_code=422,
            ) from exc
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            ws = wb.active
            it = ws.iter_rows(values_only=True)
            header = next(it, None)
            if not header:
                raise BusinessQueryError("EMPTY_FILE", "Excel 工作表缺少表头行。")
            keys = [str(c).strip() if c is not None else "" for c in header]
            out: list[dict[str, Any]] = []
            for row in it:
                if row is None or not any(c is not None and str(c).strip() != "" for c in row):
                    continue
                item: dict[str, Any] = {}
                for idx, k in enumerate(keys):
                    if k and idx < len(row):
                        item[k] = row[idx]
                out.append(item)
            return out
        finally:
            wb.close()
    raise BusinessQueryError(
        "UNSUPPORTED_FILE_TYPE",
        "仅支持导入 .csv / .tsv / .xlsx 业务数据文件。",
        status_code=422,
    )


class BusinessDataService:
    """基于 PostgreSQL（单测兼容 SQLite）的核心业务关系表服务与只读 SQL 分析引擎。"""

    def __init__(self, db: DomainDBResources) -> None:
        self._db = db
        driver = make_url(db.database_url).drivername.lower()
        self._dialect = "postgresql" if driver.startswith("postgresql") else "sqlite"

    @property
    def dialect(self) -> str:
        return self._dialect

    @property
    def storage_label(self) -> str:
        return "PostgreSQL 业务库" if self._dialect == "postgresql" else "SQLite 业务库"

    def _insert_fn(self) -> Any:
        return pg_insert if self._dialect == "postgresql" else sqlite_insert

    @staticmethod
    def _spec(resource: str) -> ResourceSpec:
        spec = RESOURCE_SPECS.get(resource)  # type: ignore[arg-type]
        if spec is None:
            raise BusinessQueryError(
                "UNKNOWN_RESOURCE",
                f"未知业务模块 '{resource}'，支持：users / products / orders / order_items / refunds。",
                status_code=404,
            )
        return spec

    def _orm_to_dict(self, spec: ResourceSpec, obj: Any) -> dict[str, Any]:
        return {
            col_name: _serialize_scalar(getattr(obj, col_name))
            for col_name, _ in spec.columns
        }

    async def status(self, ctx: RuntimeContext) -> dict[str, Any]:
        counts: dict[str, int] = {}
        async with self._db.session_factory() as session:
            for name in _RESOURCE_ORDER:
                spec = RESOURCE_SPECS[name]
                cnt = await session.scalar(
                    select(func.count())
                    .select_from(spec.model)
                    .where(spec.model.tenant_id == ctx.tenant_id)
                )
                counts[name] = int(cnt or 0)
        return {
            "dialect": self._dialect,
            "label": self.storage_label,
            "counts": counts,
            "total_records": sum(counts.values()),
            "initialized": any(v > 0 for v in counts.values()),
        }

    async def seed_ecommerce(
        self,
        ctx: RuntimeContext,
        *,
        seed: int = 20261224,
        user_count: int = 5000,
        order_count: int = 25000,
        force: bool = False,
    ) -> dict[str, Any]:
        """幂等初始化当前租户的 5 张核心业务表（PostgreSQL / SQLite 均支持高速分批入库）。"""
        current = await self.status(ctx)
        counts_before = current["counts"]
        if not force and all(counts_before[name] > 0 for name in _RESOURCE_ORDER):
            return {
                "dialect": self._dialect,
                "created_tables": [],
                "skipped_tables": list(_RESOURCE_ORDER),
                "counts": counts_before,
                "total_records": sum(counts_before.values()),
            }

        generated = generate_ecommerce_records(
            seed=seed,
            user_count=user_count,
            order_count=order_count,
        )
        now = utc_now()
        insert_fn = self._insert_fn()
        created_tables: list[str] = []
        skipped_tables: list[str] = []
        batch_size = 2000 if self._dialect == "postgresql" else 500

        async with self._db.session_factory() as session, session.begin():
            for name in _RESOURCE_ORDER:
                if not force and counts_before[name] > 0:
                    skipped_tables.append(name)
                    continue
                spec = RESOURCE_SPECS[name]
                rows = generated[name]
                table = spec.model.__table__
                for offset in range(0, len(rows), batch_size):
                    chunk = [
                        {**row, "tenant_id": ctx.tenant_id, "updated_at": now}
                        for row in rows[offset : offset + batch_size]
                    ]
                    stmt = insert_fn(table).values(chunk)
                    if force:
                        update_cols = {
                            col_name: stmt.excluded[col_name]
                            for col_name, _ in spec.columns
                            if col_name != spec.pk_col
                        }
                        update_cols["updated_at"] = stmt.excluded["updated_at"]
                        stmt = stmt.on_conflict_do_update(
                            index_elements=["tenant_id", spec.pk_col],
                            set_=update_cols,
                        )
                    else:
                        stmt = stmt.on_conflict_do_nothing(
                            index_elements=["tenant_id", spec.pk_col]
                        )
                    await session.execute(stmt)
                created_tables.append(name)

        after = await self.status(ctx)
        return {
            "dialect": self._dialect,
            "created_tables": created_tables,
            "skipped_tables": skipped_tables,
            "counts": after["counts"],
            "total_records": after["total_records"],
        }

    async def query_resource(
        self,
        ctx: RuntimeContext,
        resource: str,
        *,
        page: int = 1,
        page_size: int = 20,
        sort_by: str | None = None,
        sort_dir: Literal["asc", "desc"] = "asc",
        search: str | None = None,
        filters: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        spec = self._spec(resource)
        start_t = time.perf_counter()
        col_type_map = dict(spec.columns)
        model = spec.model

        predicates: list[Any] = [model.tenant_id == ctx.tenant_id]
        for raw_cond in filters or []:
            col_name = str(raw_cond.get("column") or "").strip()
            op = str(raw_cond.get("op") or "").strip()
            val = raw_cond.get("value")
            if col_name not in col_type_map:
                raise BusinessQueryError("UNKNOWN_COLUMN", f"字段 '{col_name}' 不存在。")
            col_attr = getattr(model, col_name)
            col_type = col_type_map[col_name]

            if op == "is_null":
                predicates.append(col_attr.is_(None))
            elif op == "not_null":
                predicates.append(col_attr.is_not(None))
            elif op == "contains":
                if val is None or str(val).strip() == "":
                    continue
                pat = f"%{str(val).strip().lower()}%"
                predicates.append(func.lower(col_attr.cast(model.tenant_id.type)).like(pat))
            elif op == "in":
                raw_list = (
                    val
                    if isinstance(val, list)
                    else [p.strip() for p in str(val or "").split(",") if p.strip()]
                )
                if not raw_list:
                    continue
                if len(raw_list) > 50:
                    raise BusinessQueryError("TOO_MANY_FILTER_VALUES", "IN 筛选最多支持 50 个值。")
                coerced = [_coerce_filter_value(item, col_type) for item in raw_list]
                predicates.append(col_attr.in_(coerced))
            else:
                if val is None or str(val).strip() == "":
                    continue
                coerced_val = _coerce_filter_value(val, col_type)
                if op == "eq":
                    predicates.append(col_attr == coerced_val)
                elif op == "neq":
                    predicates.append(col_attr != coerced_val)
                elif op == "gt":
                    predicates.append(col_attr > coerced_val)
                elif op == "gte":
                    predicates.append(col_attr >= coerced_val)
                elif op == "lt":
                    predicates.append(col_attr < coerced_val)
                elif op == "lte":
                    predicates.append(col_attr <= coerced_val)
                else:
                    raise BusinessQueryError("INVALID_FILTER_OP", f"不支持的筛选操作符：{op!r}")

        cleaned_search = (search or "").strip().lower()
        if cleaned_search and spec.search_cols:
            from sqlalchemy import or_

            pat = f"%{cleaned_search}%"
            predicates.append(
                or_(
                    *[
                        func.lower(getattr(model, c).cast(model.tenant_id.type)).like(pat)
                        for c in spec.search_cols
                    ]
                )
            )

        order_exprs: list[Any] = []
        if sort_by and sort_by.strip():
            sort_col = sort_by.strip()
            if sort_col not in col_type_map:
                raise BusinessQueryError("UNKNOWN_COLUMN", f"排序字段 '{sort_col}' 不存在。")
            col_attr = getattr(model, sort_col)
            order_exprs.append(desc(col_attr) if sort_dir == "desc" else asc(col_attr))
            if sort_col != spec.pk_col:
                order_exprs.append(asc(getattr(model, spec.pk_col)))
        else:
            order_exprs.append(asc(getattr(model, spec.pk_col)))

        async with self._db.session_factory() as session:
            total_table = int(
                (
                    await session.scalar(
                        select(func.count()).select_from(model).where(model.tenant_id == ctx.tenant_id)
                    )
                )
                or 0
            )
            total_filtered = int(
                (await session.scalar(select(func.count()).select_from(model).where(*predicates)))
                or 0
            )
            offset = (page - 1) * page_size
            result = await session.scalars(
                select(model).where(*predicates).order_by(*order_exprs).offset(offset).limit(page_size)
            )
            rows = [self._orm_to_dict(spec, item) for item in result.all()]

        duration_ms = round((time.perf_counter() - start_t) * 1000, 2)
        return {
            "resource": spec.name,
            "dialect": self._dialect,
            "table_columns": [{"name": c, "type": t} for c, t in spec.columns],
            "columns": [c for c, _ in spec.columns],
            "rows": rows,
            "total_filtered_rows": total_filtered,
            "total_table_rows": total_table,
            "page": page,
            "page_size": page_size,
            "duration_ms": duration_ms,
        }

    async def get_facets(
        self,
        ctx: RuntimeContext,
        resource: str,
        *,
        columns: list[str] | None = None,
        max_values: int = 50,
    ) -> dict[str, Any]:
        spec = self._spec(resource)
        col_type_map = dict(spec.columns)
        model = spec.model

        target_cols: list[str]
        if columns is not None:
            target_cols = []
            seen: set[str] = set()
            for c in columns:
                if c not in col_type_map:
                    raise BusinessQueryError("UNKNOWN_COLUMN", f"字段 '{c}' 不存在。")
                if c not in seen:
                    seen.add(c)
                    target_cols.append(c)
        else:
            target_cols = list(spec.default_facet_cols)

        facets: dict[str, list[dict[str, Any]]] = {}
        async with self._db.session_factory() as session:
            total_table = int(
                (
                    await session.scalar(
                        select(func.count()).select_from(model).where(model.tenant_id == ctx.tenant_id)
                    )
                )
                or 0
            )
            for col_name in target_cols:
                col_attr = getattr(model, col_name)
                rows = (
                    await session.execute(
                        select(col_attr, func.count().label("cnt"))
                        .where(
                            model.tenant_id == ctx.tenant_id,
                            col_attr.is_not(None),
                        )
                        .group_by(col_attr)
                        .order_by(desc(func.count()), asc(col_attr))
                        .limit(max_values)
                    )
                ).all()
                facets[col_name] = [
                    {"value": str(val), "count": int(cnt)}
                    for val, cnt in rows
                    if val is not None and str(val).strip() != ""
                ]

        return {
            "resource": spec.name,
            "dialect": self._dialect,
            "table_columns": [{"name": c, "type": t} for c, t in spec.columns],
            "total_table_rows": total_table,
            "facets": facets,
        }

    async def get_record_detail(
        self,
        ctx: RuntimeContext,
        resource: str,
        record_id: str,
    ) -> dict[str, Any] | None:
        spec = self._spec(resource)
        model = spec.model
        pk_attr = getattr(model, spec.pk_col)

        async with self._db.session_factory() as session:
            record = await session.scalar(
                select(model).where(model.tenant_id == ctx.tenant_id, pk_attr == record_id)
            )
            if record is None:
                return None

            row_dict = self._orm_to_dict(spec, record)
            related: dict[str, Any] = {
                "customer": None,
                "order": None,
                "product": None,
                "items": [],
                "product_map": {},
                "refunds": [],
                "recent_orders": [],
            }

            if spec.name == "orders":
                uid = str(record.user_id)
                oid = str(record.order_id)
                cust = await session.scalar(
                    select(BizUserORM).where(
                        BizUserORM.tenant_id == ctx.tenant_id, BizUserORM.user_id == uid
                    )
                )
                if cust is not None:
                    related["customer"] = self._orm_to_dict(RESOURCE_SPECS["users"], cust)

                items = (
                    await session.scalars(
                        select(BizOrderItemORM)
                        .where(
                            BizOrderItemORM.tenant_id == ctx.tenant_id,
                            BizOrderItemORM.order_id == oid,
                        )
                        .order_by(asc(BizOrderItemORM.item_id))
                        .limit(50)
                    )
                ).all()
                related["items"] = [self._orm_to_dict(RESOURCE_SPECS["order_items"], it) for it in items]

                sku_ids = list({str(it.sku_id) for it in items if it.sku_id})
                if sku_ids:
                    prods = (
                        await session.scalars(
                            select(BizProductORM).where(
                                BizProductORM.tenant_id == ctx.tenant_id,
                                BizProductORM.sku_id.in_(sku_ids),
                            )
                        )
                    ).all()
                    related["product_map"] = {
                        str(p.sku_id): self._orm_to_dict(RESOURCE_SPECS["products"], p)
                        for p in prods
                    }

                refunds = (
                    await session.scalars(
                        select(BizRefundORM)
                        .where(
                            BizRefundORM.tenant_id == ctx.tenant_id,
                            BizRefundORM.order_id == oid,
                        )
                        .order_by(desc(BizRefundORM.refund_date))
                        .limit(20)
                    )
                ).all()
                related["refunds"] = [self._orm_to_dict(RESOURCE_SPECS["refunds"], r) for r in refunds]

            elif spec.name == "order_items":
                ord_obj = await session.scalar(
                    select(BizOrderORM).where(
                        BizOrderORM.tenant_id == ctx.tenant_id,
                        BizOrderORM.order_id == str(record.order_id),
                    )
                )
                if ord_obj is not None:
                    related["order"] = self._orm_to_dict(RESOURCE_SPECS["orders"], ord_obj)
                prod_obj = await session.scalar(
                    select(BizProductORM).where(
                        BizProductORM.tenant_id == ctx.tenant_id,
                        BizProductORM.sku_id == str(record.sku_id),
                    )
                )
                if prod_obj is not None:
                    related["product"] = self._orm_to_dict(RESOURCE_SPECS["products"], prod_obj)

            elif spec.name == "refunds":
                ord_obj = await session.scalar(
                    select(BizOrderORM).where(
                        BizOrderORM.tenant_id == ctx.tenant_id,
                        BizOrderORM.order_id == str(record.order_id),
                    )
                )
                if ord_obj is not None:
                    related["order"] = self._orm_to_dict(RESOURCE_SPECS["orders"], ord_obj)

            elif spec.name == "users":
                ords = (
                    await session.scalars(
                        select(BizOrderORM)
                        .where(
                            BizOrderORM.tenant_id == ctx.tenant_id,
                            BizOrderORM.user_id == str(record.user_id),
                        )
                        .order_by(desc(BizOrderORM.order_date), desc(BizOrderORM.order_id))
                        .limit(10)
                    )
                ).all()
                related["recent_orders"] = [
                    self._orm_to_dict(RESOURCE_SPECS["orders"], o) for o in ords
                ]

            elif spec.name == "products":
                items = (
                    await session.scalars(
                        select(BizOrderItemORM)
                        .where(
                            BizOrderItemORM.tenant_id == ctx.tenant_id,
                            BizOrderItemORM.sku_id == str(record.sku_id),
                        )
                        .order_by(desc(BizOrderItemORM.item_id))
                        .limit(10)
                    )
                ).all()
                related["items"] = [self._orm_to_dict(RESOURCE_SPECS["order_items"], it) for it in items]

            return {"resource": spec.name, "record": row_dict, "related": related}

    async def import_resource_bytes(
        self,
        ctx: RuntimeContext,
        resource: str,
        data: bytes,
        filename: str,
    ) -> dict[str, Any]:
        spec = self._spec(resource)
        raw_rows = _parse_uploaded_rows(data, filename)
        if not raw_rows:
            raise BusinessQueryError("EMPTY_FILE", "导入文件不包含有效数据行。")

        col_names = [c for c, _ in spec.columns]
        missing_pk = [i + 1 for i, r in enumerate(raw_rows[:20]) if not str(r.get(spec.pk_col) or "").strip()]
        if spec.pk_col not in raw_rows[0]:
            raise BusinessQueryError(
                "MISSING_REQUIRED_COLUMNS",
                f"导入表缺少必需主键列 '{spec.pk_col}'，期望列：{', '.join(col_names)}。",
                status_code=422,
            )
        if len(missing_pk) == min(len(raw_rows), 20):
            raise BusinessQueryError(
                "INVALID_ROWS",
                f"前 {len(missing_pk)} 行主键列 '{spec.pk_col}' 均为空。",
                status_code=422,
            )

        now = utc_now()
        prepared: list[dict[str, Any]] = []
        for idx, raw in enumerate(raw_rows, start=1):
            pk_val = str(raw.get(spec.pk_col) or "").strip()
            if not pk_val:
                continue
            item: dict[str, Any] = {"tenant_id": ctx.tenant_id, "updated_at": now}
            for col_name, col_type in spec.columns:
                raw_val = raw.get(col_name)
                if raw_val is None or str(raw_val).strip() == "":
                    if col_type == "INTEGER":
                        item[col_name] = 0
                    elif col_type == "DECIMAL":
                        item[col_name] = Decimal("0.00")
                    elif col_type == "DATE":
                        raise BusinessQueryError(
                            "INVALID_ROWS",
                            f"第 {idx} 行缺少日期字段 '{col_name}'。",
                            status_code=422,
                        )
                    else:
                        item[col_name] = ""
                else:
                    try:
                        item[col_name] = _coerce_filter_value(raw_val, col_type)
                    except BusinessQueryError as exc:
                        raise BusinessQueryError(
                            "INVALID_ROWS",
                            f"第 {idx} 行字段 '{col_name}' 格式无效：{exc.message}",
                            status_code=422,
                        ) from exc
            prepared.append(item)

        if not prepared:
            raise BusinessQueryError("EMPTY_FILE", "未解析到可写入的有效业务记录。")

        insert_fn = self._insert_fn()
        table = spec.model.__table__
        batch_size = 1000 if self._dialect == "postgresql" else 500
        async with self._db.session_factory() as session, session.begin():
            for offset in range(0, len(prepared), batch_size):
                chunk = prepared[offset : offset + batch_size]
                stmt = insert_fn(table).values(chunk)
                update_cols = {
                    col_name: stmt.excluded[col_name]
                    for col_name, _ in spec.columns
                    if col_name != spec.pk_col
                }
                update_cols["updated_at"] = stmt.excluded["updated_at"]
                stmt = stmt.on_conflict_do_update(
                    index_elements=["tenant_id", spec.pk_col],
                    set_=update_cols,
                )
                await session.execute(stmt)

        st = await self.status(ctx)
        return {
            "resource": spec.name,
            "imported_rows": len(prepared),
            "total_table_rows": st["counts"][spec.name],
            "dialect": self._dialect,
        }

    async def execute_readonly_sql(
        self,
        ctx: RuntimeContext,
        sql: str,
        *,
        max_rows: int = 50,
        hard_max_rows: int = 200,
        cell_max_chars: int = 300,
        max_response_chars: int = 12000,
        timeout_ms: int = 5000,
    ) -> dict[str, Any]:
        """面向 AI Agent 的只读业务库分析入口（强租户 CTE 隔离 + 只读事务 + 硬超时 + 预算截断）。"""
        start_t = time.perf_counter()
        effective_limit = max(1, min(int(max_rows), int(hard_max_rows)))
        try:
            prepared = prepare_tenant_scoped_sql(sql, dialect=self._dialect)
        except BusinessSQLSecurityError as exc:
            return {
                "ok": False,
                "error_code": "SQL_SECURITY_VIOLATION",
                "error": str(exc),
            }

        try:
            async with self._db.session_factory() as session, session.begin():
                if self._dialect == "postgresql":
                    await session.execute(text("SET LOCAL TRANSACTION READ ONLY"))
                    await session.execute(
                        text(f"SET LOCAL statement_timeout = '{int(timeout_ms)}ms'")
                    )
                result = await session.execute(
                    text(prepared.executable_sql),
                    {"__tenant_id": ctx.tenant_id},
                )
                columns = [str(col) for col in list(result.keys())]
                fetched = result.fetchmany(effective_limit + 1)
        except Exception as exc:
            msg = str(exc)
            if "statement timeout" in msg.lower() or "canceling statement" in msg.lower():
                return {
                    "ok": False,
                    "error_code": "TABLE_QUERY_TIMEOUT",
                    "error": f"业务数据库查询超过超时上限（{timeout_ms / 1000:g} 秒），请缩小筛选范围后重试。",
                }
            return {
                "ok": False,
                "error_code": "BUSINESS_DB_QUERY_ERROR",
                "error": f"业务数据库查询执行失败：{msg[:300]}",
            }

        truncated = len(fetched) > effective_limit
        bounded = fetched[:effective_limit]
        rows_out: list[dict[str, Any]] = []
        used_chars = 2
        for raw_row in bounded:
            row_dict = {
                col: _serialize_scalar(val, cell_max_chars=cell_max_chars)
                for col, val in zip(columns, raw_row, strict=False)
            }
            encoded = json.dumps(row_dict, ensure_ascii=False, default=str)
            add_len = len(encoded) + (1 if rows_out else 0)
            if used_chars + add_len > max_response_chars:
                truncated = True
                if not rows_out:
                    rows_out.append(row_dict)
                break
            rows_out.append(row_dict)
            used_chars += add_len

        elapsed_ms = round((time.perf_counter() - start_t) * 1000, 2)
        return {
            "ok": True,
            "attachment_id": "business_db",
            "filename": "系统业务数据库",
            "engine": self._dialect,
            "source": "业务数据库",
            "tables_queried": list(prepared.tables_queried),
            "columns": columns,
            "row_count": len(rows_out),
            "total_table_rows": len(rows_out),
            "truncated": truncated,
            "duration_ms": elapsed_ms,
            "rows": rows_out,
            "sql_executed": prepared.logical_sql,
        }
