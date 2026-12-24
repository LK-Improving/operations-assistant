from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field

from core.context import RuntimeContext
from core.registry import ToolRegistry
from extensions.files.storage import (
    FileStore,
    TableBusyError,
    inspect_xlsx_metadata,
    table_concurrency_slot,
)
from extensions.files.table_query import (
    ReadOnlySQLViolationError,
    TableMemoryExceededError,
    TableQueryTimeoutError,
    TableSource,
    execute_readonly_multi_table_query,
    execute_readonly_table_query,
)


def _extract_document_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        try:
            pypdf = importlib.import_module("pypdf")
        except ModuleNotFoundError as exc:
            raise ModuleNotFoundError(
                "解析 PDF 需要可选依赖 `pypdf`，请执行 `uv sync --extra files`。",
                name="pypdf",
            ) from exc
        reader = pypdf.PdfReader(str(path))
        return "\n".join((page.extract_text() or "") for page in reader.pages)

    if ext == ".docx":
        try:
            docx = importlib.import_module("docx")
        except ModuleNotFoundError as exc:
            raise ModuleNotFoundError(
                "解析 DOCX 需要可选依赖 `python-docx`，请执行 `uv sync --extra files`。",
                name="docx",
            ) from exc
        document = docx.Document(str(path))
        return "\n".join(p.text for p in document.paragraphs if p.text)

    return path.read_text(encoding="utf-8", errors="replace")


def register_file_tools(registry: ToolRegistry, store: FileStore) -> list[str]:
    """将文件/表格/图片引用工具注册到 ToolRegistry，均自动隐藏 ctx 并受双重 RBAC 保护。"""
    registered: list[str] = []

    @registry.register_tool(
        name="list_attachments",
        description="列出当前租户下有权访问的附件引用清单（仅返回 AttachmentRef，不含文件字节或 Base64）。",
        roles=["guest", "user", "admin"],
        tags=["files", "read"],
    )
    def list_attachments(
        ctx: RuntimeContext,
        session_id: Annotated[
            str | None,
            Field(description="可选按会话 ID 过滤附件；不传则列出当前身份全部可访问附件"),
        ] = None,
    ) -> dict[str, Any]:
        refs = store.list_refs(ctx, session_id=session_id)
        return {
            "count": len(refs),
            "attachments": [r.to_state_dict() for r in refs],
        }

    registered.append("list_attachments")

    @registry.register_tool(
        name="inspect_image",
        description="查看图片附件的 AttachmentRef 引用元信息（宽高/大小/MIME），严禁返回或注入 Base64 到 State。",
        roles=["guest", "user", "admin"],
        tags=["files", "image", "read"],
    )
    def inspect_image(
        ctx: RuntimeContext,
        attachment_id: Annotated[str, Field(description="图片附件 ID，例如 att_0123456789ab")],
    ) -> dict[str, Any]:
        ref, _ = store.resolve_blob(attachment_id, ctx)
        if ref.kind != "image":
            return {
                "ok": False,
                "error": f"附件 '{attachment_id}' 类型为 '{ref.kind}'，不是图片附件。",
            }
        return {
            "ok": True,
            "attachment_ref": ref.to_state_dict(),
            "base64_omitted": True,
            "note": "遵循架构约束，图片仅以 AttachmentRef 引用形态流转，未将 Base64 写入 State。",
        }

    registered.append("inspect_image")

    @registry.register_tool(
        name="inspect_table",
        description=(
            "查看用户已上传 CSV/TSV/Excel/Parquet 表格附件的精简结构摘要"
            "（全部 Sheet 清单、列名、推断类型、总行数与前 5 行预览；严禁混用于系统 PostgreSQL 日报）。"
        ),
        roles=["user", "admin"],
        tags=["files", "table", "read"],
    )
    async def inspect_table(
        ctx: RuntimeContext,
        attachment_id: Annotated[str, Field(description="表格附件 ID，例如 att_0123456789ab")],
        sheet: Annotated[
            str | None,
            Field(description="可选指定 Excel 工作表名，不传时返回全部 Sheet 清单与各自结构"),
        ] = None,
    ) -> dict[str, Any]:
        try:
            ref, blob_path = store.resolve_blob(attachment_id, ctx)
        except FileNotFoundError as exc:
            return {"ok": False, "error_code": "ATTACHMENT_NOT_FOUND", "error": str(exc)}
        except PermissionError as exc:
            return {"ok": False, "error_code": "ATTACHMENT_FORBIDDEN", "error": str(exc)}

        if ref.kind != "table":
            return {
                "ok": False,
                "error_code": "NOT_A_TABLE",
                "error": f"附件 '{attachment_id}' 类型为 '{ref.kind}'，仅表格附件支持 inspect_table。",
            }

        def _format_xlsx_meta(meta: dict[str, Any]) -> dict[str, Any]:
            if sheet and sheet.strip():
                target = sheet.strip()
                sheets = meta.get("sheets", [])
                matched = next((s for s in sheets if s.get("name") == target), None)
                if matched is None:
                    return {
                        "ok": False,
                        "error_code": "SHEET_NOT_FOUND",
                        "error": f"工作表 '{target}' 不存在，可用工作表：{meta.get('sheet_names', [])}",
                    }
                return {
                    "ok": True,
                    "attachment_id": ref.attachment_id,
                    "filename": ref.filename,
                    "format": "xlsx",
                    "sheet_names": meta.get("sheet_names", []),
                    "selected_sheet": matched,
                }
            return {
                "ok": True,
                "attachment_id": ref.attachment_id,
                "filename": ref.filename,
                **meta,
            }

        def _inspect() -> dict[str, Any]:
            if blob_path.suffix.lower() == ".xlsx":
                cached_sheets = ref.metadata.get("sheets")
                has_full_schema = isinstance(cached_sheets, list) and bool(cached_sheets) and all(
                    isinstance(s, dict) and isinstance(s.get("columns_schema"), list)
                    for s in cached_sheets
                )
                if has_full_schema:
                    return _format_xlsx_meta(ref.metadata)
                with table_concurrency_slot(
                    store.config.max_concurrent_queries,
                    store.config.concurrency_wait_seconds,
                ):
                    meta = inspect_xlsx_metadata(blob_path.read_bytes(), store.config)
                return _format_xlsx_meta(meta)
            return {
                "ok": True,
                "attachment_id": ref.attachment_id,
                "filename": ref.filename,
                **ref.metadata,
            }

        try:
            return await asyncio.to_thread(_inspect)
        except TableBusyError as exc:
            return {"ok": False, "error_code": "TABLE_BUSY", "error": str(exc)}

    registered.append("inspect_table")

    @registry.register_tool(
        name="read_document",
        description="分页读取文本/Markdown/PDF/DOCX 文档内容（受字符上限保护，防止长文档撑爆上下文）。",
        roles=["user", "admin"],
        tags=["files", "document", "read"],
    )
    def read_document(
        ctx: RuntimeContext,
        attachment_id: Annotated[str, Field(description="文档附件 ID，例如 att_0123456789ab")],
        offset: Annotated[int, Field(ge=0, description="起始字符偏移量，用于分页继续阅读")] = 0,
        max_chars: Annotated[
            int,
            Field(ge=100, le=12000, description="单次最多返回字符数（默认 4000，硬上限 12000）"),
        ] = 4000,
    ) -> dict[str, Any]:
        ref, blob_path = store.resolve_blob(attachment_id, ctx)
        if ref.kind not in {"document", "text"}:
            return {
                "ok": False,
                "error": (
                    f"附件 '{attachment_id}' 类型为 '{ref.kind}'，"
                    "表格请使用 query_table，图片请使用 inspect_image。"
                ),
            }
        full_text = _extract_document_text(blob_path)
        total = len(full_text)
        slice_end = min(total, offset + max_chars)
        return {
            "ok": True,
            "attachment_id": ref.attachment_id,
            "filename": ref.filename,
            "offset": offset,
            "returned_chars": max(0, slice_end - offset),
            "total_chars": total,
            "truncated": slice_end < total,
            "content": full_text[offset:slice_end],
        }

    registered.append("read_document")

    @registry.register_tool(
        name="query_table",
        description=(
            "使用受限只读 DuckDB SQL 查询用户已上传的 CSV/TSV/Parquet/Excel 附件"
            "（注意：不同于查询系统固定日报的工具，也不同于规则检索工具）。"
            "单表模式传 attachment_id，逻辑表名固定为 data；"
            '多表 JOIN 模式传 tables=[{"alias":"orders","attachment_id":"att_..."}, ...]（可为每个表指定可选 sheet），'
            "SQL 中直接引用各表 alias 进行 JOIN / LEFT JOIN / CTE / 窗口函数查询。"
            "多表 JOIN 注意防 1:N 扇出重复汇总（如 orders 关联 order_items 或 refunds 时先按 order_id 预聚合）。"
            "比例/转化率计算分母必须使用 NULLIF(denominator, 0) 防止除零报错。"
            "仅允许单条 SELECT/WITH 查询（经 AST 白名单校验、关闭外部访问并限制超时与返回行数/字节）。"
        ),
        roles=["user", "admin"],
        tags=["files", "table", "sql", "read"],
    )
    async def query_table(
        ctx: RuntimeContext,
        attachment_id: Annotated[
            str | None,
            Field(description="单表模式必填：表格附件 ID，例如 att_0123456789ab；多表 JOIN 请改传 tables"),
        ] = None,
        sql: Annotated[
            str,
            Field(
                description=(
                    "单条只读 SQL（仅限 SELECT/WITH）。单表模式表名为 data；"
                    "多表模式使用 tables 中声明的 alias（例如 SELECT o.channel, SUM(o.paid_amount) FROM orders o JOIN users u ON o.user_id = u.user_id GROUP BY o.channel）。"
                )
            ),
        ] = "SELECT * FROM data LIMIT 20",
        sheet: Annotated[
            str | None,
            Field(description="可选单表 Excel (.xlsx) 工作表名称"),
        ] = None,
        tables: Annotated[
            list[dict[str, str]] | None,
            Field(
                description=(
                    "可选多表 JOIN 挂载清单：每项含 alias（英文表别名）、attachment_id（附件 ID）与可选 sheet。"
                    "传入 tables 时忽略顶层 attachment_id。"
                )
            ),
        ] = None,
        max_rows: Annotated[
            int,
            Field(ge=1, description="最大返回行数（超过系统硬上限会自动截断）"),
        ] = store.config.table_max_rows,
    ) -> dict[str, Any]:
        if tables:
            resolved_sources: list[TableSource] = []
            resolved_refs: list[Any] = []
            aliases: list[str] = []
            for entry in tables:
                if not isinstance(entry, dict):
                    return {
                        "ok": False,
                        "error_code": "INVALID_TABLE_SPEC",
                        "error": "tables 元素必须为包含 alias 与 attachment_id 的对象。",
                    }
                aid = str(entry.get("attachment_id") or "").strip()
                alias = str(entry.get("alias") or "").strip()
                t_sheet = str(entry.get("sheet") or "").strip() or None
                if not aid or not alias:
                    return {
                        "ok": False,
                        "error_code": "INVALID_TABLE_SPEC",
                        "error": "tables 每项必须包含非空的 alias 与 attachment_id。",
                    }
                try:
                    ref_i, blob_path_i = store.resolve_blob(aid, ctx)
                except FileNotFoundError as exc:
                    return {"ok": False, "error_code": "ATTACHMENT_NOT_FOUND", "error": str(exc)}
                except PermissionError as exc:
                    return {"ok": False, "error_code": "ATTACHMENT_FORBIDDEN", "error": str(exc)}
                if ref_i.kind != "table":
                    return {
                        "ok": False,
                        "error_code": "NOT_A_TABLE",
                        "error": f"附件 '{aid}' 类型为 '{ref_i.kind}'，仅表格附件支持 query_table。",
                    }
                resolved_sources.append(TableSource(alias=alias, path=blob_path_i, sheet=t_sheet))
                resolved_refs.append(ref_i)
                aliases.append(alias.lower())

            try:
                result = await asyncio.to_thread(
                    execute_readonly_multi_table_query,
                    resolved_sources,
                    sql,
                    config=store.config,
                    max_rows=max_rows,
                    hard_max_rows=store.config.table_hard_max_rows,
                    cell_max_chars=store.config.cell_max_chars,
                    max_response_chars=store.config.max_response_chars,
                    timeout_seconds=store.config.query_timeout_seconds,
                )
            except ReadOnlySQLViolationError as exc:
                return {"ok": False, "error_code": "SQL_SECURITY_VIOLATION", "error": str(exc)}
            except TableBusyError as exc:
                return {"ok": False, "error_code": "TABLE_BUSY", "error": str(exc)}
            except TableMemoryExceededError as exc:
                return {"ok": False, "error_code": "TABLE_MEMORY_EXCEEDED", "error": str(exc)}
            except TableQueryTimeoutError as exc:
                return {"ok": False, "error_code": "TABLE_QUERY_TIMEOUT", "error": str(exc)}
            except Exception as exc:
                return {"ok": False, "error_code": "TABLE_QUERY_ERROR", "error": str(exc)}

            return {
                "ok": True,
                "attachment_id": resolved_refs[0].attachment_id,
                "filename": f"多表关联 ({', '.join(aliases)})",
                **result,
            }

        cleaned_aid = (attachment_id or "").strip()
        if not cleaned_aid:
            return {
                "ok": False,
                "error_code": "MISSING_ATTACHMENT_ID",
                "error": "请提供 attachment_id（单表）或 tables（多表 JOIN）。",
            }
        try:
            ref, blob_path = store.resolve_blob(cleaned_aid, ctx)
        except FileNotFoundError as exc:
            return {"ok": False, "error_code": "ATTACHMENT_NOT_FOUND", "error": str(exc)}
        except PermissionError as exc:
            return {"ok": False, "error_code": "ATTACHMENT_FORBIDDEN", "error": str(exc)}

        if ref.kind != "table":
            return {
                "ok": False,
                "error_code": "NOT_A_TABLE",
                "error": f"附件 '{cleaned_aid}' 类型为 '{ref.kind}'，仅表格附件支持 query_table。",
            }

        try:
            result = await asyncio.to_thread(
                execute_readonly_table_query,
                blob_path,
                sql,
                sheet=sheet,
                config=store.config,
                max_rows=max_rows,
                hard_max_rows=store.config.table_hard_max_rows,
                cell_max_chars=store.config.cell_max_chars,
                max_response_chars=store.config.max_response_chars,
                timeout_seconds=store.config.query_timeout_seconds,
            )
        except ReadOnlySQLViolationError as exc:
            return {"ok": False, "error_code": "SQL_SECURITY_VIOLATION", "error": str(exc)}
        except TableBusyError as exc:
            return {"ok": False, "error_code": "TABLE_BUSY", "error": str(exc)}
        except TableMemoryExceededError as exc:
            return {"ok": False, "error_code": "TABLE_MEMORY_EXCEEDED", "error": str(exc)}
        except TableQueryTimeoutError as exc:
            return {"ok": False, "error_code": "TABLE_QUERY_TIMEOUT", "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error_code": "TABLE_QUERY_ERROR", "error": str(exc)}

        return {
            "ok": True,
            "attachment_id": ref.attachment_id,
            "filename": ref.filename,
            **result,
        }

    registered.append("query_table")
    return registered
