from __future__ import annotations

import base64
import contextlib
import csv
import hashlib
import importlib
import io
import json
import logging
import mimetypes
import os
import re
import struct
import tempfile
import threading
import time
import uuid
import zipfile
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path
from typing import Any

from core.context import RuntimeContext
from extensions.files.models import AttachmentKind, AttachmentRef, FilesConfig
from extensions.files.xlsx_stream import (
    XlsxSecurityError,
    XlsxStreamFallbackError,
    iter_xlsx_sheet_rows,
    load_date_style_indices,
    load_shared_strings,
    read_xlsx_manifest,
)

logger = logging.getLogger("agent.extensions.files")

_ATTACHMENT_ID_RE = re.compile(r"^att_[a-f0-9]{12}$")
TABLE_ALIAS_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,47}$")


def normalize_table_alias(raw: str | None, fallback: str = "table_1") -> str:
    """将用户输入的表别名规范化为安全 SQL 标识符（仅允许字母/数字/下划线，不以数字开头）。"""
    candidate = (raw or "").strip()
    if candidate:
        if not TABLE_ALIAS_RE.match(candidate):
            raise AttachmentValidationError(
                "INVALID_TABLE_ALIAS",
                f"表别名 '{candidate}' 不合法：仅允许英文字母、数字与下划线，且须以字母或下划线开头（最多 48 位）。",
            )
        return candidate.lower()
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", Path(fallback).stem).strip("_").lower()
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"t_{cleaned}" if cleaned else "table_1"
    return cleaned[:48]

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
_TABLE_EXTS = {".csv", ".tsv", ".parquet", ".xlsx"}
_UNSUPPORTED_LEGACY_EXTS = {".xls"}
_DOC_EXTS = {".pdf", ".docx"}
_TEXT_EXTS = {".txt", ".md", ".markdown", ".json", ".jsonl", ".yaml", ".yml", ".log", ".xml"}
_ALLOWED_EXTS = _IMAGE_EXTS | _TABLE_EXTS | _DOC_EXTS | _TEXT_EXTS

_ZIP_MAGIC = b"PK\x03\x04"
_PDF_MAGIC = b"%PDF-"
_PARQUET_MAGIC = b"PAR1"
_MAX_SCHEMA_METADATA_CHARS = 4000


class AttachmentValidationError(ValueError):
    """附件格式、魔数或同步处理上限校验失败（映射到 HTTP 422）。"""

    def __init__(self, code: str, message: str, *, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class TableBusyError(AttachmentValidationError):
    """表格解析/查询并发达到上限且排队超时（映射到 HTTP 503）。"""

    def __init__(self, message: str) -> None:
        super().__init__("TABLE_BUSY", message, status_code=503)


_CONCURRENCY_LOCK = threading.Lock()
_CONCURRENCY_SEMAPHORES: dict[int, threading.BoundedSemaphore] = {}


@contextlib.contextmanager
def table_concurrency_slot(max_concurrent: int, wait_seconds: float) -> Iterator[None]:
    """全局有界信号量，防止多并发 Excel 解析 / DuckDB 查表叠加打爆内存。"""
    limit = max(1, int(max_concurrent))
    with _CONCURRENCY_LOCK:
        sem = _CONCURRENCY_SEMAPHORES.get(limit)
        if sem is None:
            sem = threading.BoundedSemaphore(limit)
            _CONCURRENCY_SEMAPHORES[limit] = sem
    acquired = sem.acquire(timeout=max(0.05, float(wait_seconds)))
    if not acquired:
        raise TableBusyError(
            f"当前表格解析/查询任务已达并发上限（{limit}），排队超过 {wait_seconds:g} 秒，请稍后重试。"
        )
    try:
        yield
    finally:
        sem.release()


def apply_duckdb_resource_limits(conn: Any, *, config: FilesConfig, tmp_dir: str) -> None:
    """在建表/导入之前先下发 DuckDB 内存、临时盘与线程上限（安全锁仍留待导入完成后执行）。"""
    escaped_tmp = tmp_dir.replace("'", "''")
    conn.execute(f"SET temp_directory = '{escaped_tmp}'")
    conn.execute(f"SET max_temp_directory_size = '{config.duckdb_max_temp_size}'")
    conn.execute(f"SET memory_limit = '{config.duckdb_memory_limit}'")
    conn.execute(f"SET operator_memory_limit = '{config.duckdb_operator_memory_limit}'")
    conn.execute(f"SET threads = {int(config.duckdb_threads)}")


def deduplicate_headers(headers: list[str]) -> list[str]:
    dedup: list[str] = []
    seen: dict[str, int] = {}
    for h in headers:
        if h in seen:
            seen[h] += 1
            dedup.append(f"{h}_{seen[h]}")
        else:
            seen[h] = 1
            dedup.append(h)
    return dedup


def format_cell_for_csv(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, datetime):
        return val.isoformat(sep=" ")
    if isinstance(val, date):
        return val.isoformat()
    return str(val)


def parquet_cache_filename(attachment_id: str, sheet_index: int) -> str:
    return f"{attachment_id}.s{sheet_index}.parquet"


def _remove_parquet_sidecars(base_dir: Path, attachment_id: str) -> None:
    if not _ATTACHMENT_ID_RE.match(attachment_id):
        return
    base_resolved = base_dir.resolve()
    if not base_resolved.exists():
        return
    for sidecar in base_resolved.glob(f"{attachment_id}.s*.parquet*"):
        if sidecar.is_symlink():
            continue
        with contextlib.suppress(OSError):
            if sidecar.resolve().is_relative_to(base_resolved):
                sidecar.unlink()


def _sanitize_filename(raw_name: str) -> str:
    base = Path(raw_name.replace("\\", "/")).name.strip()
    cleaned = re.sub(r"[^\w.\-()\u4e00-\u9fff ]+", "_", base).strip(" .")
    return cleaned or "unnamed_file"


def _classify_kind(filename: str, content_type: str) -> AttachmentKind:
    ext = Path(filename).suffix.lower()
    ct = content_type.lower()
    if ext in _IMAGE_EXTS or (ct.startswith("image/") and ext not in _TABLE_EXTS):
        return "image"
    if ext in _TABLE_EXTS:
        return "table"
    if ext in _DOC_EXTS:
        return "document"
    if ext in _TEXT_EXTS:
        return "text"
    return "binary"


def _sniff_image_dimensions(data: bytes) -> dict[str, int]:
    """纯标准库解析常见图片头部宽高（PNG/GIF/JPEG/WEBP），零 Pillow 依赖且绝不生成 Base64。"""
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        return {"width": int(width), "height": int(height)}

    if len(data) >= 10 and data[:6] in (b"GIF87a", b"GIF89a"):
        width, height = struct.unpack("<HH", data[6:10])
        return {"width": int(width), "height": int(height)}

    if len(data) >= 4 and data[:2] == b"\xff\xd8":
        idx = 2
        while idx + 9 < len(data):
            if data[idx] != 0xFF:
                idx += 1
                continue
            marker = data[idx + 1]
            idx += 2
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if idx + 2 > len(data):
                break
            seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
            if seg_len < 2 or idx + seg_len > len(data):
                break
            if marker in (0xC0, 0xC1, 0xC2) and seg_len >= 7:
                height, width = struct.unpack(">HH", data[idx + 3 : idx + 7])
                return {"width": int(width), "height": int(height)}
            idx += seg_len

    if len(data) >= 30 and data[:4] == b"RIFF" and data[8:12] == b"WEBP" and data[12:16] == b"VP8X":
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        return {"width": width, "height": height}

    return {}


def decode_table_text(data: bytes) -> str:
    """安全解码 CSV/TSV 文本（拒绝包含 NUL 字节的二进制伪装文件，支持 UTF-8-SIG 与 GB18030）。"""
    if b"\x00" in data[:4096]:
        raise AttachmentValidationError(
            "INVALID_FILE_MAGIC",
            "检测到二进制空字节，拒绝按文本表格解析。",
        )
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise AttachmentValidationError(
        "INVALID_ENCODING",
        "表格文件编码不支持，请保存为 UTF-8 或 GB18030/GBK 格式。",
    )


def validate_zip_archive(
    data: bytes,
    *,
    required_entry: str,
    max_entries: int,
    max_uncompressed_bytes: int,
    max_compression_ratio: int,
    label: str,
) -> None:
    """预检 OOXML (.xlsx/.docx) 魔数、必要条目与 ZIP 炸弹风险。"""
    if not data.startswith(_ZIP_MAGIC):
        raise AttachmentValidationError(
            "INVALID_FILE_MAGIC",
            f"文件魔数不合法，并非有效的 {label} 文件。",
        )
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile as exc:
        raise AttachmentValidationError(
            "INVALID_FILE_MAGIC",
            f"{label} ZIP 结构已损坏或格式非法。",
        ) from exc

    if len(infos) > max_entries:
        raise AttachmentValidationError(
            "ZIP_BOMB_REJECTED",
            f"{label} 内部条目数（{len(infos)}）超过安全上限（{max_entries}）。",
        )

    names = {info.filename for info in infos}
    if required_entry not in names:
        raise AttachmentValidationError(
            "INVALID_FILE_MAGIC",
            f"{label} 缺少必要结构条目 '{required_entry}'。",
        )

    total_uncompressed = 0
    for info in infos:
        # 防范路径穿越 ZIP 条目
        if info.filename.startswith(("/", "\\")) or ".." in Path(info.filename.replace("\\", "/")).parts:
            raise AttachmentValidationError(
                "ZIP_BOMB_REJECTED",
                f"{label} 内部包含非法路径条目。",
            )
        total_uncompressed += max(0, info.file_size)
        if total_uncompressed > max_uncompressed_bytes:
            raise AttachmentValidationError(
                "ZIP_BOMB_REJECTED",
                f"{label} 解压总大小超过安全上限（{max_uncompressed_bytes // (1024 * 1024)} MB）。",
            )
        compressed = max(1, info.compress_size)
        if info.file_size > 1024 * 1024 and (info.file_size / compressed) > max_compression_ratio:
            raise AttachmentValidationError(
                "ZIP_BOMB_REJECTED",
                f"{label} 压缩膨胀比超过安全上限（{max_compression_ratio}:1），已拒收。",
            )


def _infer_value_kind(val: Any) -> str:
    if val is None or (isinstance(val, str) and val.strip() == ""):
        return "null"
    if isinstance(val, bool):
        return "BOOLEAN"
    if isinstance(val, int):
        return "BIGINT"
    if isinstance(val, float):
        return "DOUBLE"
    if isinstance(val, datetime):
        return "TIMESTAMP"
    if isinstance(val, date):
        return "DATE"
    text = str(val).strip()
    if text.lower() in {"true", "false"}:
        return "BOOLEAN"
    try:
        int(text)
        return "BIGINT"
    except ValueError:
        pass
    try:
        float(text)
        return "DOUBLE"
    except ValueError:
        pass
    if re.match(r"^\d{4}-\d{2}-\d{2}$", text):
        try:
            date.fromisoformat(text)
            return "DATE"
        except ValueError:
            pass
    if re.match(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?", text):
        try:
            datetime.fromisoformat(text.replace(" ", "T"))
            return "TIMESTAMP"
        except ValueError:
            pass
    return "VARCHAR"


def _merge_column_types(types: set[str]) -> str:
    non_null = {t for t in types if t != "null"}
    if not non_null:
        return "VARCHAR"
    if len(non_null) == 1:
        return next(iter(non_null))
    if non_null == {"BIGINT", "DOUBLE"}:
        return "DOUBLE"
    if non_null == {"DATE", "TIMESTAMP"}:
        return "TIMESTAMP"
    return "VARCHAR"


def infer_columns_schema(headers: list[str], sample_rows: list[list[Any]]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for idx, col in enumerate(headers):
        seen: set[str] = set()
        for row in sample_rows:
            val = row[idx] if idx < len(row) else None
            seen.add(_infer_value_kind(val))
        result.append({"name": col, "type": _merge_column_types(seen)})
    return result


def _compact_preview_rows(
    headers: list[str],
    sample_rows: list[list[Any]],
    *,
    max_rows: int = 5,
    cell_max: int = 80,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in sample_rows[:max_rows]:
        item: dict[str, Any] = {}
        for idx, col in enumerate(headers[:20]):
            val = raw[idx] if idx < len(raw) else None
            if isinstance(val, (datetime, date)):
                item[col] = val.isoformat()
            elif val is None or isinstance(val, (bool, int, float)):
                item[col] = val
            else:
                text = str(val)
                item[col] = text[:cell_max] + "…" if len(text) > cell_max else text
        rows.append(item)
    return rows


def _trim_metadata_budget(meta: dict[str, Any]) -> dict[str, Any]:
    """确保写入 AttachmentRef.metadata 的精简摘要绝不超过字节上限。"""
    if len(json.dumps(meta, ensure_ascii=False, default=str)) <= _MAX_SCHEMA_METADATA_CHARS:
        return meta
    trimmed = dict(meta)
    trimmed.pop("sample_rows", None)
    if isinstance(trimmed.get("sheets"), list):
        trimmed["sheets"] = [
            {
                "name": s.get("name"),
                "row_count": s.get("row_count"),
                "column_count": s.get("column_count"),
                "columns": [c.get("name") for c in (s.get("columns_schema") or [])[:15]],
            }
            for s in trimmed["sheets"][:20]
        ]
    return trimmed


def _inspect_csv_metadata(data: bytes, delimiter: str, config: FilesConfig) -> dict[str, Any]:
    deadline = time.monotonic() + config.parse_timeout_seconds
    text = decode_table_text(data)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    raw_header = next(reader, None)
    if not raw_header:
        raise AttachmentValidationError("EMPTY_TABLE", "CSV/TSV 表格缺少表头行。")
    headers = [str(c).strip() or f"col_{i}" for i, c in enumerate(raw_header)]
    if len(headers) > config.max_table_cols:
        raise AttachmentValidationError(
            "TABLE_LIMIT_EXCEEDED",
            f"表格列数（{len(headers)}）超过同步上限（{config.max_table_cols} 列）。",
        )

    sample_rows: list[list[Any]] = []
    row_count = 0
    for row in reader:
        if row_count % 2000 == 0 and time.monotonic() > deadline:
            raise AttachmentValidationError(
                "TABLE_PARSE_TIMEOUT",
                f"表格解析超过同步超时上限（{config.parse_timeout_seconds:g} 秒）。",
            )
        if not row or not any(c.strip() for c in row):
            continue
        row_count += 1
        if row_count > config.max_table_rows:
            raise AttachmentValidationError(
                "TABLE_LIMIT_EXCEEDED",
                f"表格数据行数超过同步上限（最大 {config.max_table_rows:,} 行），请筛选或拆分后上传。",
            )
        if len(sample_rows) < 200:
            sample_rows.append(list(row[: len(headers)]))

    schema = infer_columns_schema(headers, sample_rows)
    return _trim_metadata_budget(
        {
            "format": "tsv" if delimiter == "\t" else "csv",
            "row_count": row_count,
            "column_count": len(headers),
            "columns_preview": headers[:50],
            "column_count_preview": len(headers),
            "columns_schema": schema[:40],
            "sample_rows": _compact_preview_rows(headers, sample_rows, max_rows=5),
        }
    )


def _has_duckdb() -> bool:
    try:
        importlib.import_module("duckdb")
    except ModuleNotFoundError:
        return False
    return True


def _write_sheet_parquet_cache(
    csv_path: Path,
    parquet_path: Path,
    *,
    config: FilesConfig,
    tmp_dir: str,
) -> list[dict[str, str]] | None:
    """将单个 Sheet 的临时 UTF-8 CSV 通过 DuckDB 转存为原子 Parquet 缓存并返回列 Schema。"""
    try:
        duckdb = importlib.import_module("duckdb")
    except ModuleNotFoundError:
        return None

    tmp_parquet = parquet_path.with_name(
        f"{parquet_path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    )
    conn = duckdb.connect(":memory:")
    try:
        apply_duckdb_resource_limits(conn, config=config, tmp_dir=tmp_dir)
        escaped_csv = str(csv_path).replace("'", "''")
        escaped_tmp = str(tmp_parquet).replace("'", "''")
        conn.execute(
            f"CREATE TABLE cached_sheet AS SELECT * FROM read_csv_auto("
            f"'{escaped_csv}', header=true, quote='\"', escape='\"', comment='', sample_size=-1)"
        )
        desc_rows = conn.execute("DESCRIBE cached_sheet").fetchall()
        conn.execute(
            f"COPY cached_sheet TO '{escaped_tmp}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
        os.replace(tmp_parquet, parquet_path)
        return [{"name": str(r[0]), "type": str(r[1])} for r in desc_rows]
    except Exception as exc:
        logger.warning("构建 .xlsx Parquet 缓存失败（已跳过缓存，回退流式查询）: %s", exc)
        return None
    finally:
        conn.close()
        if tmp_parquet.exists():
            with contextlib.suppress(OSError):
                tmp_parquet.unlink()


def _finalize_xlsx_metadata(
    sheets_info: list[dict[str, Any]],
    sheet_names: list[str],
    total_rows: int,
    *,
    parquet_cached: bool,
) -> dict[str, Any]:
    primary = next((s for s in sheets_info if s["column_count"] > 0), sheets_info[0])
    meta: dict[str, Any] = {
        "format": "xlsx",
        "sheet_count": len(sheets_info),
        "sheet_names": sheet_names,
        "default_sheet": primary["name"],
        "row_count": total_rows,
        "column_count": primary["column_count"],
        "columns_preview": [c["name"] for c in primary["columns_schema"][:50]],
        "column_count_preview": primary["column_count"],
        "sheets": sheets_info,
    }
    if parquet_cached:
        meta["parquet_cached"] = True
    return _trim_metadata_budget(meta)


def _process_sheet_iterator(
    sname: str,
    sheet_idx: int,
    iterator: Iterator[Any],
    *,
    config: FilesConfig,
    deadline: float,
    total_rows: int,
    cache_dir: Path | None,
    attachment_id: str | None,
    want_cache: bool,
    tmp_dir: str | None,
) -> tuple[dict[str, Any], int, Path | None]:
    raw_header = next(iterator, None)
    if raw_header is None:
        return (
            {
                "name": sname,
                "row_count": 0,
                "column_count": 0,
                "columns_schema": [],
                "sample_rows": [],
            },
            total_rows,
            None,
        )
    headers = deduplicate_headers(
        [
            str(c).strip() if c is not None and str(c).strip() else f"col_{i}"
            for i, c in enumerate(raw_header)
        ]
    )
    if len(headers) > config.max_table_cols:
        raise AttachmentValidationError(
            "TABLE_LIMIT_EXCEEDED",
            f"工作表 '{sname}' 列数（{len(headers)}）超过同步上限（{config.max_table_cols} 列）。",
        )

    sample_rows: list[list[Any]] = []
    sheet_rows = 0
    num_cols = len(headers)
    csv_path: Path | None = None
    csv_fp: Any = None
    writer: Any = None
    if want_cache and cache_dir is not None and attachment_id is not None and tmp_dir is not None:
        csv_path = Path(tmp_dir) / f"s{sheet_idx}.csv"
        csv_fp = csv_path.open("w", encoding="utf-8", newline="")
        writer = csv.writer(csv_fp, quoting=csv.QUOTE_MINIMAL)
        writer.writerow(headers)

    try:
        for row in iterator:
            if sheet_rows % 2000 == 0 and time.monotonic() > deadline:
                raise AttachmentValidationError(
                    "TABLE_PARSE_TIMEOUT",
                    f"Excel 解析超过同步超时上限（{config.parse_timeout_seconds:g} 秒）。",
                )
            if row is None or not any(c is not None and str(c).strip() != "" for c in row):
                continue
            sheet_rows += 1
            total_rows += 1
            if sheet_rows > config.max_table_rows or total_rows > config.max_table_rows:
                raise AttachmentValidationError(
                    "TABLE_LIMIT_EXCEEDED",
                    f"Excel 数据总行数超过同步上限（最大 {config.max_table_rows:,} 行），请拆分后上传。",
                )
            if len(sample_rows) < 200:
                sample_rows.append(list(row[:num_cols]))
            if writer is not None:
                padded = list(row[:num_cols]) + [None] * max(0, num_cols - len(row))
                writer.writerow([format_cell_for_csv(val) for val in padded])
    finally:
        if csv_fp is not None:
            csv_fp.close()

    cache_path: Path | None = None
    duck_schema: list[dict[str, str]] | None = None
    if csv_path is not None and cache_dir is not None and attachment_id is not None and tmp_dir is not None:
        target_parquet = (cache_dir / parquet_cache_filename(attachment_id, sheet_idx)).resolve()
        if target_parquet.is_relative_to(cache_dir.resolve()):
            duck_schema = _write_sheet_parquet_cache(
                csv_path,
                target_parquet,
                config=config,
                tmp_dir=tmp_dir,
            )
            if duck_schema is not None and target_parquet.is_file():
                cache_path = target_parquet
        with contextlib.suppress(OSError):
            csv_path.unlink()

    schema = duck_schema if duck_schema else infer_columns_schema(headers, sample_rows)
    return (
        {
            "name": sname,
            "row_count": sheet_rows,
            "column_count": len(headers),
            "columns_schema": schema[:40],
            "sample_rows": _compact_preview_rows(headers, sample_rows, max_rows=5),
        },
        total_rows,
        cache_path,
    )


def _inspect_xlsx_openpyxl(
    data: bytes,
    config: FilesConfig,
    *,
    deadline: float,
    cache_dir: Path | None = None,
    attachment_id: str | None = None,
    want_cache: bool = False,
) -> tuple[dict[str, Any], list[Path]]:
    try:
        openpyxl = importlib.import_module("openpyxl")
    except ModuleNotFoundError as exc:
        raise AttachmentValidationError(
            "MISSING_DEPENDENCY",
            "解析 .xlsx 需要可选依赖 `openpyxl`，请执行 `uv sync --extra files`。",
            status_code=503,
        ) from exc

    created_caches: list[Path] = []
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    tmp_ctx = tempfile.TemporaryDirectory(prefix="ops_xlsx_cache_") if want_cache else contextlib.nullcontext()
    try:
        with tmp_ctx as tmp_dir:
            sheet_names = list(wb.sheetnames)
            if not sheet_names:
                raise AttachmentValidationError("EMPTY_TABLE", "Excel 工作簿不包含任何工作表。")
            if len(sheet_names) > config.max_xlsx_sheets:
                raise AttachmentValidationError(
                    "TABLE_LIMIT_EXCEEDED",
                    f"Excel 工作表数量（{len(sheet_names)}）超过同步上限（{config.max_xlsx_sheets} 个 Sheet）。",
                )
            sheets_info: list[dict[str, Any]] = []
            total_rows = 0
            for idx, sname in enumerate(sheet_names):
                ws = wb[sname]
                info, total_rows, cache_path = _process_sheet_iterator(
                    sname,
                    idx,
                    ws.iter_rows(values_only=True),
                    config=config,
                    deadline=deadline,
                    total_rows=total_rows,
                    cache_dir=cache_dir,
                    attachment_id=attachment_id,
                    want_cache=want_cache,
                    tmp_dir=tmp_dir,
                )
                sheets_info.append(info)
                if cache_path is not None:
                    created_caches.append(cache_path)
            return (
                _finalize_xlsx_metadata(
                    sheets_info,
                    sheet_names,
                    total_rows,
                    parquet_cached=bool(created_caches),
                ),
                created_caches,
            )
    except Exception:
        for p in created_caches:
            with contextlib.suppress(OSError):
                p.unlink()
        raise
    finally:
        wb.close()


def _inspect_xlsx_stream(
    data: bytes,
    config: FilesConfig,
    *,
    deadline: float,
    cache_dir: Path | None = None,
    attachment_id: str | None = None,
    want_cache: bool = False,
) -> tuple[dict[str, Any], list[Path]]:
    created_caches: list[Path] = []
    tmp_ctx = tempfile.TemporaryDirectory(prefix="ops_xlsx_cache_") if want_cache else contextlib.nullcontext()
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf, tmp_ctx as tmp_dir:
            sheet_entries, date1904 = read_xlsx_manifest(zf)
            if not sheet_entries:
                raise AttachmentValidationError("EMPTY_TABLE", "Excel 工作簿不包含任何工作表。")
            if len(sheet_entries) > config.max_xlsx_sheets:
                raise AttachmentValidationError(
                    "TABLE_LIMIT_EXCEEDED",
                    f"Excel 工作表数量（{len(sheet_entries)}）超过同步上限（{config.max_xlsx_sheets} 个 Sheet）。",
                )
            shared_strings = load_shared_strings(zf, deadline=deadline)
            date_styles = load_date_style_indices(zf)
            sheet_names = [name for name, _ in sheet_entries]
            sheets_info: list[dict[str, Any]] = []
            total_rows = 0
            for idx, (sname, entry_path) in enumerate(sheet_entries):
                iterator = iter_xlsx_sheet_rows(
                    zf,
                    entry_path,
                    shared_strings=shared_strings,
                    date_styles=date_styles,
                    date1904=date1904,
                )
                info, total_rows, cache_path = _process_sheet_iterator(
                    sname,
                    idx,
                    iterator,
                    config=config,
                    deadline=deadline,
                    total_rows=total_rows,
                    cache_dir=cache_dir,
                    attachment_id=attachment_id,
                    want_cache=want_cache,
                    tmp_dir=tmp_dir,
                )
                sheets_info.append(info)
                if cache_path is not None:
                    created_caches.append(cache_path)
            return (
                _finalize_xlsx_metadata(
                    sheets_info,
                    sheet_names,
                    total_rows,
                    parquet_cached=bool(created_caches),
                ),
                created_caches,
            )
    except XlsxSecurityError as exc:
        for p in created_caches:
            with contextlib.suppress(OSError):
                p.unlink()
        raise AttachmentValidationError("ZIP_BOMB_REJECTED", str(exc)) from exc
    except TimeoutError as exc:
        for p in created_caches:
            with contextlib.suppress(OSError):
                p.unlink()
        raise AttachmentValidationError(
            "TABLE_PARSE_TIMEOUT",
            f"Excel 解析超过同步超时上限（{config.parse_timeout_seconds:g} 秒）。",
        ) from exc
    except XlsxStreamFallbackError as exc:
        for p in created_caches:
            with contextlib.suppress(OSError):
                p.unlink()
        logger.debug("流式解析 .xlsx 回退 openpyxl: %s", exc)
        raise
    except Exception:
        for p in created_caches:
            with contextlib.suppress(OSError):
                p.unlink()
        raise


def inspect_and_cache_xlsx(
    data: bytes,
    config: FilesConfig,
    *,
    cache_dir: Path | None = None,
    attachment_id: str | None = None,
) -> tuple[dict[str, Any], list[Path]]:
    """严格预检并流式解析 Excel (.xlsx)；提供 cache_dir+attachment_id 时单遍同步构建 Parquet 缓存。"""
    validate_zip_archive(
        data,
        required_entry="xl/workbook.xml",
        max_entries=config.max_zip_entries,
        max_uncompressed_bytes=config.max_zip_uncompressed_bytes,
        max_compression_ratio=config.max_zip_compression_ratio,
        label=".xlsx",
    )
    deadline = time.monotonic() + config.parse_timeout_seconds
    want_cache = bool(cache_dir is not None and attachment_id is not None and _has_duckdb())
    try:
        return _inspect_xlsx_stream(
            data,
            config,
            deadline=deadline,
            cache_dir=cache_dir,
            attachment_id=attachment_id,
            want_cache=want_cache,
        )
    except XlsxStreamFallbackError:
        return _inspect_xlsx_openpyxl(
            data,
            config,
            deadline=deadline,
            cache_dir=cache_dir,
            attachment_id=attachment_id,
            want_cache=want_cache,
        )


def inspect_xlsx_metadata(data: bytes, config: FilesConfig) -> dict[str, Any]:
    """严格预检并提取 Excel (.xlsx) 多 Sheet 元数据（不返回整表）。"""
    meta, _ = inspect_and_cache_xlsx(data, config)
    return meta


def _validate_upload_payload(data: bytes, safe_name: str, config: FilesConfig) -> dict[str, Any]:
    ext = Path(safe_name).suffix.lower()
    if ext in _UNSUPPORTED_LEGACY_EXTS:
        raise AttachmentValidationError(
            "UNSUPPORTED_FILE_TYPE",
            "暂不支持旧版二进制 .xls 格式，请另存为 .xlsx 或 .csv 后上传。",
        )
    if ext not in _ALLOWED_EXTS:
        raise AttachmentValidationError(
            "UNSUPPORTED_FILE_TYPE",
            f"不支持的文件类型 '{ext or '无扩展名'}'，支持：.csv/.tsv/.parquet/.xlsx/.pdf/.docx/.txt/.md/.png/.jpg/.jpeg/.gif/.webp/.bmp。",
        )

    if ext == ".csv":
        return _inspect_csv_metadata(data, ",", config)
    if ext == ".tsv":
        return _inspect_csv_metadata(data, "\t", config)
    if ext == ".xlsx":
        return inspect_xlsx_metadata(data, config)
    if ext == ".parquet":
        if not (len(data) >= 8 and data.startswith(_PARQUET_MAGIC) and data.endswith(_PARQUET_MAGIC)):
            raise AttachmentValidationError("INVALID_FILE_MAGIC", "文件魔数不合法，并非有效的 Parquet 文件。")
        return {"format": "parquet"}
    if ext == ".pdf":
        if not data.startswith(_PDF_MAGIC):
            raise AttachmentValidationError("INVALID_FILE_MAGIC", "文件魔数不合法，并非有效的 PDF 文件。")
        return {"format": "pdf"}
    if ext == ".docx":
        validate_zip_archive(
            data,
            required_entry="word/document.xml",
            max_entries=config.max_zip_entries,
            max_uncompressed_bytes=config.max_zip_uncompressed_bytes,
            max_compression_ratio=config.max_zip_compression_ratio,
            label=".docx",
        )
        return {"format": "docx"}
    if ext in _IMAGE_EXTS:
        dims = _sniff_image_dimensions(data)
        meta: dict[str, Any] = {"base64_in_state": False}
        if dims:
            meta.update(dims)
        return meta
    return {}


class FileStore:
    """沙箱化本地附件存储：强租户隔离（A-09 已修复），磁盘存原始字节，内存仅流转无 Base64 引用。"""

    def __init__(self, config: FilesConfig | None = None) -> None:
        self.config = config or FilesConfig.from_env()
        self.base_dir = self.config.upload_path
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _safe_child_path(self, filename: str) -> Path:
        candidate = (self.base_dir / filename).resolve()
        if not candidate.is_relative_to(self.base_dir):
            raise PermissionError("检测到非法路径穿越，已拒绝访问。")
        return candidate

    def _meta_path(self, attachment_id: str) -> Path:
        if not _ATTACHMENT_ID_RE.match(attachment_id):
            raise ValueError(f"非法 attachment_id 格式: {attachment_id!r}")
        return self._safe_child_path(f"{attachment_id}.meta.json")

    def _blob_path_for_ref(self, ref: AttachmentRef) -> Path:
        ext = Path(ref.filename).suffix.lower()
        safe_ext = ext if re.match(r"^\.[a-z0-9]{1,10}$", ext) else ".bin"
        return self._safe_child_path(f"{ref.attachment_id}{safe_ext}")

    def save_bytes(
        self,
        data: bytes,
        *,
        filename: str,
        content_type: str | None,
        ctx: RuntimeContext,
        session_id: str | None = None,
        allowed_roles: list[str] | None = None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> AttachmentRef:
        if len(data) > self.config.max_upload_bytes:
            raise ValueError(
                f"文件大小 {len(data)} bytes 超过单文件上限 {self.config.max_upload_mb} MB。"
            )

        safe_name = _sanitize_filename(filename)
        ext = Path(safe_name).suffix.lower()
        attachment_id = f"att_{uuid.uuid4().hex[:12]}"
        created_caches: list[Path] = []
        if ext in _TABLE_EXTS:
            with table_concurrency_slot(
                self.config.max_concurrent_queries,
                self.config.concurrency_wait_seconds,
            ):
                if ext == ".xlsx":
                    metadata, created_caches = inspect_and_cache_xlsx(
                        data,
                        self.config,
                        cache_dir=self.base_dir,
                        attachment_id=attachment_id,
                    )
                else:
                    metadata = _validate_upload_payload(data, safe_name, self.config)
        else:
            metadata = _validate_upload_payload(data, safe_name, self.config)

        guessed_ct = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        resolved_ct = (content_type or "").strip() or guessed_ct
        kind = _classify_kind(safe_name, resolved_ct)
        sha256 = hashlib.sha256(data).hexdigest()

        if extra_metadata:
            merged_meta = dict(metadata)
            if "table_alias" in extra_metadata and extra_metadata["table_alias"] is not None:
                merged_meta["table_alias"] = normalize_table_alias(
                    str(extra_metadata["table_alias"]), fallback=safe_name
                )
            for k in ("dataset_group", "description"):
                if k in extra_metadata and extra_metadata[k] is not None:
                    merged_meta[k] = str(extra_metadata[k]).strip()[:255]
            if "persistent" in extra_metadata:
                merged_meta["persistent"] = bool(extra_metadata["persistent"])
            metadata = merged_meta

        try:
            ref = AttachmentRef(
                attachment_id=attachment_id,
                filename=safe_name,
                content_type=resolved_ct,
                kind=kind,
                size_bytes=len(data),
                sha256=sha256,
                storage_uri=f"attachment://{attachment_id}",
                session_id=(session_id or "").strip() or None,
                owner_user_id=ctx.user_id,
                owner_tenant_id=ctx.tenant_id,
                allowed_roles=[r.strip().lower() for r in (allowed_roles or []) if r.strip()],
                metadata=metadata,
            )

            blob_path = self._blob_path_for_ref(ref)
            meta_path = self._meta_path(attachment_id)
            blob_path.write_bytes(data)
            meta_path.write_text(ref.model_dump_json(indent=2), encoding="utf-8")
            return ref
        except Exception:
            for p in created_caches:
                with contextlib.suppress(OSError):
                    p.unlink()
            raise

    def get_ref(self, attachment_id: str) -> AttachmentRef | None:
        try:
            meta_path = self._meta_path(attachment_id)
        except ValueError:
            return None
        if not meta_path.is_file():
            return None
        return AttachmentRef.model_validate_json(meta_path.read_text(encoding="utf-8"))

    @staticmethod
    def is_same_tenant(ref: AttachmentRef, ctx: RuntimeContext) -> bool:
        return ref.owner_tenant_id == ctx.tenant_id

    @staticmethod
    def check_access(ref: AttachmentRef, ctx: RuntimeContext) -> bool:
        """强租户隔离（A-09）：即使 admin 亦严禁跨租户访问！"""
        if ref.owner_tenant_id != ctx.tenant_id:
            return False
        if ctx.has_role("admin"):
            return True
        if ref.owner_user_id == ctx.user_id:
            return True
        return bool(ref.allowed_roles and ctx.has_any_role(ref.allowed_roles))

    def resolve_blob(self, attachment_id: str, ctx: RuntimeContext) -> tuple[AttachmentRef, Path]:
        ref = self.get_ref(attachment_id)
        if ref is None or ref.owner_tenant_id != ctx.tenant_id:
            raise FileNotFoundError(f"未找到附件 '{attachment_id}'。")
        if not self.check_access(ref, ctx):
            raise PermissionError(
                f"权限不足：用户 '{ctx.user_id}' 无权访问附件 '{attachment_id}'。"
            )
        blob_path = self._blob_path_for_ref(ref)
        if not blob_path.is_file():
            raise FileNotFoundError(f"附件 '{attachment_id}' 底层文件已丢失。")
        return ref, blob_path

    def list_refs(
        self,
        ctx: RuntimeContext,
        *,
        session_id: str | None = None,
    ) -> list[AttachmentRef]:
        refs: list[AttachmentRef] = []
        if not self.base_dir.exists():
            return refs
        for meta_file in self.base_dir.glob("att_*.meta.json"):
            try:
                ref = AttachmentRef.model_validate_json(meta_file.read_text(encoding="utf-8"))
            except (ValueError, json.JSONDecodeError):
                continue
            if not self.check_access(ref, ctx):
                continue
            if session_id and ref.session_id != session_id:
                continue
            refs.append(ref)
        refs.sort(key=lambda r: r.created_at, reverse=True)
        return refs

    def update_metadata(
        self,
        attachment_id: str,
        ctx: RuntimeContext,
        *,
        table_alias: str | None = None,
        dataset_group: str | None = None,
        description: str | None = None,
        persistent: bool | None = None,
    ) -> AttachmentRef:
        """更新托管数据表的轻量元数据（强租户隔离；仅本人或同租户 admin 可写）。"""
        ref = self.get_ref(attachment_id)
        if ref is None or ref.owner_tenant_id != ctx.tenant_id:
            raise FileNotFoundError(f"未找到附件 '{attachment_id}'。")
        if not (ctx.has_role("admin") or ref.owner_user_id == ctx.user_id):
            raise PermissionError(
                f"权限不足：用户 '{ctx.user_id}' 无权修改附件 '{attachment_id}'。"
            )
        next_meta = dict(ref.metadata)
        if table_alias is not None:
            next_meta["table_alias"] = normalize_table_alias(table_alias, fallback=ref.filename)
        if dataset_group is not None:
            next_meta["dataset_group"] = dataset_group.strip()[:100]
        if description is not None:
            next_meta["description"] = description.strip()[:255]
        if persistent is not None:
            next_meta["persistent"] = bool(persistent)
        updated = ref.model_copy(update={"metadata": next_meta})
        meta_path = self._meta_path(attachment_id)
        meta_path.write_text(updated.model_dump_json(indent=2), encoding="utf-8")
        return updated

    def delete(self, attachment_id: str, ctx: RuntimeContext) -> bool:
        """强租户隔离删除（A-09）：跨租户返回 False（映射 404）；同租户仅本人或 admin 可删。"""
        ref = self.get_ref(attachment_id)
        if ref is None or ref.owner_tenant_id != ctx.tenant_id:
            return False
        if not (ctx.has_role("admin") or ref.owner_user_id == ctx.user_id):
            raise PermissionError(
                f"权限不足：用户 '{ctx.user_id}' 无权删除附件 '{attachment_id}'。"
            )
        blob_path = self._blob_path_for_ref(ref)
        meta_path = self._meta_path(attachment_id)
        if blob_path.exists():
            blob_path.unlink()
        if meta_path.exists():
            meta_path.unlink()
        _remove_parquet_sidecars(self.base_dir, attachment_id)
        return True

    def cleanup_expired(
        self,
        *,
        ttl_hours: int | None = None,
        dry_run: bool = False,
        now: float | None = None,
    ) -> dict[str, Any]:
        """清理过期临时附件（防范路径穿越与软链接越界，同步删除原文件与 .meta.json）。"""
        effective_ttl = self.config.ttl_hours if ttl_hours is None else max(1, int(ttl_hours))
        cutoff = (time.time() if now is None else now) - effective_ttl * 3600
        removed: list[str] = []
        skipped_symlinks: list[str] = []
        base_resolved = self.base_dir.resolve()

        if not base_resolved.exists():
            return {"ttl_hours": effective_ttl, "dry_run": dry_run, "count": 0, "removed": [], "skipped_symlinks": []}

        for meta_file in sorted(base_resolved.glob("att_*.meta.json")):
            if meta_file.is_symlink():
                skipped_symlinks.append(meta_file.name)
                continue
            resolved_meta = meta_file.resolve()
            if not resolved_meta.is_relative_to(base_resolved):
                skipped_symlinks.append(meta_file.name)
                continue
            try:
                ref = AttachmentRef.model_validate_json(resolved_meta.read_text(encoding="utf-8"))
            except (ValueError, json.JSONDecodeError):
                continue
            if ref.created_at > cutoff or ref.metadata.get("persistent") is True:
                continue

            blob_path = self._blob_path_for_ref(ref)
            if blob_path.is_symlink():
                skipped_symlinks.append(blob_path.name)
                continue
            removed.append(ref.attachment_id)
            if not dry_run:
                if blob_path.exists() and blob_path.resolve().is_relative_to(base_resolved):
                    blob_path.unlink()
                if resolved_meta.exists():
                    resolved_meta.unlink()
                _remove_parquet_sidecars(base_resolved, ref.attachment_id)

        return {
            "ttl_hours": effective_ttl,
            "dry_run": dry_run,
            "count": len(removed),
            "removed": removed,
            "skipped_symlinks": skipped_symlinks,
        }

    def load_image_data_url_ephemeral(self, attachment_id: str, ctx: RuntimeContext) -> str:
        """仅在向多模态 Vision API 实时发请求瞬间临时编码图片；调用方严禁将返回值写回 AgentState！"""
        ref, blob_path = self.resolve_blob(attachment_id, ctx)
        if ref.kind != "image":
            raise ValueError(f"附件 '{attachment_id}' 类型为 '{ref.kind}'，并非图片。")
        encoded = base64.b64encode(blob_path.read_bytes()).decode("ascii")
        return f"data:{ref.content_type};base64,{encoded}"
