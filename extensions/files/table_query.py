from __future__ import annotations

import contextlib
import csv
import importlib
import io
import json
import math
import sqlite3
import tempfile
import threading
import time
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from extensions.files.models import FilesConfig
from extensions.files.storage import (
    TABLE_ALIAS_RE,
    AttachmentValidationError,
    apply_duckdb_resource_limits,
    decode_table_text,
    deduplicate_headers,
    infer_columns_schema,
    parquet_cache_filename,
    table_concurrency_slot,
    validate_zip_archive,
)
from extensions.files.xlsx_stream import (
    XlsxSecurityError,
    XlsxStreamFallbackError,
    iter_xlsx_sheet_rows,
    load_date_style_indices,
    load_shared_strings,
    read_xlsx_manifest,
)

MAX_SQL_LENGTH = 4000
_ALLOWED_LOGICAL_TABLES = frozenset({"data"})

# 明确黑名单（与严格 AST 白名单构成双保险）
_FORBIDDEN_FUNC_PREFIXES = (
    "read_",
    "duckdb_",
    "parquet_",
    "sqlite_",
    "postgres_",
    "mysql_",
    "http_",
    "iceberg_",
    "delta_",
    "st_read",
)
_FORBIDDEN_FUNC_NAMES = frozenset(
    {
        "glob",
        "ls",
        "getenv",
        "current_setting",
        "which_secret",
        "sniff_csv",
        "excel_text",
        "range",
        "repeat",
        "generate_series",
        "random",
        "shell",
        "system",
        "query",
        "query_table",
    }
)

# 严格 AST 白名单函数类名（按 sqlglot.expressions 动态解析，兼容多版本）
_ALLOWED_FUNC_CLASS_NAMES = (
    # 聚合
    "Count",
    "Sum",
    "Avg",
    "Min",
    "Max",
    "Median",
    "Quantile",
    "ApproxQuantile",
    "ApproxDistinct",
    "Stddev",
    "StddevSamp",
    "StddevPop",
    "Variance",
    "VariancePop",
    "CountIf",
    "GroupConcat",
    "StringAgg",
    "ArrayAgg",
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
    # 布尔/逻辑与二元辅助（sqlglot 30.x 将 And/Or/Xor/Exists 归入 Func 子类）
    "And",
    "Or",
    "Xor",
    "Exists",
    "AnyValue",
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
)


class ReadOnlySQLViolationError(ValueError):
    """检测到非只读 SQL、多语句注入、未授权表/函数或绕过语法时抛出。"""


class TableQueryTimeoutError(TimeoutError):
    """表格只读 SQL 执行超过硬超时上限时抛出。"""


class TableMemoryExceededError(RuntimeError):
    """表格加载或只读 SQL 执行触达 DuckDB 内存或临时盘上限。"""


@dataclass(frozen=True)
class TableSource:
    """多表 JOIN 查询中的受控逻辑表挂载描述符。"""

    alias: str
    path: Path
    sheet: str | None = None


def _validate_table_alias(raw_alias: str) -> str:
    cleaned = (raw_alias or "").strip().lower()
    if not TABLE_ALIAS_RE.match(cleaned):
        raise ReadOnlySQLViolationError(
            f"表别名 '{raw_alias}' 不合法：仅允许英文字母、数字与下划线，且须以字母或下划线开头。"
        )
    return cleaned


def _load_source_into_duckdb(
    conn: Any,
    table_name: str,
    path: Path,
    *,
    sheet: str | None,
    config: FilesConfig,
    tmp_dir: str,
    tmp_tag: str,
) -> tuple[str | None, list[str]]:
    """将单个文件（或其指定 Sheet）安全加载为 DuckDB 内存表 `"table_name"`。"""
    quoted_tbl = f'"{table_name.replace(chr(34), chr(34) * 2)}"'
    resolved_sheet: str | None = None
    sheet_names: list[str] = []
    ext = path.suffix.lower()

    if ext in {".csv", ".tsv"}:
        raw_bytes = path.read_bytes()
        text = decode_table_text(raw_bytes)
        tmp_csv = Path(tmp_dir) / f"{tmp_tag}.csv"
        tmp_csv.write_text(text, encoding="utf-8", newline="")
        delim_opt = (
            ", delim='\\t', header=true, quote='\"', escape='\"', comment='', max_line_size=10485760"
            if ext == ".tsv"
            else ", delim=',', header=true, quote='\"', escape='\"', comment='', max_line_size=10485760"
        )
        escaped_path = str(tmp_csv).replace("'", "''")
        conn.execute(
            f"CREATE TABLE {quoted_tbl} AS SELECT * FROM read_csv_auto('{escaped_path}'{delim_opt})"
        )
    elif ext == ".parquet":
        escaped_path = str(path.resolve()).replace("'", "''")
        conn.execute(f"CREATE TABLE {quoted_tbl} AS SELECT * FROM read_parquet('{escaped_path}')")
    elif ext == ".xlsx":
        cached = _resolve_parquet_cache(path, sheet)
        if cached is not None:
            cache_path, resolved_sheet, sheet_names = cached
            escaped_cache = str(cache_path.resolve()).replace("'", "''")
            conn.execute(
                f"CREATE TABLE {quoted_tbl} AS SELECT * FROM read_parquet('{escaped_cache}')"
            )
        else:
            resolved_sheet, sheet_names, headers, schema, rows = load_xlsx_sheet_data(
                path,
                sheet=sheet,
                config=config,
            )
            tmp_csv = Path(tmp_dir) / f"{tmp_tag}.csv"
            with tmp_csv.open("w", encoding="utf-8", newline="") as fp:
                writer = csv.writer(fp, quoting=csv.QUOTE_MINIMAL)
                writer.writerow(headers)
                col_types = [c["type"] for c in schema]
                for r in rows:
                    writer.writerow(
                        [_format_cell_for_csv(val, col_types[i]) for i, val in enumerate(r)]
                    )
            cols_map = ", ".join(
                f"'{c['name'].replace(chr(39), chr(39) * 2)}': '{c['type']}'" for c in schema
            )
            escaped_path = str(tmp_csv).replace("'", "''")
            conn.execute(
                f"CREATE TABLE {quoted_tbl} AS SELECT * FROM read_csv('{escaped_path}', header=true, columns={{{cols_map}}})"
            )
    else:
        raise ValueError(f"不支持的表格文件格式: '{ext}'（支持 .csv/.tsv/.parquet/.xlsx）。")

    return resolved_sheet, sheet_names


def _infer_scalar(raw: str) -> Any:
    text = raw.strip()
    if text == "":
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return raw


_SQLITE_TYPE_MAP: dict[str, str] = {
    "BIGINT": "INTEGER",
    "DOUBLE": "REAL",
    "BOOLEAN": "INTEGER",
    "DATE": "TEXT",
    "TIMESTAMP": "TEXT",
    "VARCHAR": "TEXT",
}


def _load_source_into_sqlite(
    conn: sqlite3.Connection,
    table_name: str,
    path: Path,
    *,
    sheet: str | None,
    config: FilesConfig,
) -> tuple[str | None, list[str]]:
    resolved_sheet: str | None = None
    sheet_names: list[str] = []
    schema: list[dict[str, str]] | None = None
    ext = path.suffix.lower()
    if ext in {".csv", ".tsv"}:
        delimiter = "\t" if ext == ".tsv" else ","
        text = decode_table_text(path.read_bytes())
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        headers = next(reader, [])
        raw_rows = [[_infer_scalar(c) for c in row] for row in reader if row]
    elif ext == ".xlsx":
        resolved_sheet, sheet_names, headers, schema, raw_rows = load_xlsx_sheet_data(
            path,
            sheet=sheet,
            config=config,
        )
    else:
        raise ModuleNotFoundError(
            f"查询 '{ext}' 格式表格需要可选依赖 `duckdb`，请执行 `uv sync --extra files`。",
            name="duckdb",
        )
    if not headers:
        raise ValueError(f"表格 '{table_name}' 为空或缺少表头行。")
    safe_cols = [h.strip() or f"col_{i}" for i, h in enumerate(headers)]
    if schema is None:
        schema = infer_columns_schema(safe_cols, raw_rows[:500])
    sqlite_types = [
        _SQLITE_TYPE_MAP.get(str(schema[i].get("type", "")).upper(), "TEXT")
        if i < len(schema)
        else "TEXT"
        for i in range(len(safe_cols))
    ]
    quoted_tbl = f'"{table_name.replace(chr(34), chr(34) * 2)}"'
    cols_ddl = ", ".join(
        f'"{c.replace(chr(34), chr(34) * 2)}" {t}'
        for c, t in zip(safe_cols, sqlite_types, strict=True)
    )
    conn.execute(f"CREATE TABLE {quoted_tbl} ({cols_ddl})")
    if raw_rows:
        placeholders = ", ".join(["?"] * len(safe_cols))
        padded = [
            [
                v.isoformat() if isinstance(v, (datetime, date)) else v
                for v in (r[: len(safe_cols)] + [None] * max(0, len(safe_cols) - len(r)))
            ]
            for r in raw_rows
        ]
        conn.executemany(f"INSERT INTO {quoted_tbl} VALUES ({placeholders})", padded)
    return resolved_sheet, sheet_names


def _is_duckdb_oom_error(exc: Exception) -> bool:
    err_name = type(exc).__name__.lower()
    err_msg = str(exc).lower()
    return (
        "outofmemory" in err_name
        or "out of memory" in err_msg
        or "could not allocate" in err_msg
        or "memory_limit" in err_msg
        or "max_temp_directory_size" in err_msg
    )


def _resolve_parquet_cache(
    path: Path,
    sheet: str | None,
) -> tuple[Path, str, list[str]] | None:
    """若同目录下存在上传阶段预建的 Parquet 缓存且元数据完好，直接返回 (cache_path, sheet_name, sheet_names)。"""
    meta_path = path.with_suffix(".meta.json")
    if not meta_path.is_file():
        return None
    try:
        raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta = raw_meta.get("metadata") if isinstance(raw_meta, dict) else None
        if not isinstance(meta, dict):
            return None
        sheet_names = meta.get("sheet_names")
        if not isinstance(sheet_names, list) or not sheet_names:
            return None
        names = [str(s) for s in sheet_names]
    except (OSError, ValueError, json.JSONDecodeError):
        return None

    if sheet is not None and sheet.strip():
        target_name = sheet.strip()
        if target_name not in names:
            raise ValueError(f"工作表 '{target_name}' 不存在，可用工作表：{names}。")
    else:
        default_sheet = str(meta.get("default_sheet") or "")
        target_name = default_sheet if default_sheet in names else names[0]

    sheet_idx = names.index(target_name)
    cache_path = path.with_name(parquet_cache_filename(path.stem, sheet_idx))
    if cache_path.is_symlink() or not cache_path.is_file():
        return None
    if not cache_path.resolve().is_relative_to(path.parent.resolve()):
        return None
    return cache_path, target_name, names


def _load_sqlglot() -> tuple[Any, Any]:
    try:
        sqlglot = importlib.import_module("sqlglot")
        exp = importlib.import_module("sqlglot.expressions")
    except ModuleNotFoundError as exc:
        raise ModuleNotFoundError(
            "SQL 安全白名单校验需要可选依赖 `sqlglot`，请执行 `uv sync --extra files`（fail-closed 已拒绝执行）。",
            name="sqlglot",
        ) from exc
    return sqlglot, exp


def _build_type_tuple(exp: Any, names: tuple[str, ...]) -> tuple[type, ...]:
    classes: list[type] = []
    for name in names:
        cls = getattr(exp, name, None)
        if isinstance(cls, type):
            classes.append(cls)
    return tuple(classes)


def validate_readonly_sql(
    sql: str,
    *,
    allowed_tables: frozenset[str] = _ALLOWED_LOGICAL_TABLES,
    output_dialect: str = "duckdb",
) -> str:
    """使用 sqlglot (dialect='duckdb') 执行严格 AST 白名单校验，并返回重序列化后的规范 SQL。"""
    cleaned = (sql or "").strip()
    if not cleaned:
        raise ReadOnlySQLViolationError("SQL 语句不能为空。")
    if len(cleaned) > MAX_SQL_LENGTH:
        raise ReadOnlySQLViolationError(f"SQL 语句长度超过上限（最大 {MAX_SQL_LENGTH} 字符）。")

    sqlglot, exp = _load_sqlglot()
    try:
        statements = sqlglot.parse(cleaned, read="duckdb")
    except Exception as exc:
        raise ReadOnlySQLViolationError(f"SQL 语法解析失败或含非法结构：{exc}") from exc

    non_empty = [s for s in statements if s is not None]
    if len(non_empty) != 1:
        raise ReadOnlySQLViolationError("仅允许执行单条只读 SQL 语句（禁止多语句或空语句）。")

    stmt = non_empty[0]
    allowed_roots = _build_type_tuple(exp, ("Select", "Union", "Intersect", "Except", "Subquery"))
    if not isinstance(stmt, allowed_roots):
        raise ReadOnlySQLViolationError(
            f"仅允许只读查询语句（SELECT / WITH），已拦截语句类型：{type(stmt).__name__}"
        )

    # 禁用递归 CTE，防止无限递归耗尽 CPU/内存
    for with_node in stmt.find_all(exp.With):
        if with_node.args.get("recursive"):
            raise ReadOnlySQLViolationError("禁止使用 WITH RECURSIVE 递归查询。")

    # 1. 检查禁止 AST 节点（含 DDL/DML/COPY/PRAGMA/ATTACH/Anonymous/GenerateSeries）
    forbidden_types = _build_type_tuple(exp, _FORBIDDEN_AST_CLASS_NAMES)
    for node in stmt.walk():
        if isinstance(node, forbidden_types):
            label = node.name if isinstance(node, exp.Anonymous) and node.name else type(node).__name__
            raise ReadOnlySQLViolationError(f"检测到被禁止的 SQL 语法或未授权函数：{label}")

    # 2. 收集作用域内 CTE 别名，并校验所有物理表仅允许 `data`
    cte_names = {
        cte.alias_or_name.lower()
        for cte in stmt.find_all(exp.CTE)
        if cte.alias_or_name
    }
    allowed_lower = {name.lower() for name in allowed_tables}
    for tbl in stmt.find_all(exp.Table):
        if not isinstance(tbl.this, exp.Identifier):
            raise ReadOnlySQLViolationError("禁止在 FROM/JOIN 中调用表值函数或动态表达式。")
        if tbl.db or tbl.catalog:
            raise ReadOnlySQLViolationError(
                f"禁止访问跨库或带 schema 前缀的表：'{tbl.sql(dialect='duckdb')}'。"
            )
        tbl_name = tbl.name.lower()
        if tbl_name not in allowed_lower and tbl_name not in cte_names:
            allowed_desc = "、".join(sorted(allowed_lower))
            raise ReadOnlySQLViolationError(
                f"仅允许查询受控逻辑表 {allowed_desc} 或本查询内 CTE，已拦截表：'{tbl.name}'。"
            )

    # 3. 严格函数白名单校验（兼容 SQL 运算符表达式不在 Func 白名单内时的 Binary 区分）
    allowed_funcs = _build_type_tuple(exp, _ALLOWED_FUNC_CLASS_NAMES)
    for func_node in stmt.find_all(exp.Func):
        fname = (func_node.sql_name() or "").lower()
        if fname in _FORBIDDEN_FUNC_NAMES or any(fname.startswith(p) for p in _FORBIDDEN_FUNC_PREFIXES):
            raise ReadOnlySQLViolationError(f"检测到被禁止的高危 SQL 函数：{fname}")
        if not isinstance(func_node, allowed_funcs):
            raise ReadOnlySQLViolationError(
                f"函数 '{fname or type(func_node).__name__}' 不在只读分析函数白名单内。"
            )

    # 4. 返回 AST 重序列化后的规范 SQL（comments=False 彻底剥离注释、$$ 字面量等词法绕过技巧）
    return str(stmt.sql(dialect=output_dialect, comments=False))


def _normalize_cell(val: Any, *, cell_max_chars: int) -> Any:
    if val is None or isinstance(val, bool):
        return val
    if isinstance(val, float):
        if not math.isfinite(val):
            return None
        return round(val, 6) if not val.is_integer() else int(val)
    if isinstance(val, int):
        return val
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    text = str(val)
    if len(text) > cell_max_chars:
        return text[:cell_max_chars] + "...(truncated)"
    return text


def _apply_row_and_budget_limits(
    columns: list[str],
    raw_rows: list[tuple[Any, ...]],
    *,
    effective_limit: int,
    cell_max_chars: int,
    max_response_chars: int,
) -> tuple[list[dict[str, Any]], bool]:
    """严格控制返回行数与总 JSON 字节上限（修复超宽首行穿透 max_response_chars 缺陷）。"""
    truncated = len(raw_rows) > effective_limit
    bounded = raw_rows[:effective_limit]

    result_rows: list[dict[str, Any]] = []
    used_chars = 2  # []
    for row in bounded:
        row_dict = {
            col: _normalize_cell(val, cell_max_chars=cell_max_chars)
            for col, val in zip(columns, row, strict=False)
        }
        row_json = json.dumps(row_dict, ensure_ascii=False, default=str)
        row_json_len = len(row_json) + (1 if result_rows else 0)
        if used_chars + row_json_len > max_response_chars:
            truncated = True
            if not result_rows:
                # 首行超宽：按预算逐步截断字段，绝不穿透总字节上限
                compact: dict[str, Any] = {}
                budget_used = 4
                per_val_cap = max(20, min(cell_max_chars, max_response_chars // max(4, len(columns))))
                for col, val in row_dict.items():
                    clipped = val
                    if isinstance(clipped, str) and len(clipped) > per_val_cap:
                        clipped = clipped[:per_val_cap] + "...(truncated)"
                    entry_len = len(json.dumps({col: clipped}, ensure_ascii=False, default=str)) + 1
                    if budget_used + entry_len > max_response_chars:
                        break
                    compact[col] = clipped
                    budget_used += entry_len
                if compact:
                    result_rows.append(compact)
            break
        result_rows.append(row_dict)
        used_chars += row_json_len

    return result_rows, truncated


def _format_cell_for_csv(val: Any, col_type: str) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, datetime):
        return val.isoformat(sep=" ")
    if isinstance(val, date):
        return val.isoformat()
    text = str(val).strip()
    if text == "" and col_type in {"BIGINT", "DOUBLE", "BOOLEAN", "DATE", "TIMESTAMP"}:
        return ""
    return str(val)


def _load_xlsx_sheet_stream(
    raw_bytes: bytes,
    *,
    sheet: str | None,
    config: FilesConfig,
    deadline: float,
) -> tuple[str, list[str], list[str], list[dict[str, str]], list[list[Any]]]:
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        sheet_entries, date1904 = read_xlsx_manifest(zf)
        if not sheet_entries:
            raise ValueError("Excel 工作簿不包含任何工作表。")
        if len(sheet_entries) > config.max_xlsx_sheets:
            raise AttachmentValidationError(
                "TABLE_LIMIT_EXCEEDED",
                f"Excel 工作表数量（{len(sheet_entries)}）超过上限（{config.max_xlsx_sheets}）。",
            )
        sheet_names = [name for name, _ in sheet_entries]
        entry_map = dict(sheet_entries)
        shared_strings = load_shared_strings(zf, deadline=deadline)
        date_styles = load_date_style_indices(zf)

        if sheet is not None and sheet.strip():
            target_name = sheet.strip()
            if target_name not in entry_map:
                raise ValueError(f"工作表 '{target_name}' 不存在，可用工作表：{sheet_names}。")
        else:
            target_name = sheet_names[0]
            for candidate in sheet_names:
                probe = iter_xlsx_sheet_rows(
                    zf,
                    entry_map[candidate],
                    shared_strings=shared_strings,
                    date_styles=date_styles,
                    date1904=date1904,
                )
                first = next(probe, None)
                if first is not None and any(c is not None and str(c).strip() != "" for c in first):
                    target_name = candidate
                    break

        iterator = iter_xlsx_sheet_rows(
            zf,
            entry_map[target_name],
            shared_strings=shared_strings,
            date_styles=date_styles,
            date1904=date1904,
        )
        raw_header = next(iterator, None)
        if raw_header is None:
            raise ValueError(f"Excel 工作表 '{target_name}' 为空，无法建表查询。")
        dedup_headers = deduplicate_headers(
            [
                str(c).strip() if c is not None and str(c).strip() else f"col_{i}"
                for i, c in enumerate(raw_header)
            ]
        )
        if len(dedup_headers) > config.max_table_cols:
            raise AttachmentValidationError(
                "TABLE_LIMIT_EXCEEDED",
                f"工作表 '{target_name}' 列数（{len(dedup_headers)}）超过上限（{config.max_table_cols} 列）。",
            )

        rows: list[list[Any]] = []
        for idx, row in enumerate(iterator, start=1):
            if idx % 2000 == 0 and time.monotonic() > deadline:
                raise AttachmentValidationError(
                    "TABLE_PARSE_TIMEOUT",
                    f"Excel 解析超过超时上限（{config.parse_timeout_seconds:g} 秒）。",
                )
            if row is None or not any(c is not None and str(c).strip() != "" for c in row):
                continue
            if len(rows) >= config.max_table_rows:
                raise AttachmentValidationError(
                    "TABLE_LIMIT_EXCEEDED",
                    f"工作表 '{target_name}' 数据行数超过上限（{config.max_table_rows:,} 行）。",
                )
            padded = list(row[: len(dedup_headers)]) + [None] * max(0, len(dedup_headers) - len(row))
            rows.append(padded)

        schema = infer_columns_schema(dedup_headers, rows[:500])
        return target_name, sheet_names, dedup_headers, schema, rows


def load_xlsx_sheet_data(
    path: Path,
    *,
    sheet: str | None = None,
    config: FilesConfig,
) -> tuple[str, list[str], list[str], list[dict[str, str]], list[list[Any]]]:
    """安全读取指定 Excel Sheet（优先流式 iterparse，非标准 XML 回退 openpyxl）。"""
    raw_bytes = path.read_bytes()
    validate_zip_archive(
        raw_bytes,
        required_entry="xl/workbook.xml",
        max_entries=config.max_zip_entries,
        max_uncompressed_bytes=config.max_zip_uncompressed_bytes,
        max_compression_ratio=config.max_zip_compression_ratio,
        label=".xlsx",
    )
    deadline = time.monotonic() + config.parse_timeout_seconds
    try:
        return _load_xlsx_sheet_stream(raw_bytes, sheet=sheet, config=config, deadline=deadline)
    except XlsxSecurityError as exc:
        raise AttachmentValidationError("ZIP_BOMB_REJECTED", str(exc)) from exc
    except TimeoutError as exc:
        raise AttachmentValidationError(
            "TABLE_PARSE_TIMEOUT",
            f"Excel 解析超过超时上限（{config.parse_timeout_seconds:g} 秒）。",
        ) from exc
    except XlsxStreamFallbackError:
        pass

    try:
        openpyxl = importlib.import_module("openpyxl")
    except ModuleNotFoundError as exc:
        raise ModuleNotFoundError(
            "解析 .xlsx 表格需要可选依赖 `openpyxl`，请执行 `uv sync --extra files`。",
            name="openpyxl",
        ) from exc

    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    try:
        sheet_names = list(wb.sheetnames)
        if not sheet_names:
            raise ValueError("Excel 工作簿不包含任何工作表。")
        if len(sheet_names) > config.max_xlsx_sheets:
            raise AttachmentValidationError(
                "TABLE_LIMIT_EXCEEDED",
                f"Excel 工作表数量（{len(sheet_names)}）超过上限（{config.max_xlsx_sheets}）。",
            )

        if sheet is not None and sheet.strip():
            target_name = sheet.strip()
            if target_name not in sheet_names:
                raise ValueError(
                    f"工作表 '{target_name}' 不存在，可用工作表：{sheet_names}。"
                )
        else:
            # 未指定 sheet 时优先选择首个非空表，避免静默读到空白封面页
            target_name = sheet_names[0]
            for candidate in sheet_names:
                ws_probe = wb[candidate]
                first = next(ws_probe.iter_rows(values_only=True), None)
                if first is not None and any(c is not None and str(c).strip() != "" for c in first):
                    target_name = candidate
                    break

        ws = wb[target_name]
        iterator = ws.iter_rows(values_only=True)
        raw_header = next(iterator, None)
        if raw_header is None:
            raise ValueError(f"Excel 工作表 '{target_name}' 为空，无法建表查询。")
        dedup_headers = deduplicate_headers(
            [
                str(c).strip() if c is not None and str(c).strip() else f"col_{i}"
                for i, c in enumerate(raw_header)
            ]
        )

        if len(dedup_headers) > config.max_table_cols:
            raise AttachmentValidationError(
                "TABLE_LIMIT_EXCEEDED",
                f"工作表 '{target_name}' 列数（{len(dedup_headers)}）超过上限（{config.max_table_cols} 列）。",
            )

        rows: list[list[Any]] = []
        for idx, row in enumerate(iterator, start=1):
            if idx % 2000 == 0 and time.monotonic() > deadline:
                raise AttachmentValidationError(
                    "TABLE_PARSE_TIMEOUT",
                    f"Excel 解析超过超时上限（{config.parse_timeout_seconds:g} 秒）。",
                )
            if row is None or not any(c is not None and str(c).strip() != "" for c in row):
                continue
            if len(rows) >= config.max_table_rows:
                raise AttachmentValidationError(
                    "TABLE_LIMIT_EXCEEDED",
                    f"工作表 '{target_name}' 数据行数超过上限（{config.max_table_rows:,} 行）。",
                )
            padded = list(row[: len(dedup_headers)]) + [None] * max(0, len(dedup_headers) - len(row))
            rows.append(padded)

        schema = infer_columns_schema(dedup_headers, rows[:500])
        return target_name, sheet_names, dedup_headers, schema, rows
    finally:
        wb.close()


def _lock_duckdb_security(conn: Any, *, timeout_ms: int) -> None:
    """在数据表导入完成后、自由 SQL 执行前下发 DuckDB 安全锁与执行超时。"""
    conn.execute(f"SET max_execution_time = {int(timeout_ms)}")
    conn.execute("SET enable_external_access = false")
    conn.execute("SET disabled_filesystems = 'LocalFileSystem'")
    conn.execute("SET allow_community_extensions = false")
    conn.execute("SET allow_unsigned_extensions = false")
    conn.execute("SET autoinstall_known_extensions = false")
    conn.execute("SET autoload_known_extensions = false")
    conn.execute("SET lock_configuration = true")


def _harden_duckdb_before_query(
    conn: Any,
    *,
    config: FilesConfig,
    tmp_dir: str,
    timeout_ms: int,
) -> None:
    """在执行任何自由 SQL 前下发 DuckDB 2.0.1 全部资源限制与安全锁。"""
    apply_duckdb_resource_limits(conn, config=config, tmp_dir=tmp_dir)
    _lock_duckdb_security(conn, timeout_ms=timeout_ms)


def _query_sources_with_duckdb(
    sources: Sequence[TableSource],
    sql: str,
    *,
    config: FilesConfig,
    effective_limit: int,
    cell_max_chars: int,
    max_response_chars: int,
    timeout_seconds: float,
) -> dict[str, Any]:
    duckdb = importlib.import_module("duckdb")
    start_t = time.perf_counter()
    resolved_sheet: str | None = None
    sheet_names: list[str] = []
    table_row_counts: dict[str, int] = {}
    table_schemas: dict[str, list[dict[str, str]]] = {}

    with tempfile.TemporaryDirectory(prefix="ops_duck_") as tmp_dir:
        conn = duckdb.connect(":memory:")
        timer: threading.Timer | None = None
        timed_out = threading.Event()
        try:
            apply_duckdb_resource_limits(conn, config=config, tmp_dir=tmp_dir)
            try:
                for idx, src in enumerate(sources):
                    s_name, s_list = _load_source_into_duckdb(
                        conn,
                        src.alias,
                        src.path,
                        sheet=src.sheet,
                        config=config,
                        tmp_dir=tmp_dir,
                        tmp_tag=f"tbl_{idx}",
                    )
                    if idx == 0:
                        resolved_sheet, sheet_names = s_name, s_list
            except Exception as exc:
                if _is_duckdb_oom_error(exc):
                    raise TableMemoryExceededError(
                        "表格数据加载触达 DuckDB 内存或临时空间上限，请筛选或拆分文件后重试。"
                    ) from exc
                raise

            total_rows = 0
            primary_columns: list[dict[str, str]] = []
            for idx, src in enumerate(sources):
                q_tbl = f'"{src.alias.replace(chr(34), chr(34) * 2)}"'
                cnt = int(conn.execute(f"SELECT COUNT(*) FROM {q_tbl}").fetchone()[0])
                desc_rows = conn.execute(f"DESCRIBE {q_tbl}").fetchall()
                cols = [{"name": str(r[0]), "type": str(r[1])} for r in desc_rows]
                table_row_counts[src.alias] = cnt
                table_schemas[src.alias] = cols
                total_rows += cnt
                if idx == 0:
                    primary_columns = cols

            timeout_ms = max(100, int(timeout_seconds * 1000))
            _lock_duckdb_security(conn, timeout_ms=timeout_ms)

            def _on_timeout() -> None:
                timed_out.set()
                with contextlib.suppress(Exception):
                    conn.interrupt()

            timer = threading.Timer(timeout_seconds, _on_timeout)
            timer.daemon = True
            timer.start()

            try:
                cursor = conn.execute(sql)
                columns = [str(col[0]) for col in (cursor.description or [])]
                fetched = cursor.fetchmany(effective_limit + 1)
            except Exception as exc:
                err_name = type(exc).__name__
                err_msg = str(exc)
                if _is_duckdb_oom_error(exc):
                    raise TableMemoryExceededError(
                        "只读 SQL 执行触达 DuckDB 内存或临时空间上限，请减少查询列、添加 WHERE 过滤条件或拆分文件后重试。"
                    ) from exc
                if (
                    timed_out.is_set()
                    or "Interrupt" in err_name
                    or "timeout" in err_msg.lower()
                    or "execution time" in err_msg.lower()
                ):
                    raise TableQueryTimeoutError(
                        f"只读 SQL 执行超过硬超时上限（{timeout_seconds:g} 秒），已被强制中断。"
                    ) from exc
                raise

            rows_out, truncated = _apply_row_and_budget_limits(
                columns,
                fetched,
                effective_limit=effective_limit,
                cell_max_chars=cell_max_chars,
                max_response_chars=max_response_chars,
            )
            elapsed_ms = round((time.perf_counter() - start_t) * 1000, 2)
            aliases = [s.alias for s in sources]
            result: dict[str, Any] = {
                "engine": "duckdb",
                "table_name": aliases[0] if len(aliases) == 1 else ", ".join(aliases),
                "sheet_name": resolved_sheet if len(aliases) == 1 else None,
                "sheet_names": sheet_names if len(aliases) == 1 else [],
                "total_table_rows": total_rows,
                "table_columns": primary_columns,
                "columns": columns,
                "row_count": len(rows_out),
                "limit_applied": effective_limit,
                "truncated": truncated,
                "duration_ms": elapsed_ms,
                "rows": rows_out,
                "sql_executed": sql,
            }
            if len(aliases) > 1:
                result["table_aliases"] = aliases
                result["table_row_counts"] = table_row_counts
                result["table_schemas"] = table_schemas
            return result
        finally:
            if timer is not None:
                timer.cancel()
            conn.close()


def _query_sources_with_sqlite_readonly(
    sources: Sequence[TableSource],
    sql: str,
    *,
    config: FilesConfig,
    effective_limit: int,
    cell_max_chars: int,
    max_response_chars: int,
    timeout_seconds: float,
) -> dict[str, Any]:
    start_t = time.perf_counter()
    resolved_sheet: str | None = None
    sheet_names: list[str] = []
    table_row_counts: dict[str, int] = {}
    table_schemas: dict[str, list[dict[str, str]]] = {}
    conn = sqlite3.connect(":memory:")
    try:
        for idx, src in enumerate(sources):
            s_name, s_list = _load_source_into_sqlite(
                conn,
                src.alias,
                src.path,
                sheet=src.sheet,
                config=config,
            )
            if idx == 0:
                resolved_sheet, sheet_names = s_name, s_list
        conn.commit()

        total_rows = 0
        primary_columns: list[dict[str, str]] = []
        for idx, src in enumerate(sources):
            q_tbl = f'"{src.alias.replace(chr(34), chr(34) * 2)}"'
            cnt = int(conn.execute(f"SELECT COUNT(*) FROM {q_tbl}").fetchone()[0])
            cols = [
                {"name": str(r[1]), "type": str(r[2] or "ANY")}
                for r in conn.execute(f"PRAGMA table_info({q_tbl})").fetchall()
            ]
            table_row_counts[src.alias] = cnt
            table_schemas[src.alias] = cols
            total_rows += cnt
            if idx == 0:
                primary_columns = cols

        allowed_actions = {
            sqlite3.SQLITE_SELECT,
            sqlite3.SQLITE_READ,
            sqlite3.SQLITE_FUNCTION,
        }

        def _readonly_authorizer(
            action_code: int,
            _arg1: str | None,
            _arg2: str | None,
            _db_name: str | None,
            _trigger_name: str | None,
        ) -> int:
            return sqlite3.SQLITE_OK if action_code in allowed_actions else sqlite3.SQLITE_DENY

        deadline = time.monotonic() + timeout_seconds

        def _progress_guard() -> int:
            return 1 if time.monotonic() > deadline else 0

        conn.set_authorizer(_readonly_authorizer)
        conn.set_progress_handler(_progress_guard, 1000)

        try:
            cursor = conn.execute(sql)
            columns = [str(col[0]) for col in (cursor.description or [])]
            fetched = cursor.fetchmany(effective_limit + 1)
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc).lower():
                raise TableQueryTimeoutError(
                    f"只读 SQL 执行超过硬超时上限（{timeout_seconds:g} 秒），已被强制中断。"
                ) from exc
            raise

        rows_out, truncated = _apply_row_and_budget_limits(
            columns,
            fetched,
            effective_limit=effective_limit,
            cell_max_chars=cell_max_chars,
            max_response_chars=max_response_chars,
        )
        elapsed_ms = round((time.perf_counter() - start_t) * 1000, 2)
        aliases = [s.alias for s in sources]
        result: dict[str, Any] = {
            "engine": "sqlite_readonly",
            "table_name": aliases[0] if len(aliases) == 1 else ", ".join(aliases),
            "sheet_name": resolved_sheet if len(aliases) == 1 else None,
            "sheet_names": sheet_names if len(aliases) == 1 else [],
            "total_table_rows": total_rows,
            "table_columns": primary_columns,
            "columns": columns,
            "row_count": len(rows_out),
            "limit_applied": effective_limit,
            "truncated": truncated,
            "duration_ms": elapsed_ms,
            "rows": rows_out,
            "sql_executed": sql,
        }
        if len(aliases) > 1:
            result["table_aliases"] = aliases
            result["table_row_counts"] = table_row_counts
            result["table_schemas"] = table_schemas
        return result
    finally:
        conn.close()


def execute_readonly_multi_table_query(
    sources: Sequence[TableSource],
    sql: str,
    *,
    config: FilesConfig | None = None,
    max_rows: int = 50,
    hard_max_rows: int = 200,
    cell_max_chars: int = 300,
    max_response_chars: int = 12000,
    timeout_seconds: float | None = None,
    prefer_duckdb: bool = True,
) -> dict[str, Any]:
    """对多张受控表格执行只读 JOIN SQL（仅放行显式挂载的表别名 + 查询内 CTE）。"""
    effective_cfg = config or FilesConfig.from_env()
    if not sources:
        raise ValueError("至少需要挂载一张数据表。")
    if len(sources) > effective_cfg.max_join_tables:
        raise AttachmentValidationError(
            "TABLE_LIMIT_EXCEEDED",
            f"单次多表查询最多挂载 {effective_cfg.max_join_tables} 张表，当前为 {len(sources)} 张。",
        )

    normalized: list[TableSource] = []
    seen_aliases: set[str] = set()
    for src in sources:
        clean_alias = _validate_table_alias(src.alias)
        if clean_alias in seen_aliases:
            raise ReadOnlySQLViolationError(f"表别名 '{clean_alias}' 重复，请为每张表指定唯一别名。")
        seen_aliases.add(clean_alias)
        normalized.append(TableSource(alias=clean_alias, path=src.path, sheet=src.sheet))

    effective_limit = max(1, min(int(max_rows), int(hard_max_rows)))
    effective_timeout = max(
        0.1,
        min(
            float(effective_cfg.query_timeout_seconds if timeout_seconds is None else timeout_seconds),
            15.0,
        ),
    )

    use_duckdb = False
    if prefer_duckdb:
        try:
            importlib.import_module("duckdb")
        except ModuleNotFoundError:
            use_duckdb = False
        else:
            use_duckdb = True

    output_dialect = "duckdb" if use_duckdb else "sqlite"
    validated_sql = validate_readonly_sql(
        sql,
        allowed_tables=frozenset(seen_aliases),
        output_dialect=output_dialect,
    )

    with table_concurrency_slot(
        effective_cfg.max_concurrent_queries,
        effective_cfg.concurrency_wait_seconds,
    ):
        if use_duckdb:
            return _query_sources_with_duckdb(
                normalized,
                validated_sql,
                config=effective_cfg,
                effective_limit=effective_limit,
                cell_max_chars=cell_max_chars,
                max_response_chars=max_response_chars,
                timeout_seconds=effective_timeout,
            )
        return _query_sources_with_sqlite_readonly(
            normalized,
            validated_sql,
            config=effective_cfg,
            effective_limit=effective_limit,
            cell_max_chars=cell_max_chars,
            max_response_chars=max_response_chars,
            timeout_seconds=effective_timeout,
        )


def execute_readonly_table_query(
    path: Path,
    sql: str,
    *,
    sheet: str | None = None,
    config: FilesConfig | None = None,
    max_rows: int = 50,
    hard_max_rows: int = 200,
    cell_max_chars: int = 300,
    max_response_chars: int = 12000,
    timeout_seconds: float | None = None,
    prefer_duckdb: bool = True,
) -> dict[str, Any]:
    """对单个表格文件执行受限只读 SQL（逻辑表名固定为 data）。"""
    return execute_readonly_multi_table_query(
        [TableSource(alias="data", path=path, sheet=sheet)],
        sql,
        config=config,
        max_rows=max_rows,
        hard_max_rows=hard_max_rows,
        cell_max_chars=cell_max_chars,
        max_response_chars=max_response_chars,
        timeout_seconds=timeout_seconds,
        prefer_duckdb=prefer_duckdb,
    )
