from __future__ import annotations

import importlib
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".txt", ".md", ".pdf", ".docx", ".xlsx"})
_DEFAULT_CELL_MAX_CHARS = 500
_DEFAULT_CHUNK_SIZE = 512
_DEFAULT_CHUNK_OVERLAP = 120
_HTML_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_HORIZONTAL_RULE_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_CODE_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
_BLOCKQUOTE_RE = re.compile(r"^\s*>")
_SUBSTANTIVE_CHAR_RE = re.compile(r"[\w\u4e00-\u9fff]")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_MULTI_LEVEL_HEADING_RE = re.compile(r"^(\d+(?:\.\d+)+)\.?\s+(.+?)\s*$")
_SINGLE_LEVEL_HEADING_RE = re.compile(r"^(\d+)[.、]\s*(.+?)\s*$")
_CHINESE_CHAPTER_RE = re.compile(
    r"^(第[一二三四五六七八九十百零\d]+[章节篇部分])(?:[\s:：、.]+(.*))?$"
)
_LIST_ITEM_RE = re.compile(r"^(?:\d+[.、)）]\s*|[-*•·▪●]\s+|[（(]\d+[）)]\s*)")
_TOC_TITLE_RE = re.compile(r"^(?:目\s*录|contents|table of contents)$", re.IGNORECASE)
_WATERMARK_HASH_RE = re.compile(r"^[A-Z0-9]{40,}$")
_SENTENCE_END_CHARS = frozenset("。！？；.!?;")
_PARA_END_CHARS = frozenset("。！？；：.!?;:")
_PRIMARY_SENTENCE_BREAKS = ("。", "！", "？", "；", ". ", "! ", "? ", "; ")
_FALLBACK_BREAKS = ("\n", "，", "：", ", ", "、", " ", "\t")
_OVERLAP_CLAUSE_RE = re.compile(r"[。！？；，：!?;:,\n]")
# 部分 PDF 会将简体偏旁编为 CJK Radicals Supplement（NFKC 不会自动映射）
_CJK_RADICAL_SUPPLEMENT_MAP = str.maketrans(
    {
        "\u2ec5": "见",  # ⻅
        "\u2ecb": "车",  # ⻋
        "\u2ed3": "长",  # ⻓
        "\u2ed4": "门",  # ⻔
        "\u2eda": "页",  # ⻚
        "\u2edb": "风",  # ⻛
        "\u2edc": "飞",  # ⻜
        "\u2ee2": "马",  # ⻢
        "\u2ee5": "鱼",  # ⻥
        "\u2ee6": "鸟",  # ⻦
        "\u2ee8": "麦",  # ⻨
        "\u2ee9": "黄",  # ⻩
        "\u2eeb": "齐",  # ⻫
        "\u2eec": "齐",  # ⻬
        "\u2eed": "齿",  # ⻭
        "\u2eee": "齿",  # ⻮
        "\u2ef0": "龙",  # ⻰
        "\u2ef3": "龟",  # ⻳
    }
)


@dataclass(frozen=True)
class ExtractedUnit:
    """文档解析与切片产出的标准语义单元（零 LangChain / LangGraph 依赖）。"""

    content: str
    title: str = ""
    source: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


def sanitize_filename(raw_name: str) -> str:
    base = Path((raw_name or "").replace("\\", "/")).name.strip()
    cleaned = re.sub(r"[^\w.\-()\u4e00-\u9fff ]+", "_", base).strip(" .")
    return cleaned or "unnamed_document.txt"


def validate_upload_bytes(filename: str, data: bytes, *, max_bytes: int) -> tuple[str, str]:
    """校验上传文件名白名单、体积上限与基础魔数，返回 (safe_filename, ext)。"""
    safe_name = sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        allowed = " / ".join(sorted(SUPPORTED_EXTENSIONS))
        raise ValueError(f"UNSUPPORTED_FILE_TYPE: 仅支持 {allowed} 文件，当前为 '{ext or '无扩展名'}'。")
    if not data:
        raise ValueError("EMPTY_FILE: 上传文件不能为空。")
    if len(data) > max_bytes:
        raise OverflowError(f"KB_FILE_TOO_LARGE: 文件超过单文件上限 {max_bytes} bytes。")

    if ext == ".pdf" and not data.startswith(b"%PDF-"):
        raise ValueError("UNSUPPORTED_FILE_TYPE: 文件扩展名为 .pdf，但缺少合法 PDF 文件头。")
    if ext in {".docx", ".xlsx"} and not data.startswith(b"PK\x03\x04"):
        raise ValueError(f"UNSUPPORTED_FILE_TYPE: 文件扩展名为 {ext}，但不是合法的 Office ZIP 文档。")
    if ext in {".txt", ".md"} and b"\x00" in data[:4096]:
        raise ValueError("UNSUPPORTED_FILE_TYPE: 文本文件检测到二进制 NUL 字节，已拒绝解析。")
    return safe_name, ext


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _normalize_text(text: str) -> str:
    """规范换行并修复 PDF 常见的康熙部首与简体部首兼容字符，保留中文全角标点。"""
    normalized = _normalize_newlines(text or "").replace("\u200b", "").replace("\ufeff", "")
    chars: list[str] = []
    for ch in normalized:
        cp = ord(ch)
        if 0x2F00 <= cp <= 0x2FD5 or cp == 0x2E9F:
            chars.append(unicodedata.normalize("NFKC", ch))
        else:
            chars.append(ch)
    return "".join(chars).translate(_CJK_RADICAL_SUPPLEMENT_MAP)


def _hard_split(text: str, size: int, overlap: int) -> list[str]:
    if not text:
        return []
    step = max(1, size - overlap)
    parts: list[str] = []
    start = 0
    length = len(text)
    while start < length:
        end = min(length, start + size)
        chunk = text[start:end].strip()
        if chunk:
            parts.append(chunk)
        if end >= length:
            break
        start += step
    return parts


def _split_by_separator(text: str, sep: str) -> list[str]:
    raw_parts = text.split(sep)
    pieces: list[str] = []
    for idx, raw in enumerate(raw_parts):
        piece = raw + (sep if idx < len(raw_parts) - 1 else "")
        if piece.strip():
            pieces.append(piece)
    return pieces


def _split_segment_no_overlap(segment: str, size: int) -> list[str]:
    """按语义边界递归拆解超长片段（本阶段不注入 overlap，避免双重重叠）。"""
    cleaned = segment.strip()
    if not cleaned:
        return []
    if len(cleaned) <= size:
        return [cleaned]

    for sep in (*_PRIMARY_SENTENCE_BREAKS, *_FALLBACK_BREAKS):
        if sep not in cleaned:
            continue
        pieces = _split_by_separator(cleaned, sep)
        if len(pieces) <= 1:
            continue
        atoms: list[str] = []
        for piece in pieces:
            piece_clean = piece.strip() if sep == "\n" else piece
            if not piece_clean or not piece_clean.strip():
                continue
            if len(piece_clean) > size:
                atoms.extend(_split_segment_no_overlap(piece_clean, size))
            else:
                atoms.append(piece_clean)
        if atoms:
            return atoms
    return [cleaned]


def _has_substantive_content(text: str) -> bool:
    """判断文本是否包含实质性文字或数字（过滤纯分隔线、标点、符号碎片）。"""
    return bool(_SUBSTANTIVE_CHAR_RE.search(text or ""))


def _is_horizontal_rule(line: str) -> bool:
    return bool(_HORIZONTAL_RULE_RE.match(line))


def _is_dangling_lead_line(line: str) -> bool:
    """判断单行是否为易与正文分离的标题、短标签或冒号引导句。"""
    stripped = line.strip()
    if not stripped or not _has_substantive_content(stripped):
        return False
    if _HEADING_RE.match(stripped):
        return len(stripped) <= 80
    if stripped.endswith(("：", ":")) and len(stripped) <= 48:
        return True
    if _LIST_ITEM_RE.match(stripped) or _is_table_row_line(stripped) or _BLOCKQUOTE_RE.match(stripped):
        return False
    return len(stripped) <= 24 and stripped[-1] not in _PARA_END_CHARS


def _is_dangling_lead_atom(atom_text: str) -> bool:
    stripped = atom_text.strip()
    if not stripped or len(stripped) > 80:
        return False
    non_empty = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    return bool(non_empty) and all(_is_dangling_lead_line(ln) for ln in non_empty)


def _should_join_wrapped_line(prev: str, curr: str) -> bool:
    if len(prev) < 24:
        return False
    if prev[-1] in _PARA_END_CHARS:
        return False
    if _is_table_row_line(prev) or _is_table_row_line(curr):
        return False
    if _BLOCKQUOTE_RE.match(prev) or _BLOCKQUOTE_RE.match(curr):
        return False
    if _is_horizontal_rule(prev) or _is_horizontal_rule(curr):
        return False
    if _HEADING_RE.match(prev) or _HEADING_RE.match(curr):
        return False
    if _MULTI_LEVEL_HEADING_RE.match(prev) or _MULTI_LEVEL_HEADING_RE.match(curr):
        return False
    if _CHINESE_CHAPTER_RE.match(prev) or _CHINESE_CHAPTER_RE.match(curr):
        return False
    return not _LIST_ITEM_RE.match(curr)


def _reflow_paragraph_lines(paragraph: str) -> str:
    """合并 PDF 自动折行导致的句中硬换行，保留短标签、标题、表格与编号步骤换行。"""
    lines = [ln.strip() for ln in paragraph.split("\n") if ln.strip()]
    if len(lines) <= 1:
        return lines[0] if lines else ""
    merged = [lines[0]]
    for curr in lines[1:]:
        prev = merged[-1]
        if _should_join_wrapped_line(prev, curr):
            if prev[-1].isascii() and prev[-1].isalnum() and curr[0].isascii() and curr[0].isalnum():
                merged[-1] = f"{prev} {curr}"
            else:
                merged[-1] = f"{prev}{curr}"
        else:
            merged.append(curr)
    return "\n".join(merged)


def _select_overlap_atoms(
    fresh_atoms: list[tuple[str, str]],
    *,
    chunk_overlap: int,
    max_fit: int,
) -> list[tuple[str, str]]:
    """仅从本块新增原子中向后回溯，按完整句/子句边界生成单次重叠前缀（严禁超出 budget）。"""
    budget = min(chunk_overlap, max_fit)
    if chunk_overlap <= 0 or budget <= 0 or not fresh_atoms:
        return []

    picked: list[tuple[str, str]] = []
    used = 0
    for sep, text in reversed(fresh_atoms):
        piece_len = len(text) + (len(sep) if picked else 0)
        if used + piece_len <= budget:
            picked.append((sep, text))
            used += piece_len
        else:
            break

    if picked:
        picked.reverse()
        return [("", picked[0][1]), *picked[1:]]

    last_text = fresh_atoms[-1][1].strip()
    if len(last_text) <= budget:
        return [("", last_text)]

    # 单句本身过长时，回退至 budget 窗口内最靠前的句/子句边界，避免截出半截词或过度重叠
    tail = last_text[-budget:]
    match = _OVERLAP_CLAUSE_RE.search(tail)
    if match and match.end() < len(tail):
        candidate = tail[match.end() :].strip()
        if candidate and len(candidate) <= budget:
            return [("", candidate)]
    return []


def _join_atoms(atoms: list[tuple[str, str]]) -> str:
    if not atoms:
        return ""
    parts = [atoms[0][1]]
    for sep, text in atoms[1:]:
        parts.append(f"{sep}{text}")
    return "".join(parts).strip()


def _extract_dangling_tail(
    current: list[tuple[str, str]],
    *,
    fresh_start: int,
    join_sep: str,
    next_atom_text: str,
    chunk_size: int,
    min_chunk_chars: int,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """当下一段换行溢出时，将当前块末尾孤立的标题/短标签/引导句随下一块一同切出。"""
    if len(current) - fresh_start <= 1:
        return current, []

    carry_count = 0
    carry_chars = 0
    for idx in range(len(current) - 1, fresh_start - 1, -1):
        atom_txt = current[idx][1]
        if not _is_dangling_lead_atom(atom_txt):
            break
        if carry_count >= 3 or carry_chars + len(atom_txt) > 80:
            break
        carry_count += 1
        carry_chars += len(atom_txt)

    if carry_count == 0 or len(current) - carry_count <= 0:
        return current, []

    while carry_count > 0:
        kept = current[:-carry_count]
        carry = current[-carry_count:]
        kept_text = _join_atoms(kept)
        carry_text = _join_atoms(carry)
        next_len = len(carry_text) + len(join_sep) + len(next_atom_text)
        if (
            kept
            and _has_substantive_content(kept_text)
            and len(kept_text) >= min_chunk_chars
            and next_len <= chunk_size
        ):
            return kept, carry
        carry_count -= 1

    return current, []


def _cleanup_and_merge_chunks(
    chunks: list[str],
    *,
    chunk_size: int,
    min_chunk_chars: int,
) -> list[str]:
    """清理纯标点/分隔线无效切片，并将过短碎片并入相邻切片（不丢弃唯一有效切片）。"""
    cleaned = [c.strip() for c in chunks if c.strip() and _has_substantive_content(c)]
    if len(cleaned) <= 1 or min_chunk_chars <= 0:
        return cleaned

    max_merged = int(chunk_size * 1.25)
    idx = 0
    while idx < len(cleaned) and len(cleaned) >= 2:
        part = cleaned[idx]
        if len(part) >= min_chunk_chars:
            idx += 1
            continue

        can_prev = idx > 0 and len(cleaned[idx - 1]) + 2 + len(part) <= max_merged
        can_next = idx + 1 < len(cleaned) and len(part) + 2 + len(cleaned[idx + 1]) <= max_merged
        if not can_prev and not can_next:
            idx += 1
            continue

        prefer_next = idx == 0 or _is_dangling_lead_atom(part)
        if can_next and (prefer_next or not can_prev):
            cleaned[idx + 1] = f"{part}\n\n{cleaned[idx + 1]}"
            cleaned.pop(idx)
            continue
        cleaned[idx - 1] = f"{cleaned[idx - 1]}\n\n{part}"
        cleaned.pop(idx)
        idx = max(0, idx - 1)

    return cleaned


def split_text(
    text: str,
    *,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = _DEFAULT_CHUNK_OVERLAP,
    min_chunk_chars: int = 20,
) -> list[str]:
    """句级语义切分器：先按段落->完整句末标点->换行->子句无重叠拆解，再单次打包并按句首回溯重叠。"""
    if chunk_size < 50:
        raise ValueError("chunk_size 必须 >= 50。")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap 必须满足 0 <= chunk_overlap < chunk_size。")

    normalized = _normalize_text(text).strip()
    if not normalized:
        return []

    paragraphs = [_reflow_paragraph_lines(p) for p in re.split(r"\n{2,}", normalized) if p.strip()]
    stream: list[tuple[str, str]] = []
    for p_idx, para in enumerate(paragraphs):
        if not para:
            continue
        atoms = _split_segment_no_overlap(para, chunk_size)
        for a_idx, atom in enumerate(atoms):
            has_leading_newline = atom.startswith("\n")
            cleaned = atom.strip()
            if not cleaned:
                continue
            if not stream:
                sep = ""
            elif a_idx == 0 and p_idx > 0:
                sep = "\n\n"
            elif has_leading_newline:
                sep = "\n"
            else:
                sep = ""
            stream.append((sep, cleaned))

    if not stream:
        return []

    effective_overlap = min(chunk_overlap, int(chunk_size * 0.2))
    min_fresh_tail = min(100, max(min_chunk_chars, int(chunk_size * 0.22)))
    max_tail_merged = int(chunk_size * 1.2)

    merged: list[str] = []
    current: list[tuple[str, str]] = []
    fresh_start = 0

    for raw_sep, atom_text in stream:
        if len(atom_text) > chunk_size:
            if current:
                merged.append(_join_atoms(current))
                current = []
                fresh_start = 0
            merged.extend(_hard_split(atom_text, chunk_size, effective_overlap))
            continue

        if not current:
            current = [("", atom_text)]
            fresh_start = 0
            continue

        candidate_len = len(_join_atoms(current)) + len(raw_sep) + len(atom_text)
        if candidate_len <= chunk_size:
            current.append((raw_sep, atom_text))
            continue

        join_sep = "\n\n" if raw_sep == "\n\n" else (raw_sep or "")
        kept, carry = _extract_dangling_tail(
            current,
            fresh_start=fresh_start,
            join_sep=join_sep,
            next_atom_text=atom_text,
            chunk_size=chunk_size,
            min_chunk_chars=min_chunk_chars,
        )
        if carry:
            merged.append(_join_atoms(kept))
            current = [("", carry[0][1]), *carry[1:], (join_sep, atom_text)]
            fresh_start = 0
            continue

        merged.append(_join_atoms(current))
        max_fit = chunk_size - len(join_sep) - len(atom_text)
        overlap_atoms = _select_overlap_atoms(
            current[fresh_start:],
            chunk_overlap=effective_overlap,
            max_fit=max_fit,
        )
        if overlap_atoms:
            current = [*overlap_atoms, (join_sep, atom_text)]
            fresh_start = len(overlap_atoms)
        else:
            current = [("", atom_text)]
            fresh_start = 0

    if current:
        if merged and fresh_start > 0:
            fresh_atoms = current[fresh_start:]
            fresh_sep = fresh_atoms[0][0]
            fresh_text = _join_atoms([("", fresh_atoms[0][1]), *fresh_atoms[1:]])
            if len(fresh_text) < min_fresh_tail:
                candidate_merged = f"{merged[-1]}{fresh_sep}{fresh_text}"
                if len(candidate_merged) <= max_tail_merged:
                    merged[-1] = candidate_merged
                else:
                    # 无法并回上一片时，避免为了极短尾段塞入大段重复重叠前缀
                    merged.append(fresh_text)
            else:
                merged.append(_join_atoms(current))
        else:
            merged.append(_join_atoms(current))

    return _cleanup_and_merge_chunks(
        merged,
        chunk_size=chunk_size,
        min_chunk_chars=min_chunk_chars,
    )


def _is_table_row_line(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and "|" in stripped and not stripped.startswith("```")


def _split_markdown_table_lines(
    header_lines: list[str],
    data_rows: list[str],
    *,
    chunk_size: int,
    first_chunk_size: int | None = None,
    continuation_chunk_size: int | None = None,
) -> list[tuple[str, int, int]]:
    """按行拆分 Markdown 表格，确保每一个切片都完整携带表头行与分隔行上下文。"""
    header_block = "\n".join(header_lines)
    if not data_rows:
        return [(header_block, 0, 0)]

    chunks: list[tuple[str, int, int]] = []
    current_rows: list[str] = []
    row_start = 1
    current_len = len(header_block)
    first_limit = first_chunk_size if first_chunk_size is not None else chunk_size
    cont_limit = continuation_chunk_size if continuation_chunk_size is not None else chunk_size

    for idx, row in enumerate(data_rows, start=1):
        row_len = len(row) + 1
        active_limit = first_limit if not chunks else cont_limit
        if current_rows and current_len + row_len > active_limit:
            chunks.append(("\n".join([*header_lines, *current_rows]), row_start, idx - 1))
            current_rows = [row]
            row_start = idx
            current_len = len(header_block) + row_len
        else:
            current_rows.append(row)
            current_len += row_len

    if current_rows:
        chunks.append(("\n".join([*header_lines, *current_rows]), row_start, len(data_rows)))
    return chunks


def _is_heading_only_text(text: str) -> bool:
    non_empty = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return bool(non_empty) and all(_HEADING_RE.match(ln) for ln in non_empty)


def _markdown_breadcrumb(heading_stack: dict[int, str], doc_stem: str) -> str:
    if not heading_stack:
        return doc_stem
    sub_levels = [d for d in sorted(heading_stack) if d >= 2]
    levels = sub_levels if sub_levels else sorted(heading_stack)
    return " > ".join(heading_stack[d] for d in levels)


def _extract_markdown_units(
    text: str,
    filename: str,
    *,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = _DEFAULT_CHUNK_OVERLAP,
) -> list[ExtractedUnit]:
    """解析 Markdown：保留标题层级并过滤分隔线，避免标题/引导句与正文或表格分离。"""
    lines = _normalize_text(text).split("\n")
    doc_stem = Path(filename).stem
    heading_stack: dict[int, str] = {}
    last_heading_depth = 0
    section_title = doc_stem
    units: list[ExtractedUnit] = []
    text_buf: list[str] = []
    in_code_fence = False

    def current_source(extra: str = "") -> str:
        base = f"{filename} · {section_title}" if section_title != doc_stem else filename
        return f"{base} ({extra})" if extra else base

    def append_text_parts(raw: str) -> None:
        cleaned = raw.strip()
        if not cleaned or not _has_substantive_content(cleaned) or _is_heading_only_text(cleaned):
            return
        for part in split_text(cleaned, chunk_size=chunk_size, chunk_overlap=chunk_overlap):
            units.append(
                ExtractedUnit(
                    content=part,
                    title=section_title,
                    source=current_source(),
                    metadata={"section": section_title},
                )
            )

    def flush_text() -> None:
        raw = "\n".join(text_buf).strip()
        text_buf.clear()
        append_text_parts(raw)

    i = 0
    total_lines = len(lines)
    while i < total_lines:
        line = lines[i]
        stripped = line.strip()

        if _CODE_FENCE_RE.match(line):
            in_code_fence = not in_code_fence
            text_buf.append(line)
            i += 1
            continue

        if in_code_fence:
            text_buf.append(line)
            i += 1
            continue

        if _is_horizontal_rule(line):
            if text_buf and text_buf[-1].strip():
                text_buf.append("")
            i += 1
            continue

        heading = _HEADING_RE.match(stripped)
        if heading:
            depth = len(heading.group(1))
            buf_raw = "\n".join(text_buf).strip()
            buf_has_body = bool(buf_raw) and not _is_heading_only_text(buf_raw)
            if buf_has_body:
                flush_text()
            elif buf_raw and depth <= last_heading_depth:
                # 同级或更高级标题到达时，丢弃前一个无正文的孤立兄弟标题，避免污染下一节
                text_buf.clear()
            elif buf_raw and text_buf and text_buf[-1].strip():
                text_buf.append("")
            for existing_depth in list(heading_stack):
                if existing_depth >= depth:
                    del heading_stack[existing_depth]
            heading_stack[depth] = heading.group(2).strip() or doc_stem
            last_heading_depth = depth
            section_title = _markdown_breadcrumb(heading_stack, doc_stem)
            text_buf.append(line)
            i += 1
            continue

        # 检测 Markdown 表格：表头行 + 分隔行，尽量与紧邻的短标题/引导句合并到同一切片
        if (
            i + 1 < total_lines
            and _is_table_row_line(line)
            and _TABLE_SEP_RE.match(lines[i + 1])
        ):
            raw_lead = "\n".join(text_buf).strip()
            text_buf.clear()
            header_lines = [stripped, lines[i + 1].strip()]
            j = i + 2
            data_rows: list[str] = []
            while j < total_lines and _is_table_row_line(lines[j]):
                data_rows.append(lines[j].strip())
                j += 1

            lead_prefix = ""
            if raw_lead and _has_substantive_content(raw_lead):
                lead_parts = split_text(
                    raw_lead,
                    chunk_size=chunk_size,
                    chunk_overlap=chunk_overlap,
                )
                if lead_parts:
                    candidate = lead_parts[-1]
                    header_block_len = len("\n".join(header_lines))
                    min_table_need = header_block_len + (len(data_rows[0]) + 1 if data_rows else 0)
                    max_lead_chars = max(120, int(chunk_size * 0.45))
                    can_attach = (
                        len(candidate) <= max_lead_chars
                        and len(candidate) + 2 + min_table_need <= chunk_size
                    )
                    if can_attach:
                        for prev_part in lead_parts[:-1]:
                            append_text_parts(prev_part)
                        lead_prefix = candidate
                    else:
                        for part in lead_parts:
                            append_text_parts(part)

            cont_prefix = (
                f"[{section_title}]\n"
                if section_title and section_title != doc_stem and chunk_size >= 160
                else ""
            )
            first_limit = chunk_size - len(lead_prefix) - 2 if lead_prefix else chunk_size
            cont_limit = chunk_size - len(cont_prefix) if cont_prefix else chunk_size
            table_chunks = _split_markdown_table_lines(
                header_lines,
                data_rows,
                chunk_size=chunk_size,
                first_chunk_size=max(80, first_limit),
                continuation_chunk_size=max(80, cont_limit),
            )
            for t_idx, (table_chunk, row_start, row_end) in enumerate(table_chunks):
                row_label = (
                    f"表格第{row_start}-{row_end}行" if data_rows else "表格表头"
                )
                if t_idx == 0 and lead_prefix:
                    content = f"{lead_prefix}\n\n{table_chunk}"
                elif t_idx > 0 and cont_prefix and not table_chunk.startswith(cont_prefix):
                    content = f"{cont_prefix}{table_chunk}"
                else:
                    content = table_chunk
                units.append(
                    ExtractedUnit(
                        content=content,
                        title=section_title,
                        source=current_source(row_label),
                        metadata={
                            "section": section_title,
                            "kind": "markdown_table",
                            "row_start": row_start,
                            "row_end": row_end,
                        },
                    )
                )
            i = j
            continue

        text_buf.append(line)
        i += 1

    flush_text()
    return _merge_short_markdown_units(units, chunk_size=chunk_size)


def _merge_short_markdown_units(
    units: list[ExtractedUnit],
    *,
    chunk_size: int,
    intro_threshold: int = 120,
    tail_threshold: int = 100,
) -> list[ExtractedUnit]:
    """清理无效碎片，将同章节短引言并入下节，并将同节极短收尾步并入前片。"""
    cleaned = [u for u in units if u.content.strip() and _has_substantive_content(u.content)]
    if len(cleaned) <= 1:
        return cleaned

    merged: list[ExtractedUnit] = []
    idx = 0
    while idx < len(cleaned):
        curr = cleaned[idx]
        if (
            idx + 1 < len(cleaned)
            and curr.metadata.get("kind") != "markdown_table"
            and len(curr.content) < intro_threshold
        ):
            nxt = cleaned[idx + 1]
            curr_sec = str(curr.metadata.get("section") or "")
            nxt_sec = str(nxt.metadata.get("section") or "")
            curr_top = curr_sec.split(" > ")[0].strip()
            nxt_top = nxt_sec.split(" > ")[0].strip()
            same_section = bool(curr_top) and curr_top == nxt_top
            combined = f"{curr.content}\n\n{nxt.content}"
            if same_section and len(combined) <= chunk_size:
                merged.append(
                    ExtractedUnit(
                        content=combined,
                        title=nxt.title,
                        source=nxt.source,
                        metadata=dict(nxt.metadata),
                    )
                )
                idx += 2
                continue
        merged.append(curr)
        idx += 1

    # 将同小节下极短的非表格尾步（如表格后的最后一句步骤）并回上一片
    max_tail_merged = int(chunk_size * 1.15)
    final_units: list[ExtractedUnit] = []
    for unit in merged:
        if (
            final_units
            and unit.metadata.get("kind") != "markdown_table"
            and len(unit.content) < tail_threshold
        ):
            prev = final_units[-1]
            prev_sec = str(prev.metadata.get("section") or "").strip()
            unit_sec = str(unit.metadata.get("section") or "").strip()
            combined = f"{prev.content}\n\n{unit.content}"
            if prev_sec and prev_sec == unit_sec and len(combined) <= max_tail_merged:
                final_units[-1] = ExtractedUnit(
                    content=combined,
                    title=prev.title,
                    source=prev.source,
                    metadata=dict(prev.metadata),
                )
                continue
        final_units.append(unit)
    return final_units


def _format_cell(value: Any, *, max_chars: int = _DEFAULT_CELL_MAX_CHARS) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r\n", " ").replace("\n", " ").strip()
    if len(text) > max_chars:
        return text[: max_chars - 3].rstrip() + "..."
    return text


def extract_xlsx_units(
    path: Path,
    *,
    filename: str | None = None,
    max_rows_per_chunk: int = 20,
    max_sheets: int = 20,
    max_rows_per_sheet: int = 2000,
    chunk_size: int = 800,
) -> list[ExtractedUnit]:
    """按工作表与行批次切分 Excel，每个切片都显式携带表头列名与行区间上下文。"""
    try:
        openpyxl = importlib.import_module("openpyxl")
    except ModuleNotFoundError as exc:
        raise ModuleNotFoundError(
            "解析 XLSX 需要可选依赖 `openpyxl`，请执行 `uv sync --extra files`。",
            name="openpyxl",
        ) from exc

    display_name = filename or path.name
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    units: list[ExtractedUnit] = []
    try:
        for sheet_name in wb.sheetnames[:max_sheets]:
            ws = wb[sheet_name]
            headers: list[str] | None = None
            data_records: list[tuple[int, str]] = []
            for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if row_idx > max_rows_per_sheet:
                    break
                cells = [_format_cell(cell) for cell in row]
                if not any(cells):
                    continue
                if headers is None:
                    headers = [c or f"列{col_idx}" for col_idx, c in enumerate(cells, start=1)]
                    continue
                pairs: list[str] = []
                for col_idx, val in enumerate(cells):
                    if not val:
                        continue
                    col_name = headers[col_idx] if col_idx < len(headers) else f"列{col_idx + 1}"
                    pairs.append(f"{col_name}: {val}")
                if pairs:
                    data_records.append((row_idx, " | ".join(pairs)))

            if not headers or not data_records:
                continue

            header_line = f"表头：{' | '.join(headers)}"
            batch_lines: list[str] = []
            batch_start = data_records[0][0]
            batch_end = data_records[0][0]
            current_len = len(header_line)

            def flush_batch(
                *,
                _sheet: str = sheet_name,
                _header_line: str = header_line,
                _headers: list[str] = headers,
                _lines: list[str] = batch_lines,
                _start: int = batch_start,
                _end: int = batch_end,
            ) -> None:
                if not _lines:
                    return
                body = "\n".join([f"工作表：{_sheet}", _header_line, *_lines])
                units.append(
                    ExtractedUnit(
                        content=body,
                        title=f"{Path(display_name).stem} · {_sheet}",
                        source=f"{display_name} · {_sheet} (第{_start}-{_end}行)",
                        metadata={
                            "sheet": _sheet,
                            "headers": _headers,
                            "row_start": _start,
                            "row_end": _end,
                            "kind": "xlsx_table",
                        },
                    )
                )

            for row_num, formatted in data_records:
                line = f"[第{row_num}行] {formatted}"
                if batch_lines and (
                    len(batch_lines) >= max_rows_per_chunk
                    or current_len + len(line) + 1 > chunk_size
                ):
                    flush_batch(_lines=list(batch_lines), _start=batch_start, _end=batch_end)
                    batch_lines.clear()
                    batch_start = row_num
                    current_len = len(header_line)
                if not batch_lines:
                    batch_start = row_num
                batch_lines.append(line)
                batch_end = row_num
                current_len += len(line) + 1

            if batch_lines:
                flush_batch(_lines=list(batch_lines), _start=batch_start, _end=batch_end)
    finally:
        wb.close()
    return units


def _read_text_with_fallback(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_docx_units(
    path: Path,
    filename: str,
    *,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = _DEFAULT_CHUNK_OVERLAP,
) -> list[ExtractedUnit]:
    try:
        docx = importlib.import_module("docx")
    except ModuleNotFoundError as exc:
        raise ModuleNotFoundError(
            "解析 DOCX 需要可选依赖 `python-docx`，请执行 `uv sync --extra files`。",
            name="docx",
        ) from exc

    document = docx.Document(str(path))
    doc_stem = Path(filename).stem
    units: list[ExtractedUnit] = []
    paragraphs = [p.text.strip() for p in document.paragraphs if p.text and p.text.strip()]
    if paragraphs:
        joined = "\n\n".join(paragraphs)
        for part in split_text(joined, chunk_size=chunk_size, chunk_overlap=chunk_overlap):
            units.append(
                ExtractedUnit(
                    content=part,
                    title=doc_stem,
                    source=filename,
                    metadata={"kind": "docx_text"},
                )
            )

    for tbl_idx, table in enumerate(document.tables, start=1):
        rows = [
            [_format_cell(cell.text) for cell in row.cells]
            for row in table.rows
        ]
        rows = [r for r in rows if any(r)]
        if not rows:
            continue
        headers = rows[0]
        header_line = "| " + " | ".join(headers) + " |"
        sep_line = "| " + " | ".join("---" for _ in headers) + " |"
        data_lines = ["| " + " | ".join(r) + " |" for r in rows[1:]]
        for table_chunk, row_start, row_end in _split_markdown_table_lines(
            [header_line, sep_line],
            data_lines,
            chunk_size=chunk_size,
        ):
            units.append(
                ExtractedUnit(
                    content=table_chunk,
                    title=f"{doc_stem} · 表{tbl_idx}",
                    source=f"{filename} · 表{tbl_idx} (第{row_start}-{row_end}行)",
                    metadata={
                        "kind": "docx_table",
                        "table_index": tbl_idx,
                        "row_start": row_start,
                        "row_end": row_end,
                    },
                )
            )
    return units


def _normalize_heading_key(text: str) -> str:
    return re.sub(r"[\s.、:：]+", "", _normalize_text(text)).lower()


def _extract_pdf_outline_titles(reader: Any) -> set[str]:
    titles: set[str] = set()

    def walk(items: Any) -> None:
        if not items:
            return
        for item in items:
            if isinstance(item, list):
                walk(item)
                continue
            raw_title = getattr(item, "title", None)
            if isinstance(raw_title, str) and raw_title.strip():
                titles.add(_normalize_heading_key(raw_title))

    try:
        walk(getattr(reader, "outline", None))
    except Exception:
        return set()
    return titles


def _clean_pdf_page_lines(raw_text: str) -> list[str]:
    normalized = _normalize_text(raw_text)
    lines: list[str] = []
    blank_pending = False
    for raw_line in normalized.split("\n"):
        cleaned = re.sub(r"[ \t]{2,}", " ", raw_line.strip())
        if not cleaned:
            if lines:
                blank_pending = True
            continue
        if blank_pending:
            lines.append("")
            blank_pending = False
        lines.append(cleaned)
    return lines


def _pdf_line_signatures(line: str) -> tuple[str, ...]:
    num_sig = re.sub(r"\d+", "<N>", line)
    num_sig = re.sub(r"(\s+)[IVXLCDM]{1,4}$", r"\1<N>", num_sig)
    if "·" in line:
        dot_sig = re.sub(r"·.*$", "·<S>", num_sig)
        return (num_sig, dot_sig)
    return (num_sig,)


def _strip_pdf_boilerplate(pages_lines: list[list[str]]) -> list[list[str]]:
    """移除跨页重复的页眉/页脚/文档水印哈希行（保留正文与章节标题）。"""
    page_count = len(pages_lines)
    if page_count < 3:
        return pages_lines

    edge_counts: Counter[str] = Counter()
    watermark_counts: Counter[str] = Counter()

    for lines in pages_lines:
        non_empty_indices = [i for i, ln in enumerate(lines) if ln]
        edge_indices = set(non_empty_indices[:2] + non_empty_indices[-4:])
        seen_edge: set[str] = set()
        seen_wm: set[str] = set()
        for idx in non_empty_indices:
            ln = lines[idx]
            if _WATERMARK_HASH_RE.match(ln):
                seen_wm.add(ln)
            if idx in edge_indices:
                seen_edge.update(_pdf_line_signatures(ln))
        edge_counts.update(seen_edge)
        watermark_counts.update(seen_wm)

    edge_threshold = max(3, int(page_count * 0.4))
    repeated_edges = {sig for sig, cnt in edge_counts.items() if cnt >= edge_threshold}
    repeated_watermarks = {wm for wm, cnt in watermark_counts.items() if cnt >= 2}

    cleaned_pages: list[list[str]] = []
    for lines in pages_lines:
        non_empty_indices = [i for i, ln in enumerate(lines) if ln]
        edge_indices = set(non_empty_indices[:2] + non_empty_indices[-4:])
        out: list[str] = []
        for idx, ln in enumerate(lines):
            if not ln:
                if out and out[-1] != "":
                    out.append("")
                continue
            if ln in repeated_watermarks:
                continue
            if idx in edge_indices and any(sig in repeated_edges for sig in _pdf_line_signatures(ln)):
                continue
            out.append(ln)
        while out and out[-1] == "":
            out.pop()
        cleaned_pages.append(out)
    return cleaned_pages


def _detect_pdf_heading(line: str, outline_titles: set[str]) -> tuple[int, str] | None:
    """识别 PDF 中的多级编号标题、中文章节标题以及命中书签大纲的一级标题。"""
    cleaned = line.strip()
    if not cleaned or len(cleaned) > 64:
        return None
    if cleaned[-1] in _SENTENCE_END_CHARS or cleaned[-1] in {"，", ","}:
        return None

    md = _HEADING_RE.match(cleaned)
    if md:
        return len(md.group(1)), md.group(2).strip()

    multi = _MULTI_LEVEL_HEADING_RE.match(cleaned)
    if multi and re.search(r"[\u4e00-\u9fffA-Za-z]", multi.group(2)):
        depth = len(multi.group(1).split("."))
        return depth, cleaned

    chapter = _CHINESE_CHAPTER_RE.match(cleaned)
    if chapter:
        return 1, cleaned

    single = _SINGLE_LEVEL_HEADING_RE.match(cleaned)
    if single and outline_titles and _normalize_heading_key(cleaned) in outline_titles:
        return 1, cleaned
    return None


def _split_section_with_breadcrumb(
    raw_text: str,
    *,
    breadcrumb: str,
    chunk_size: int,
    chunk_overlap: int,
) -> list[str]:
    """同章节内切分：仅 1 片时保留自然标题；多片时为续片注入章节面包屑上下文。"""
    parts = split_text(raw_text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
    if len(parts) <= 1 or not breadcrumb:
        return parts

    prefix = f"[{breadcrumb}]\n"
    inner_size = chunk_size - len(prefix)
    if inner_size < 120:
        return parts

    inner_overlap = min(chunk_overlap, inner_size - 1)
    resized = split_text(raw_text, chunk_size=inner_size, chunk_overlap=inner_overlap)
    if len(resized) <= 1:
        return resized

    heading_leaf = breadcrumb.split(" > ")[-1].strip()
    result: list[str] = []
    for idx, chunk in enumerate(resized):
        if idx == 0 or chunk.startswith(heading_leaf) or chunk.startswith(f"[{breadcrumb}]"):
            result.append(chunk)
        else:
            result.append(f"{prefix}{chunk}")
    return result


def _replace_html_breaks(line: str) -> str:
    """将 pymupdf4llm 表格单元格内的 <br> 转为自然换行/空格（中文之间直接衔接，英文或粗体标签留空格）。"""
    if "<br" not in line.lower():
        return line

    def _join_pair(match: re.Match[str]) -> str:
        left, right = match.group(1), match.group(2)
        if (
            (left.isascii() and left.isalnum())
            or (right.isascii() and right.isalnum())
            or left in "*`:"
            or right in "*`"
        ):
            return f"{left} {right}"
        return f"{left}{right}"

    cleaned = line
    while True:
        updated = re.sub(r"([^\n<])<br\s*/?>([^\n>])", _join_pair, cleaned, flags=re.IGNORECASE)
        if updated == cleaned:
            break
        cleaned = updated
    cleaned = _HTML_BR_RE.sub(" ", cleaned)
    return re.sub(r"[ \t]{2,}", " ", cleaned)


def _unwrap_heading_bold(line: str) -> str:
    stripped = line.strip()
    match = _HEADING_RE.match(stripped)
    if not match:
        return line
    hashes, inner = match.group(1), match.group(2).strip()
    if inner.startswith("**") and inner.endswith("**") and inner.count("**") == 2 and len(inner) > 4:
        inner = inner[2:-2].strip()
    return f"{hashes} {inner}"


def _split_simple_table_cells(row: str) -> list[str]:
    stripped = row.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _cleanup_markdown_table_block(table_lines: list[str]) -> list[str]:
    """清理 pymupdf4llm 提取表格中的空表头残留与首列为空的拆分续行。"""
    if len(table_lines) < 2:
        return []
    header_line, sep_line = table_lines[0], table_lines[1]
    data_rows = [ln for ln in table_lines[2:] if ln.strip()]
    if not data_rows:
        return []

    col_count = len(_split_simple_table_cells(header_line))
    non_empty_rows: list[str] = []
    for row in data_rows:
        cells = _split_simple_table_cells(row)
        if any(cells):
            non_empty_rows.append(row)
    if not non_empty_rows:
        return []

    merged_rows: list[str] = []
    i = 0
    while i < len(non_empty_rows):
        curr = non_empty_rows[i]
        curr_cells = _split_simple_table_cells(curr)
        if (
            i + 1 < len(non_empty_rows)
            and col_count >= 2
            and len(curr_cells) == col_count
            and not curr_cells[0]
            and any(curr_cells[1:])
        ):
            nxt_cells = _split_simple_table_cells(non_empty_rows[i + 1])
            if len(nxt_cells) == col_count and nxt_cells[0]:
                joined = [nxt_cells[0]]
                for col_idx in range(1, col_count):
                    top, bottom = curr_cells[col_idx], nxt_cells[col_idx]
                    if top and bottom:
                        joined.append(f"{top} {bottom}")
                    else:
                        joined.append(top or bottom)
                merged_rows.append("| " + " | ".join(joined) + " |")
                i += 2
                continue
        merged_rows.append(curr)
        i += 1

    return [header_line, sep_line, *merged_rows]


def _clean_pymupdf_markdown_page(raw_md: str) -> str:
    """规范化 pymupdf4llm 单页 Markdown：修部首、清水印、转 <br>、解标题粗体、清理残缺表格。"""
    normalized = _normalize_text(raw_md)
    raw_lines = [ln.rstrip() for ln in normalized.split("\n")]
    out: list[str] = []
    i = 0
    total = len(raw_lines)
    while i < total:
        line = raw_lines[i]
        stripped = line.strip()
        if not stripped:
            if out and out[-1] != "":
                out.append("")
            i += 1
            continue
        if _WATERMARK_HASH_RE.match(stripped):
            i += 1
            continue
        if (
            i + 1 < total
            and _is_table_row_line(line)
            and _TABLE_SEP_RE.match(raw_lines[i + 1])
        ):
            block = [_replace_html_breaks(stripped), raw_lines[i + 1].strip()]
            j = i + 2
            while j < total and _is_table_row_line(raw_lines[j]):
                block.append(_replace_html_breaks(raw_lines[j].strip()))
                j += 1
            cleaned_block = _cleanup_markdown_table_block(block)
            if cleaned_block:
                out.extend(cleaned_block)
            i = j
            continue

        cleaned = _unwrap_heading_bold(_replace_html_breaks(line))
        out.append(cleaned)
        i += 1

    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


def _attach_pdf_page_metadata(
    units: list[ExtractedUnit],
    cleaned_pages: list[str],
    filename: str,
) -> list[ExtractedUnit]:
    """按切片首尾实质行回溯所在 PDF 页码范围，补齐 page_start/page_end 与 source 页码标签。"""
    doc_stem = Path(filename).stem
    page_norms = [
        re.sub(r"\s+", "", pg)
        for pg in cleaned_pages
    ]

    def find_page(probe: str, min_page_idx: int) -> int | None:
        compact = re.sub(r"[\s#*`>|\[\]]+", "", probe)
        if len(compact) < 4:
            return None
        snippet = compact[:24]
        for idx in range(min_page_idx, len(page_norms)):
            if snippet in re.sub(r"[#*`>|\[\]]+", "", page_norms[idx]):
                return idx
        return None

    enriched: list[ExtractedUnit] = []
    cursor = 0
    for unit in units:
        body = unit.content
        if body.startswith("[") and "]\n" in body:
            body = body.split("]\n", 1)[1]
        lines = [ln.strip() for ln in body.splitlines() if ln.strip() and not _TABLE_SEP_RE.match(ln)]
        first_idx = None
        for probe_line in lines[:3]:
            first_idx = find_page(probe_line, cursor)
            if first_idx is not None:
                break
        if first_idx is None:
            for probe_line in lines[:3]:
                first_idx = find_page(probe_line, 0)
                if first_idx is not None:
                    break
        start_idx = first_idx if first_idx is not None else cursor
        end_idx = start_idx
        if len(lines) >= 2:
            last_idx = find_page(lines[-1], start_idx)
            if last_idx is not None:
                end_idx = last_idx
        cursor = start_idx

        page_start = start_idx + 1
        page_end = max(page_start, end_idx + 1)
        page_label = f"第{page_start}页" if page_start == page_end else f"第{page_start}-{page_end}页"

        meta = dict(unit.metadata)
        meta["page"] = page_start
        meta["page_start"] = page_start
        meta["page_end"] = page_end
        if meta.get("kind") != "markdown_table":
            meta["kind"] = "pdf_toc" if str(meta.get("section") or "").strip() == "目录" else "pdf_section"

        title = unit.title
        if title and title != doc_stem and not title.startswith(f"{doc_stem} · "):
            title = f"{doc_stem} · {title}"
        elif not title:
            title = doc_stem

        source = unit.source or filename
        if source.endswith(")"):
            source = f"{source[:-1]} · {page_label})"
        else:
            source = f"{source} ({page_label})"

        enriched.append(
            ExtractedUnit(
                content=unit.content,
                title=title,
                source=source,
                metadata=meta,
            )
        )
    return enriched


def _extract_pdf_units_with_pymupdf4llm(
    path: Path,
    filename: str,
    *,
    pymupdf4llm_mod: Any,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = _DEFAULT_CHUNK_OVERLAP,
) -> list[ExtractedUnit]:
    """使用 pymupdf4llm 将 PDF 转为带表格/标题结构的 Markdown，再复用 Markdown 切片管线。"""
    pages_raw = pymupdf4llm_mod.to_markdown(
        str(path),
        page_chunks=True,
        header=False,
        footer=False,
    )
    cleaned_pages = [
        _clean_pymupdf_markdown_page(str(page.get("text") or ""))
        for page in pages_raw
    ]
    combined_md = "\n\n".join(pg for pg in cleaned_pages if pg.strip())
    if not combined_md.strip():
        return []
    units = _extract_markdown_units(
        combined_md,
        filename,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )
    return _attach_pdf_page_metadata(units, cleaned_pages, filename)


def _extract_pdf_units_with_pypdf(
    path: Path,
    filename: str,
    *,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = _DEFAULT_CHUNK_OVERLAP,
) -> list[ExtractedUnit]:
    """回退解析器（未安装 pymupdf4llm 时启用）：使用 pypdf 跨页流式解析 PDF。"""
    try:
        pypdf = importlib.import_module("pypdf")
    except ModuleNotFoundError as exc:
        raise ModuleNotFoundError(
            "解析 PDF 需要可选依赖 `pymupdf4llm` 或 `pypdf`，请执行 `uv sync --extra files`。",
            name="pypdf",
        ) from exc

    doc_stem = Path(filename).stem
    reader = pypdf.PdfReader(str(path))
    outline_titles = _extract_pdf_outline_titles(reader)

    raw_pages_lines: list[list[str]] = []
    for page in reader.pages:
        text = ""
        try:
            text = (page.extract_text(extraction_mode="layout") or "").strip()
        except Exception:
            text = ""
        if not text:
            text = (page.extract_text() or "").strip()
        raw_pages_lines.append(_clean_pdf_page_lines(text))

    cleaned_pages = _strip_pdf_boilerplate(raw_pages_lines)
    units: list[ExtractedUnit] = []
    heading_stack: dict[int, str] = {}
    buf_lines: list[tuple[int, str]] = []
    buf_has_body = False
    buf_is_toc = False

    def current_breadcrumb() -> str:
        if not heading_stack:
            return ""
        return " > ".join(heading_stack[d] for d in sorted(heading_stack))

    def flush_section(*, breadcrumb: str, is_toc: bool) -> None:
        nonlocal buf_lines, buf_has_body, buf_is_toc
        text_lines = [ln for _, ln in buf_lines]
        while text_lines and text_lines[0] == "":
            text_lines.pop(0)
        while text_lines and text_lines[-1] == "":
            text_lines.pop()
        raw_text = "\n".join(text_lines).strip()
        pages = [pg for pg, ln in buf_lines if ln]
        buf_lines = []
        buf_has_body = False
        buf_is_toc = False
        if not raw_text or not pages:
            return

        page_start, page_end = min(pages), max(pages)
        page_label = f"第{page_start}页" if page_start == page_end else f"第{page_start}-{page_end}页"
        section_label = "目录" if is_toc else breadcrumb
        source = (
            f"{filename} · {section_label} ({page_label})"
            if section_label
            else f"{filename} · {page_label}"
        )
        title = f"{doc_stem} · {section_label}" if section_label else doc_stem
        chunks = _split_section_with_breadcrumb(
            raw_text,
            breadcrumb=section_label,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        for chunk in chunks:
            units.append(
                ExtractedUnit(
                    content=chunk,
                    title=title,
                    source=source,
                    metadata={
                        "kind": "pdf_toc" if is_toc else "pdf_section",
                        "page": page_start,
                        "page_start": page_start,
                        "page_end": page_end,
                        "section": section_label,
                    },
                )
            )

    for page_num, lines in enumerate(cleaned_pages, start=1):
        non_empty = [ln for ln in lines if ln]
        if not non_empty:
            continue
        is_toc_page = bool(_TOC_TITLE_RE.match(non_empty[0]))
        if is_toc_page:
            if buf_lines:
                flush_section(breadcrumb=current_breadcrumb(), is_toc=buf_is_toc)
            buf_lines = [(page_num, ln) for ln in lines]
            buf_has_body = True
            buf_is_toc = True
            flush_section(breadcrumb="目录", is_toc=True)
            continue

        for ln in lines:
            if not ln:
                if buf_lines and buf_lines[-1][1] != "":
                    buf_lines.append((page_num, ""))
                continue

            detected = _detect_pdf_heading(ln, outline_titles)
            if detected is not None:
                depth, heading_text = detected
                if buf_lines and buf_has_body:
                    flush_section(breadcrumb=current_breadcrumb(), is_toc=buf_is_toc)
                for existing_depth in list(heading_stack):
                    if existing_depth >= depth:
                        del heading_stack[existing_depth]
                heading_stack[depth] = heading_text
                if buf_lines and buf_lines[-1][1] != "":
                    buf_lines.append((page_num, ""))
                buf_lines.append((page_num, heading_text))
                continue

            buf_lines.append((page_num, ln))
            buf_has_body = True

        # 页间保留空行分隔，避免不同页的独立短行粘连
        if buf_lines and buf_lines[-1][1] != "":
            buf_lines.append((page_num, ""))

    if buf_lines:
        flush_section(breadcrumb=current_breadcrumb(), is_toc=buf_is_toc)
    return units


def _extract_pdf_units(
    path: Path,
    filename: str,
    *,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = _DEFAULT_CHUNK_OVERLAP,
) -> list[ExtractedUnit]:
    """解析 PDF：优先使用 pymupdf4llm（结构化 Markdown + 表格还原），缺失依赖时回退 pypdf。"""
    try:
        pymupdf4llm_mod = importlib.import_module("pymupdf4llm")
    except ModuleNotFoundError:
        return _extract_pdf_units_with_pypdf(
            path,
            filename,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
    return _extract_pdf_units_with_pymupdf4llm(
        path,
        filename,
        pymupdf4llm_mod=pymupdf4llm_mod,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )


def extract_document_units(
    path: Path,
    filename: str,
    *,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = _DEFAULT_CHUNK_OVERLAP,
    max_rows_per_chunk: int = 20,
) -> list[ExtractedUnit]:
    """统一文档解析与切片入口（支持 .txt / .md / .pdf / .docx / .xlsx）。"""
    ext = Path(filename).suffix.lower() or path.suffix.lower()
    if ext == ".xlsx":
        return extract_xlsx_units(
            path,
            filename=filename,
            max_rows_per_chunk=max_rows_per_chunk,
            chunk_size=max(chunk_size, _DEFAULT_CHUNK_SIZE),
        )
    if ext == ".pdf":
        return _extract_pdf_units(path, filename, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
    if ext == ".docx":
        return _extract_docx_units(path, filename, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
    if ext == ".md":
        return _extract_markdown_units(
            _read_text_with_fallback(path),
            filename,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
    if ext == ".txt":
        raw_text = _read_text_with_fallback(path)
        doc_stem = Path(filename).stem
        return [
            ExtractedUnit(
                content=part,
                title=doc_stem,
                source=filename,
                metadata={"kind": "text"},
            )
            for part in split_text(raw_text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        ]
    raise ValueError(f"UNSUPPORTED_FILE_TYPE: 不支持的文件扩展名 '{ext}'。")
