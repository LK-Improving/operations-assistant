from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any

MAX_BUSINESS_SQL_LENGTH = 4000

# 逻辑表名 -> (物理表名, 对外暴露列清单；严禁暴露 tenant_id)
LOGICAL_BUSINESS_TABLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "users": (
        "biz_users",
        (
            "user_id",
            "username",
            "city",
            "region",
            "member_level",
            "signup_date",
            "acquisition_channel",
        ),
    ),
    "products": (
        "biz_products",
        (
            "sku_id",
            "product_name",
            "category",
            "sub_category",
            "brand",
            "list_price",
            "unit_cost",
            "status",
        ),
    ),
    "orders": (
        "biz_orders",
        (
            "order_id",
            "user_id",
            "order_date",
            "order_status",
            "channel",
            "payment_method",
            "shipping_city",
            "paid_amount",
        ),
    ),
    "order_items": (
        "biz_order_items",
        (
            "item_id",
            "order_id",
            "sku_id",
            "quantity",
            "unit_price",
            "discount_amount",
            "line_amount",
        ),
    ),
    "refunds": (
        "biz_refunds",
        (
            "refund_id",
            "order_id",
            "refund_date",
            "refund_amount",
            "refund_reason",
            "refund_status",
        ),
    ),
}

_FORBIDDEN_FUNC_PREFIXES = (
    "pg_",
    "lo_",
    "dblink",
    "read_",
    "duckdb_",
    "parquet_",
    "sqlite_",
    "postgres_",
    "mysql_",
    "http_",
    "inet_",
    "txid_",
    "brin_",
    "gin_",
    "gist_",
    "st_read",
)

_FORBIDDEN_FUNC_NAMES = frozenset(
    {
        "current_setting",
        "set_config",
        "current_user",
        "session_user",
        "current_database",
        "current_schema",
        "current_schemas",
        "version",
        "query_to_xml",
        "table_to_xml",
        "cursor_to_xml",
        "generate_series",
        "random",
        "setseed",
        "sleep",
        "glob",
        "ls",
        "getenv",
        "shell",
        "system",
        "copy",
    }
)

_ALLOWED_FUNC_CLASS_NAMES = (
    # 聚合
    "Count",
    "Sum",
    "Avg",
    "Min",
    "Max",
    "CountIf",
    "GroupConcat",
    "StringAgg",
    "ArrayAgg",
    "AnyValue",
    "Stddev",
    "StddevSamp",
    "StddevPop",
    "Variance",
    "VariancePop",
    # 条件与类型转换
    "Coalesce",
    "Nullif",
    "If",
    "Case",
    "Cast",
    "TryCast",
    "SafeCast",
    # 数值
    "Round",
    "Abs",
    "Floor",
    "Ceil",
    "Mod",
    "Pow",
    "Sqrt",
    "Greatest",
    "Least",
    "Ln",
    "Log",
    "Exp",
    "Sign",
    # 字符串
    "Lower",
    "Upper",
    "Trim",
    "Length",
    "Substring",
    "Concat",
    "ConcatWs",
    "Replace",
    "SplitPart",
    "StrPosition",
    "Left",
    "Right",
    "Initcap",
    "Reverse",
    "Like",
    "ILike",
    # 日期时间
    "DateTrunc",
    "DatePart",
    "Extract",
    "Year",
    "Month",
    "Day",
    "Hour",
    "Minute",
    "Second",
    "TimeToStr",
    "StrToTime",
    "StrToDate",
    "DateDiff",
    "DateAdd",
    "CurrentDate",
    "CurrentTimestamp",
    # 窗口函数
    "RowNumber",
    "Rank",
    "DenseRank",
    "Lag",
    "Lead",
    "FirstValue",
    "LastValue",
    "Ntile",
    "PercentRank",
    "CumeDist",
    # 逻辑辅助（sqlglot 30.x 兼容）
    "And",
    "Or",
    "Xor",
    "Exists",
)

_FORBIDDEN_AST_CLASS_NAMES = (
    "Insert",
    "Update",
    "Delete",
    "Drop",
    "Alter",
    "Create",
    "Command",
    "Pragma",
    "Copy",
    "Set",
    "Use",
    "Transaction",
    "Commit",
    "Rollback",
    "Attach",
    "Detach",
    "LoadData",
    "Describe",
    "Show",
    "Into",
    "Merge",
    "TruncateTable",
    "Anonymous",
    "GenerateSeries",
    "ExplodingGenerateSeries",
    "Lock",
)


class BusinessSQLSecurityError(ValueError):
    """业务只读 SQL 违背只读约束、访问未授权表/函数或试图绕过租户隔离时抛出。"""


@dataclass(frozen=True)
class PreparedBusinessSQL:
    """经过 AST 白名单校验与强制租户 CTE 包装后的可执行 SQL。"""

    executable_sql: str
    logical_sql: str
    tables_queried: tuple[str, ...]


def _build_type_tuple(exp_module: Any, names: tuple[str, ...]) -> tuple[type[Any], ...]:
    out: list[type[Any]] = []
    for name in names:
        cls = getattr(exp_module, name, None)
        if isinstance(cls, type):
            out.append(cls)
    return tuple(out)


def prepare_tenant_scoped_sql(raw_sql: str, *, dialect: str) -> PreparedBusinessSQL:
    """严格校验业务只读 SQL 并在 AST 层注入不可绕过的租户过滤 CTE。

    约束：
    1. 仅允许单条只读 SELECT / WITH 查询（禁用递归 CTE、DDL/DML、锁表、跨 schema 访问）。
    2. 仅允许引用 5 张业务逻辑表（users / products / orders / order_items / refunds）与本地 CTE，
       禁止引用物理表 biz_* 或任何系统表（agent_checkpoints、kb_*、pg_catalog、information_schema 等）。
    3. 禁止用户定义与 5 张业务逻辑表同名的 CTE（防 CTE 遮蔽绕过租户注入）。
    4. 自动在查询最前端注入按 `:__tenant_id` 过滤的只读 CTE，且强制仅暴露业务列。
    """
    cleaned = (raw_sql or "").strip()
    if not cleaned:
        raise BusinessSQLSecurityError("SQL 查询语句不能为空。")
    if len(cleaned) > MAX_BUSINESS_SQL_LENGTH:
        raise BusinessSQLSecurityError(
            f"SQL 语句过长（{len(cleaned)} 字符），最大允许 {MAX_BUSINESS_SQL_LENGTH} 字符。"
        )
    if "\x00" in cleaned:
        raise BusinessSQLSecurityError("SQL 中禁止包含空字节。")
    if ":__tenant_id" in cleaned.lower():
        raise BusinessSQLSecurityError("SQL 中禁止引用内部保留参数。")

    try:
        sqlglot = importlib.import_module("sqlglot")
        exp = importlib.import_module("sqlglot.expressions")
    except ModuleNotFoundError as exc:
        raise BusinessSQLSecurityError(
            "安全 SQL 解析器 sqlglot 未安装，请执行 `uv sync --extra files`。"
        ) from exc

    try:
        parsed = sqlglot.parse(cleaned, read="postgres")
    except Exception as exc:
        raise BusinessSQLSecurityError(f"SQL 语法解析失败：{exc}") from exc

    non_empty = [stmt for stmt in parsed if stmt is not None]
    if len(non_empty) != 1:
        raise BusinessSQLSecurityError("仅允许执行单条只读 SELECT / WITH 查询语句。")

    stmt = non_empty[0]
    allowed_roots = _build_type_tuple(exp, ("Select", "Union", "Intersect", "Except", "Subquery"))
    if not isinstance(stmt, allowed_roots):
        raise BusinessSQLSecurityError(
            f"仅允许只读查询语句（SELECT / WITH），已拦截：{type(stmt).__name__}"
        )

    # 禁止递归 CTE
    for with_node in stmt.find_all(exp.With):
        if with_node.args.get("recursive"):
            raise BusinessSQLSecurityError("禁止使用 WITH RECURSIVE 递归查询。")

    # 禁止一切写/管理/锁表/匿名函数 AST 节点
    forbidden_types = _build_type_tuple(exp, _FORBIDDEN_AST_CLASS_NAMES)
    for node in stmt.walk():
        if isinstance(node, forbidden_types):
            label = (
                node.name if isinstance(node, exp.Anonymous) and node.name else type(node).__name__
            )
            raise BusinessSQLSecurityError(f"检测到被禁止的 SQL 语法或未授权函数：{label}")
        # 禁止任何显式参数占位符（防止篡改 :__tenant_id 或注入参数）
        if isinstance(node, (exp.Parameter, exp.Placeholder)):
            raise BusinessSQLSecurityError("业务分析 SQL 请直接使用字面量条件，禁止参数占位符。")

    # 校验用户自建 CTE 名称不得遮蔽业务表或访问 biz_*
    cte_names: set[str] = set()
    for cte in stmt.find_all(exp.CTE):
        alias = (cte.alias_or_name or "").strip().lower()
        if not alias:
            continue
        if alias in LOGICAL_BUSINESS_TABLES or alias.startswith("biz_"):
            raise BusinessSQLSecurityError(
                f"禁止定义与业务表冲突的 CTE 名称：'{alias}'。"
            )
        cte_names.add(alias)

    # 校验所有物理/逻辑表引用
    referenced_logical: list[str] = []
    seen_logical: set[str] = set()
    for tbl in stmt.find_all(exp.Table):
        if not isinstance(tbl.this, exp.Identifier):
            raise BusinessSQLSecurityError("禁止在 FROM/JOIN 中调用表值函数或动态表达式。")
        if tbl.db or tbl.catalog:
            raise BusinessSQLSecurityError("禁止跨 schema 或跨库表访问。")
        tbl_name = tbl.name.lower()
        if tbl_name in LOGICAL_BUSINESS_TABLES:
            if tbl_name not in seen_logical:
                seen_logical.add(tbl_name)
                referenced_logical.append(tbl_name)
        elif tbl_name not in cte_names:
            allowed_list = "、".join(LOGICAL_BUSINESS_TABLES.keys())
            raise BusinessSQLSecurityError(
                f"仅允许查询业务表（{allowed_list}），已拦截未授权表：'{tbl.name}'。"
            )

    if not referenced_logical:
        raise BusinessSQLSecurityError("查询必须至少引用一张业务表（users / products / orders / order_items / refunds）。")

    # 严格函数白名单
    allowed_funcs = _build_type_tuple(exp, _ALLOWED_FUNC_CLASS_NAMES)
    for func_node in stmt.find_all(exp.Func):
        fname = (func_node.sql_name() or "").lower()
        if fname in _FORBIDDEN_FUNC_NAMES or any(
            fname.startswith(prefix) for prefix in _FORBIDDEN_FUNC_PREFIXES
        ):
            raise BusinessSQLSecurityError(f"检测到被禁止的高危 SQL 函数：{fname}")
        if not isinstance(func_node, allowed_funcs):
            raise BusinessSQLSecurityError(
                f"函数 '{fname or type(func_node).__name__}' 不在业务只读分析函数白名单内。"
            )

    output_dialect = "postgres" if dialect == "postgresql" else "sqlite"
    logical_sql = str(stmt.sql(dialect=output_dialect, comments=False))

    # 在最前端注入租户隔离 CTE（不可绕过，且自动裁剪掉 tenant_id 列）
    ordered_tables = tuple(t for t in LOGICAL_BUSINESS_TABLES if t in seen_logical)
    scoped_cte_nodes: list[Any] = []
    for logical_name in ordered_tables:
        physical_table, exposed_cols = LOGICAL_BUSINESS_TABLES[logical_name]
        cols_csv = ", ".join(exposed_cols)
        cte_select = sqlglot.parse_one(
            f"SELECT {cols_csv} FROM {physical_table} WHERE tenant_id = '__TENANT_BIND__'",
            read="postgres",
        )
        # PostgreSQL 12+ 使用 NOT MATERIALIZED 让优化器把条件/JOIN 下推到联合索引
        cte_kwargs: dict[str, Any] = {
            "this": cte_select,
            "alias": exp.TableAlias(this=exp.to_identifier(logical_name)),
        }
        if dialect == "postgresql":
            cte_kwargs["materialized"] = False
        scoped_cte_nodes.append(exp.CTE(**cte_kwargs))

    existing_with = stmt.args.get("with_")
    if existing_with is not None:
        merged_ctes = scoped_cte_nodes + list(existing_with.expressions)
        existing_with.set("expressions", merged_ctes)
    else:
        stmt.set("with_", exp.With(expressions=scoped_cte_nodes))

    rendered = str(stmt.sql(dialect=output_dialect, comments=False))
    # 替换为 SQLAlchemy 绑定参数 :__tenant_id（此前已禁止用户 SQL 含 '__TENANT_BIND__'？再做防碰撞校验）
    if "'__TENANT_BIND__'" not in rendered:
        raise BusinessSQLSecurityError("租户隔离参数注入异常，已拒绝执行。")
    if "'__TENANT_BIND__'" in logical_sql:
        raise BusinessSQLSecurityError("SQL 中包含保留占位字符串，已拒绝执行。")
    executable_sql = rendered.replace("'__TENANT_BIND__'", ":__tenant_id")

    return PreparedBusinessSQL(
        executable_sql=executable_sql,
        logical_sql=logical_sql,
        tables_queried=ordered_tables,
    )
