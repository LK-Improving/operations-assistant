from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from core.context import AgentState

_CITATION_TOKEN_RE = re.compile(r"\[(S(?:[a-fA-F0-9]{10}|\d+))\]")
_HEX_ID_RE = re.compile(r"^S[a-fA-F0-9]{10}$")
_NUM_ID_RE = re.compile(r"^S(\d+)$")


def make_citation_id(tenant_id: str, chunk_id: str) -> str:
    """生成跨轮稳定且绑定租户的内部引用 ID：S + 10 位小写十六进制。"""
    digest = hashlib.sha256(f"{tenant_id}:{chunk_id}".encode()).hexdigest()
    return f"S{digest[:10]}"


class CitationItemDTO(BaseModel):
    """面向前端 ui_blocks.citations 的单条引用 DTO（严禁夹带未验证引用）。"""

    id: str  # 展示角标，如 S1
    citation_id: str = ""  # 内部稳定 ID，如 S1a2b3c4d5e
    doc_id: str = ""
    chunk_id: str = ""
    title: str
    source: str = ""
    excerpt: str = ""
    content: str = ""
    score: float | None = None


class CitationsView(BaseModel):
    """单轮作用域引用投影（与 OperationsView 对齐，绑定 run_id 防跨轮串台）。"""

    items: list[CitationItemDTO] = Field(default_factory=list)
    invalid_citations: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class CitationValidationResult:
    cleaned_answer: str
    used_items: list[CitationItemDTO]
    invalid_citations: list[str]
    changed: bool


def _current_turn_messages(messages: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    start = -1
    for idx, msg in enumerate(messages):
        if msg.get("role") == "user":
            start = idx
    if start < 0:
        return []
    return list(messages[start + 1 :])


def extract_turn_search_hits(messages: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """严格从最后一条 user 消息之后的本轮 tool 回执中提取并去重知识库命中列表。"""
    turn_msgs = _current_turn_messages(messages)
    dedup: dict[str, dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []

    for msg in turn_msgs:
        if msg.get("role") != "tool" or msg.get("name") != "search_knowledge_base":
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
        results = payload.get("results")
        if not isinstance(results, list):
            continue
        for row in results:
            if not isinstance(row, dict):
                continue
            chunk_id = str(row.get("chunk_id") or "").strip()
            citation_id = str(row.get("citation_id") or "").strip()
            key = chunk_id or citation_id
            if not key or key in dedup:
                continue
            entry = dict(row)
            dedup[key] = entry
            ordered.append(entry)

    # 在当前轮内分配稳定的连续角标 S1..Sn
    assigned: list[dict[str, Any]] = []
    for idx, entry in enumerate(ordered, start=1):
        entry["marker"] = f"S{idx}"
        assigned.append(entry)
    return assigned


def _row_to_citation_dto(row: dict[str, Any], marker: str) -> CitationItemDTO:
    full_content = str(row.get("content") or row.get("snippet") or "")
    snippet = str(row.get("snippet") or full_content[:220])
    raw_score = row.get("score")
    score = float(raw_score) if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool) else None
    return CitationItemDTO(
        id=marker,
        citation_id=str(row.get("citation_id") or ""),
        doc_id=str(row.get("doc_id") or ""),
        chunk_id=str(row.get("chunk_id") or ""),
        title=str(row.get("title") or row.get("source") or f"参考来源 {marker}"),
        source=str(row.get("source") or ""),
        excerpt=snippet[:240],
        content=full_content,
        score=round(score, 6) if score is not None else None,
    )


def validate_and_remap_citations(
    answer: str,
    allowed_hits: Sequence[dict[str, Any]],
) -> CitationValidationResult:
    """严格校验回答中的引用角标：仅保留本轮真实检索命中的 [S...] ID，剥离幻觉角标。"""
    if not _CITATION_TOKEN_RE.search(answer):
        return CitationValidationResult(
            cleaned_answer=answer,
            used_items=[],
            invalid_citations=[],
            changed=False,
        )

    by_hex: dict[str, tuple[str, dict[str, Any]]] = {}
    by_marker: dict[str, dict[str, Any]] = {}
    for idx, row in enumerate(allowed_hits, start=1):
        marker = str(row.get("marker") or f"S{idx}").upper()
        by_marker[marker] = row
        cid = str(row.get("citation_id") or "").strip()
        if cid:
            by_hex[cid.lower()] = (marker, row)

    used_order: list[str] = []
    invalid: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        token = match.group(1)
        if _HEX_ID_RE.match(token):
            found = by_hex.get(token.lower())
            if found is None:
                if token not in invalid:
                    invalid.append(token)
                return ""
            marker, _row = found
            if marker not in used_order:
                used_order.append(marker)
            return f"[{marker}]"

        num_match = _NUM_ID_RE.match(token)
        if num_match:
            marker = f"S{int(num_match.group(1))}"
            if marker not in by_marker:
                if token not in invalid:
                    invalid.append(token)
                return ""
            if marker not in used_order:
                used_order.append(marker)
            return f"[{marker}]"
        return match.group(0)

    cleaned = _CITATION_TOKEN_RE.sub(_replace, answer)
    # 清理剥离幻觉角标后产生的多余空白（保留换行结构）
    cleaned = re.sub(r"[ \t]+([，。；：、,.!?;:])", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    used_items = [_row_to_citation_dto(by_marker[m], m) for m in used_order]
    return CitationValidationResult(
        cleaned_answer=cleaned,
        used_items=used_items,
        invalid_citations=invalid,
        changed=cleaned != answer,
    )


def project_turn_citations(
    state: AgentState,
    *,
    run_id: str | None = None,
) -> CitationsView:
    """单轮引用投影：仅读取当前轮 search_knowledge_base 回执及当前回答中的已验证角标。"""
    recorded_invalid: list[str] = []
    stored = state.data.get("turn_invalid_citations")
    if isinstance(stored, dict) and (run_id is None or stored.get("run_id") == run_id):
        raw_items = stored.get("items")
        if isinstance(raw_items, list):
            recorded_invalid = [str(x) for x in raw_items if str(x)]

    turn_hits = extract_turn_search_hits(state.messages)
    if not turn_hits:
        # 若本轮根本没有知识库检索回执，即使回答中残留伪造角标也不生成任何来源胶囊
        validation = validate_and_remap_citations(state.final_answer, [])
        merged_invalid = list(dict.fromkeys([*recorded_invalid, *validation.invalid_citations]))
        return CitationsView(items=[], invalid_citations=merged_invalid)

    validation = validate_and_remap_citations(state.final_answer, turn_hits)
    merged_invalid = list(dict.fromkeys([*recorded_invalid, *validation.invalid_citations]))
    # 若正文标注了有效角标，只展示正文引用的来源胶囊；否则若工具已命中但模型漏标，保留本轮全部有效回执
    if validation.used_items:
        return CitationsView(
            items=validation.used_items,
            invalid_citations=merged_invalid,
        )
    fallback_items = [
        _row_to_citation_dto(row, str(row.get("marker") or f"S{idx}"))
        for idx, row in enumerate(turn_hits, start=1)
    ]
    return CitationsView(
        items=fallback_items,
        invalid_citations=merged_invalid,
    )
