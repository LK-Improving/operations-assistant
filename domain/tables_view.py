from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field

from core.context import AgentState

_MAX_PREVIEW_TABLES_PER_TURN = 3
_MAX_PREVIEW_ROWS_PER_TABLE = 50


class TablePreviewItem(BaseModel):
    """单轮 query_table 回执的结构化表格预览项（供前端 DataTableBlock 渲染）。"""

    attachment_id: str
    filename: str
    sheet_name: str | None = None
    engine: str = "duckdb"
    sql_executed: str = ""
    total_table_rows: int = 0
    columns: list[str] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    duration_ms: float = 0.0
    rows: list[dict[str, Any]] = Field(default_factory=list)


class TablePreviewView(BaseModel):
    """单轮作用域表格预览集合。"""

    tables: list[TablePreviewItem] = Field(default_factory=list)


def project_turn_tables(
    state: AgentState,
    *,
    run_id: str | None = None,
) -> TablePreviewView:
    """严格仅扫描最后一条 user 消息之后的本轮 query_table 成功回执，杜绝跨轮表格串台。"""
    del run_id  # 作用域由调用方 SSE 信封与本轮消息切片双重绑定
    start = -1
    for idx, msg in enumerate(state.messages):
        if msg.get("role") == "user":
            start = idx
    if start < 0:
        return TablePreviewView()

    items: list[TablePreviewItem] = []
    for msg in state.messages[start + 1 :]:
        if msg.get("role") != "tool" or msg.get("name") not in {"query_table", "query_business_db"}:
            continue
        raw = msg.get("content")
        if not isinstance(raw, str):
            continue
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict) or not payload.get("ok"):
            continue
        att_id = str(payload.get("attachment_id") or "").strip()
        filename = str(payload.get("filename") or "").strip()
        if not att_id:
            continue
        raw_rows = payload.get("rows")
        rows = [r for r in raw_rows if isinstance(r, dict)] if isinstance(raw_rows, list) else []
        truncated = bool(payload.get("truncated"))
        if len(rows) > _MAX_PREVIEW_ROWS_PER_TABLE:
            rows = rows[:_MAX_PREVIEW_ROWS_PER_TABLE]
            truncated = True
        raw_cols = payload.get("columns")
        columns = [str(c) for c in raw_cols] if isinstance(raw_cols, list) else []
        sheet = payload.get("sheet_name")
        items.append(
            TablePreviewItem(
                attachment_id=att_id,
                filename=filename or att_id,
                sheet_name=str(sheet) if isinstance(sheet, str) and sheet else None,
                engine=str(payload.get("engine") or "duckdb"),
                sql_executed=str(payload.get("sql_executed") or ""),
                total_table_rows=int(payload.get("total_table_rows") or 0),
                columns=columns,
                row_count=len(rows),
                truncated=truncated,
                duration_ms=float(payload.get("duration_ms") or 0.0),
                rows=rows,
            )
        )

    if len(items) > _MAX_PREVIEW_TABLES_PER_TURN:
        items = items[-_MAX_PREVIEW_TABLES_PER_TURN:]
    return TablePreviewView(tables=items)
