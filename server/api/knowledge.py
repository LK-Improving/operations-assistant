from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from domain.knowledge.models import (
    KnowledgeBaseDTO,
    KnowledgeDocumentDTO,
    KnowledgeEvalCaseInputDTO,
    KnowledgeEvalPresetResponseDTO,
    KnowledgeEvalResponseDTO,
    KnowledgeSearchResponseDTO,
    KnowledgeStatsDTO,
)
from domain.knowledge.service import KnowledgeError, KnowledgeService
from server.dependencies import ContainerDep, RuntimeContextDep

router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"])

_UPLOAD_CHUNK_SIZE = 64 * 1024


class CreateKnowledgeBaseRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    allowed_roles: list[str] = Field(default_factory=list)


class UpdateKnowledgeBaseRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=1000)


class KnowledgeSearchRequest(BaseModel):
    kb_id: str | None = None
    query: str = Field(..., min_length=1, max_length=1000)
    top_k: int = Field(default=5, ge=1, le=20)
    include_indexed: bool = False
    use_rerank: bool | None = None


class KnowledgeEvaluateRequest(BaseModel):
    kb_id: str | None = None
    top_k: int = Field(default=5, ge=1, le=20)
    include_indexed: bool = False
    use_rerank: bool | None = None
    cases: list[KnowledgeEvalCaseInputDTO] = Field(..., min_length=1, max_length=30)


def _require_service(container: ContainerDep) -> KnowledgeService:
    svc = container.knowledge_service
    if svc is None or not getattr(svc, "is_started", False):
        raise HTTPException(
            status_code=503,
            detail={
                "error": "RAG_UNAVAILABLE",
                "message": "知识库服务未启用或尚未完成初始化（请在 .env 设置 ENABLED_EXTENSIONS=rag 并重启服务）。",
            },
        )
    return svc


def _raise_http(exc: KnowledgeError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"error": exc.code, "message": exc.message},
    )


def _parse_roles_form(raw: str | None) -> list[str]:
    if not raw or not raw.strip():
        return []
    text = raw.strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed if str(item).strip()]
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"error": "INVALID_DOCUMENT_ROLES", "message": "allowed_roles JSON 格式无效。"},
            ) from exc
    return [part.strip() for part in text.split(",") if part.strip()]


@router.post("/bases", response_model=KnowledgeBaseDTO, status_code=201)
async def create_knowledge_base(
    body: CreateKnowledgeBaseRequest,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> KnowledgeBaseDTO:
    svc = _require_service(container)
    try:
        return await svc.create_kb(
            ctx,
            name=body.name,
            description=body.description,
            allowed_roles=body.allowed_roles,
        )
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.post("/bases/{kb_id}", response_model=KnowledgeBaseDTO)
async def update_knowledge_base(
    kb_id: str,
    body: UpdateKnowledgeBaseRequest,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> KnowledgeBaseDTO:
    svc = _require_service(container)
    try:
        return await svc.update_kb(
            ctx,
            kb_id,
            name=body.name,
            description=body.description,
        )
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.get("/stats", response_model=KnowledgeStatsDTO)
async def get_knowledge_stats(
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> KnowledgeStatsDTO:
    svc = _require_service(container)
    try:
        return await svc.get_stats(ctx)
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.get("/bases")
async def list_knowledge_bases(
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    svc = _require_service(container)
    try:
        items = await svc.list_kbs(ctx)
        return {"count": len(items), "bases": [item.model_dump() for item in items]}
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.get("/bases/{kb_id}", response_model=KnowledgeBaseDTO)
async def get_knowledge_base(
    kb_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> KnowledgeBaseDTO:
    svc = _require_service(container)
    try:
        return await svc.get_kb(ctx, kb_id)
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.delete("/bases/{kb_id}")
async def delete_knowledge_base(
    kb_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
    force: Annotated[bool, Query(description="为 true 时级联删除库内全部文档与向量")] = False,
) -> dict[str, Any]:
    svc = _require_service(container)
    try:
        return await svc.delete_kb(ctx, kb_id, force=force)
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.post(
    "/bases/{kb_id}/documents",
    response_model=KnowledgeDocumentDTO,
    status_code=201,
)
async def upload_knowledge_document(
    kb_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
    file: Annotated[UploadFile, File(description="待入库文档（txt/md/pdf/docx/xlsx）")],
    title: Annotated[str | None, Form(description="可选文档标题")] = None,
    allowed_roles: Annotated[
        str | None,
        Form(description="可选可见角色（逗号分隔或 JSON 数组；不传继承知识库设置）"),
    ] = None,
) -> KnowledgeDocumentDTO:
    svc = _require_service(container)
    if not ctx.has_role("admin"):
        await file.close()
        raise HTTPException(
            status_code=403,
            detail={
                "error": "KNOWLEDGE_ADMIN_REQUIRED",
                "message": "权限不足：上传知识库文档仅限 admin 角色。",
            },
        )

    max_bytes = svc.max_upload_bytes
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            part = await file.read(_UPLOAD_CHUNK_SIZE)
            if not part:
                break
            total += len(part)
            if total > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail={
                        "error": "KB_FILE_TOO_LARGE",
                        "message": f"上传文件超过同步解析上限（最大 {svc.max_upload_mb:g} MB）。",
                    },
                )
            chunks.append(part)
    finally:
        await file.close()

    if total == 0:
        raise HTTPException(
            status_code=400,
            detail={"error": "EMPTY_FILE", "message": "上传文件不能为空。"},
        )

    try:
        return await svc.upload_document(
            ctx,
            kb_id=kb_id,
            filename=file.filename or "unnamed_document.txt",
            content_type=file.content_type,
            data=b"".join(chunks),
            title=title,
            allowed_roles=_parse_roles_form(allowed_roles),
        )
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.get("/bases/{kb_id}/documents")
async def list_knowledge_documents(
    kb_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
    status: str | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    svc = _require_service(container)
    try:
        docs = await svc.list_documents(ctx, kb_id, status=status, q=q)
        return {"count": len(docs), "documents": [d.model_dump() for d in docs]}
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.get("/documents/{doc_id}", response_model=KnowledgeDocumentDTO)
async def get_knowledge_document(
    doc_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> KnowledgeDocumentDTO:
    svc = _require_service(container)
    try:
        return await svc.get_document(ctx, doc_id)
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.get("/documents/{doc_id}/chunks")
async def list_document_chunks(
    doc_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    svc = _require_service(container)
    try:
        return await svc.list_chunks(ctx, doc_id, limit=limit, offset=offset)
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.post("/documents/{doc_id}/publish", response_model=KnowledgeDocumentDTO)
async def publish_knowledge_document(
    doc_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> KnowledgeDocumentDTO:
    svc = _require_service(container)
    try:
        return await svc.publish_document(ctx, doc_id)
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.post("/documents/{doc_id}/disable", response_model=KnowledgeDocumentDTO)
async def disable_knowledge_document(
    doc_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> KnowledgeDocumentDTO:
    svc = _require_service(container)
    try:
        return await svc.disable_document(ctx, doc_id)
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.post("/documents/{doc_id}/retry", response_model=KnowledgeDocumentDTO)
async def retry_knowledge_document(
    doc_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> KnowledgeDocumentDTO:
    svc = _require_service(container)
    try:
        return await svc.retry_document(ctx, doc_id)
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.delete("/documents/{doc_id}")
async def delete_knowledge_document(
    doc_id: str,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> dict[str, Any]:
    svc = _require_service(container)
    try:
        return await svc.delete_document(ctx, doc_id)
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.post("/search", response_model=KnowledgeSearchResponseDTO)
async def search_knowledge(
    body: KnowledgeSearchRequest,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> KnowledgeSearchResponseDTO:
    svc = _require_service(container)
    try:
        return await svc.search_debug(
            ctx,
            query=body.query,
            kb_id=body.kb_id,
            top_k=body.top_k,
            include_indexed=body.include_indexed,
            use_rerank=body.use_rerank,
        )
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.get("/eval-presets", response_model=KnowledgeEvalPresetResponseDTO)
async def get_knowledge_eval_presets(
    container: ContainerDep,
    ctx: RuntimeContextDep,
    kb_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=20)] = 8,
) -> KnowledgeEvalPresetResponseDTO:
    svc = _require_service(container)
    try:
        return await svc.suggest_eval_presets(ctx, kb_id=kb_id, limit=limit)
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc


@router.post("/evaluate", response_model=KnowledgeEvalResponseDTO)
async def evaluate_knowledge_retrieval(
    body: KnowledgeEvaluateRequest,
    container: ContainerDep,
    ctx: RuntimeContextDep,
) -> KnowledgeEvalResponseDTO:
    svc = _require_service(container)
    try:
        return await svc.evaluate_retrieval(
            ctx,
            cases=body.cases,
            kb_id=body.kb_id,
            top_k=body.top_k,
            include_indexed=body.include_indexed,
            use_rerank=body.use_rerank,
        )
    except KnowledgeError as exc:
        raise _raise_http(exc) from exc
