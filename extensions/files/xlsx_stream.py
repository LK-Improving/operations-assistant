from __future__ import annotations

import posixpath
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Any

# Excel 内置日期/时间数字格式 ID（与 OOXML ECMA-376 标准及 openpyxl 保持一致）
_BUILTIN_DATE_FMT_IDS = frozenset(
    {
        14, 15, 16, 17, 18, 19, 20, 21, 22,
        27, 28, 29, 30, 31, 32, 33, 34, 35, 36,
        45, 46, 47,
        50, 51, 52, 53, 54, 55, 56, 57, 58,
    }
)
_QUOTED_OR_BRACKET_RE = re.compile(r'"[^"]*"|\[[^\]]*\]|\\.')
_DATE_TOKEN_RE = re.compile(r"[ymdhsa]", re.IGNORECASE)
_COL_LETTERS_RE = re.compile(r"^([A-Za-z]+)")
_EPOCH_1900 = datetime(1899, 12, 30)
_EPOCH_1900_PRE_MAR = datetime(1899, 12, 31)
_EPOCH_1904 = datetime(1904, 1, 1)


class XlsxStreamFallbackError(Exception):
    """遇到非标准 XML 结构或未知编码时回退至 openpyxl。"""


class XlsxSecurityError(ValueError):
    """检测到 XML DTD/实体声明或异常路径时拒绝解析。"""


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


class _DtdGuardReader:
    """流式包装 ZipExtFile，边读边拦截 <!DOCTYPE / <!ENTITY（跨块边界）。"""

    _NEEDLES = (b"<!doctype", b"<!entity")

    def __init__(self, raw_stream: Any) -> None:
        self._raw = raw_stream
        self._tail = b""

    def read(self, size: int = -1) -> bytes:
        chunk = self._raw.read(size)
        if not chunk:
            return chunk
        window = (self._tail + chunk).lower()
        for needle in self._NEEDLES:
            if needle in window:
                raise XlsxSecurityError(".xlsx XML 内部包含不安全的 DTD 或实体声明，已拒收。")
        self._tail = chunk[-16:]
        return chunk


def _is_date_format_code(code: str) -> bool:
    if not code:
        return False
    cleaned = _QUOTED_OR_BRACKET_RE.sub("", code)
    # 排除纯数值格式如 "0.00" 或百分比；若含日期时间 token 且不含仅金额/科学计数 E 标记则视为日期
    if "e+" in cleaned.lower() or "e-" in cleaned.lower():
        return False
    return bool(_DATE_TOKEN_RE.search(cleaned))


def _col_ref_to_index(cell_ref: str) -> int | None:
    match = _COL_LETTERS_RE.match(cell_ref)
    if not match:
        return None
    idx = 0
    for ch in match.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _excel_serial_to_temporal(value: float, *, date1904: bool) -> date | datetime | float:
    if value < 0 or value > 2_958_465:  # 9999-12-31
        return value
    if date1904:
        base = _EPOCH_1904
    elif value < 60:
        base = _EPOCH_1900_PRE_MAR
    else:
        base = _EPOCH_1900
    try:
        dt = base + timedelta(days=float(value))
    except (OverflowError, ValueError):
        return value
    if dt.hour == 0 and dt.minute == 0 and dt.second == 0 and dt.microsecond == 0:
        return dt.date()
    # 消除浮点日期序号微秒抖动（四舍五入至毫秒，若为整秒则清零微秒）
    if dt.microsecond >= 999_500:
        dt = dt.replace(microsecond=0) + timedelta(seconds=1)
    elif dt.microsecond <= 500:
        dt = dt.replace(microsecond=0)
    return dt


def _parse_numeric(raw: str) -> int | float | str:
    if "." not in raw and "e" not in raw and "E" not in raw:
        try:
            return int(raw)
        except ValueError:
            pass
    try:
        return float(raw)
    except ValueError:
        return raw


def _collect_text_skip_rph(elem: ET.Element) -> str:
    parts: list[str] = []

    def _walk(node: ET.Element) -> None:
        name = _local_name(node.tag)
        if name == "rPh":
            return
        if name == "t" and node.text:
            parts.append(node.text)
            return
        for child in node:
            _walk(child)

    _walk(elem)
    return "".join(parts)


def read_xlsx_manifest(zf: zipfile.ZipFile) -> tuple[list[tuple[str, str]], bool]:
    """解析 workbook.xml 与 workbook.xml.rels，返回 ([(sheet_name, zip_entry_path)], date1904)。"""
    names = set(zf.namelist())
    if "xl/workbook.xml" not in names:
        raise XlsxStreamFallbackError("缺少 xl/workbook.xml")

    try:
        with zf.open("xl/workbook.xml", "r") as raw:
            wb_root = ET.parse(_DtdGuardReader(raw)).getroot()
    except ET.ParseError as exc:
        raise XlsxStreamFallbackError(f"workbook.xml 解析失败: {exc}") from exc

    date1904 = False
    raw_sheets: list[tuple[str, str]] = []
    for elem in wb_root.iter():
        lname = _local_name(elem.tag)
        if lname == "workbookPr":
            flag = str(elem.attrib.get("date1904", "")).strip().lower()
            date1904 = flag in {"1", "true"}
        elif lname == "sheet":
            sname = elem.attrib.get("name", "")
            rid = ""
            for ak, av in elem.attrib.items():
                if _local_name(ak) == "id":
                    rid = av
                    break
            if sname and rid:
                raw_sheets.append((sname, rid))

    if not raw_sheets:
        return [], date1904

    rels_path = "xl/_rels/workbook.xml.rels"
    if rels_path not in names:
        raise XlsxStreamFallbackError("缺少 workbook.xml.rels")

    try:
        with zf.open(rels_path, "r") as raw:
            rels_root = ET.parse(_DtdGuardReader(raw)).getroot()
    except ET.ParseError as exc:
        raise XlsxStreamFallbackError(f"workbook.xml.rels 解析失败: {exc}") from exc

    rid_map: dict[str, str] = {}
    for elem in rels_root.iter():
        if _local_name(elem.tag) == "Relationship":
            rid = elem.attrib.get("Id", "")
            target = elem.attrib.get("Target", "")
            if rid and target:
                rid_map[rid] = target

    entries: list[tuple[str, str]] = []
    for sname, rid in raw_sheets:
        target = rid_map.get(rid)
        if not target:
            raise XlsxStreamFallbackError(f"工作表 '{sname}' 缺少关系映射 {rid}")
        normalized = target.replace("\\", "/")
        resolved = (
            posixpath.normpath(normalized.lstrip("/"))
            if normalized.startswith("/")
            else posixpath.normpath(posixpath.join("xl", normalized))
        )
        if resolved.startswith("../") or "/../" in resolved or resolved == "..":
            raise XlsxSecurityError(".xlsx 工作表目标路径越界，已拒收。")
        if resolved not in names:
            raise XlsxStreamFallbackError(f"工作表 '{sname}' 目标 XML '{resolved}' 不存在")
        entries.append((sname, resolved))
    return entries, date1904


def load_shared_strings(zf: zipfile.ZipFile, *, deadline: float) -> list[str]:
    """流式加载可选的 xl/sharedStrings.xml（跳过 <rPh> 注音节点）。"""
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    strings: list[str] = []
    sst_elem: ET.Element | None = None
    try:
        with zf.open("xl/sharedStrings.xml", "r") as raw:
            guard = _DtdGuardReader(raw)
            for event, elem in ET.iterparse(guard, events=("start", "end")):
                lname = _local_name(elem.tag)
                if event == "start" and lname == "sst":
                    sst_elem = elem
                elif event == "end" and lname == "si":
                    if len(strings) % 2000 == 0 and time.monotonic() > deadline:
                        raise TimeoutError("TABLE_PARSE_TIMEOUT")
                    strings.append(_collect_text_skip_rph(elem))
                    elem.clear()
                    if sst_elem is not None:
                        sst_elem.clear()
    except ET.ParseError as exc:
        raise XlsxStreamFallbackError(f"sharedStrings.xml 解析失败: {exc}") from exc
    return strings


def load_date_style_indices(zf: zipfile.ZipFile) -> list[bool]:
    """解析 xl/styles.xml 的 cellXfs，返回每个 style index 是否为日期/时间格式。"""
    if "xl/styles.xml" not in zf.namelist():
        return []
    try:
        with zf.open("xl/styles.xml", "r") as raw:
            root = ET.parse(_DtdGuardReader(raw)).getroot()
    except ET.ParseError:
        return []

    custom_date_ids: set[int] = set()
    for elem in root.iter():
        if _local_name(elem.tag) == "numFmt":
            raw_id = elem.attrib.get("numFmtId", "")
            code = elem.attrib.get("formatCode", "")
            try:
                fmt_id = int(raw_id)
            except ValueError:
                continue
            if _is_date_format_code(code):
                custom_date_ids.add(fmt_id)

    all_date_ids = _BUILTIN_DATE_FMT_IDS | custom_date_ids
    date_styles: list[bool] = []
    for elem in root.iter():
        if _local_name(elem.tag) == "cellXfs":
            for xf in elem:
                if _local_name(xf.tag) != "xf":
                    continue
                try:
                    num_fmt_id = int(xf.attrib.get("numFmtId", "0"))
                except ValueError:
                    num_fmt_id = 0
                date_styles.append(num_fmt_id in all_date_ids)
            break
    return date_styles


def _decode_cell_value(
    cell_elem: ET.Element,
    *,
    shared_strings: list[str],
    date_styles: list[bool],
    date1904: bool,
) -> Any:
    cell_type = cell_elem.attrib.get("t", "")
    if cell_type == "inlineStr":
        for child in cell_elem:
            if _local_name(child.tag) == "is":
                return _collect_text_skip_rph(child)
        return None

    v_text: str | None = None
    for child in cell_elem:
        if _local_name(child.tag) == "v":
            v_text = child.text
            break

    if v_text is None:
        return "" if cell_type == "str" else None

    if cell_type == "s":
        try:
            s_idx = int(v_text)
        except ValueError as exc:
            raise XlsxStreamFallbackError(f"非法共享字符串索引: {v_text!r}") from exc
        if 0 <= s_idx < len(shared_strings):
            return shared_strings[s_idx]
        raise XlsxStreamFallbackError(f"共享字符串索引越界: {s_idx}")

    if cell_type == "b":
        return v_text == "1" or v_text.strip().lower() == "true"

    if cell_type in {"str", "e"}:
        return v_text

    parsed = _parse_numeric(v_text.strip())
    if isinstance(parsed, (int, float)):
        raw_style = cell_elem.attrib.get("s")
        if raw_style is not None:
            try:
                style_idx = int(raw_style)
            except ValueError:
                style_idx = -1
            if 0 <= style_idx < len(date_styles) and date_styles[style_idx]:
                return _excel_serial_to_temporal(float(parsed), date1904=date1904)
    return parsed


def iter_xlsx_sheet_rows(
    zf: zipfile.ZipFile,
    entry_path: str,
    *,
    shared_strings: list[str],
    date_styles: list[bool],
    date1904: bool,
) -> Iterator[list[Any]]:
    """O(1) 内存流式迭代指定工作表 XML 的每一行单元格值。"""
    sheet_data: ET.Element | None = None
    try:
        with zf.open(entry_path, "r") as raw:
            guard = _DtdGuardReader(raw)
            for event, elem in ET.iterparse(guard, events=("start", "end")):
                lname = _local_name(elem.tag)
                if event == "start" and lname == "sheetData":
                    sheet_data = elem
                elif event == "end" and lname == "row":
                    row_values: list[Any] = []
                    prev_col = -1
                    for cell in elem:
                        if _local_name(cell.tag) != "c":
                            continue
                        cell_ref = cell.attrib.get("r", "")
                        col_idx = _col_ref_to_index(cell_ref) if cell_ref else None
                        if col_idx is None:
                            col_idx = prev_col + 1
                        prev_col = col_idx
                        val = _decode_cell_value(
                            cell,
                            shared_strings=shared_strings,
                            date_styles=date_styles,
                            date1904=date1904,
                        )
                        if col_idx >= len(row_values):
                            row_values.extend([None] * (col_idx + 1 - len(row_values)))
                        row_values[col_idx] = val
                    yield row_values
                    elem.clear()
                    if sheet_data is not None:
                        sheet_data.clear()
    except ET.ParseError as exc:
        raise XlsxStreamFallbackError(f"工作表 XML '{entry_path}' 解析失败: {exc}") from exc
