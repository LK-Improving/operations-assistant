from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import Field

from config.settings import PROJECT_ROOT, Settings, get_settings
from core.checkpoint import BaseCheckpointStore, create_checkpoint_store
from core.context import RuntimeContext
from core.engine import GraphEngine
from core.llm import LLMClient
from core.observability import Tracer
from core.prompts import PromptManager
from core.registry import ToolRegistry, registry
from domain.bootstrap import build_business_assembly
from domain.db import DomainDBResources, create_domain_db_resources
from server.auth import create_dev_login_provider, create_identity_provider
from server.chat import router as chat_router
from server.dependencies import ServiceContainer, get_runtime_context
from server.middleware import (
    BaseSessionCancelManager,
    BaseSessionLockManager,
    IdentityMiddleware,
    InMemorySessionCancelManager,
    InMemorySessionLockManager,
    SessionConcurrencyLockMiddleware,
)
from server.resume import router as resume_router
from server.usage import RunUsageTracker, build_tracked_tracer


def _load_project_dotenv() -> None:
    """将根目录 .env 中尚未设置的变量注入进程环境（override=False，绝不覆盖显式环境变量）。"""
    env_path = PROJECT_ROOT / ".env"
    if not env_path.is_file():
        return
    with contextlib.suppress(ImportError):
        from dotenv import load_dotenv

        load_dotenv(env_path, override=False)


def _register_knowledge_search_tool(target_registry: ToolRegistry, kb_service: Any) -> str:
    """绑定 M2 知识库检索工具（隐藏 ctx，物理/逻辑强制仅查 published 文档）。"""

    @target_registry.register_tool(
        name="search_knowledge_base",
        description=(
            "执行已发布运营知识库混合检索（BM25 + 真实语义向量 + RRF 融合），"
            "自动按当前租户与角色隔离。返回带 marker（S1..Sn）、citation_id（S+10位hex）、"
            "title、source、snippet 的依据片段。"
        ),
        roles=["guest", "user", "admin"],
        tags=["rag", "knowledge", "read"],
    )
    async def search_knowledge_base(
        ctx: RuntimeContext,
        query: Annotated[str, Field(min_length=1, description="自然语言检索问题或关键词")],
        top_k: Annotated[
            int,
            Field(ge=1, le=10, description="最多返回条数（超过系统硬上限会自动截断）"),
        ] = 5,
        use_rerank: Annotated[
            bool | None,
            Field(description="是否启用精排器（不传则跟随系统默认配置）"),
        ] = None,
    ) -> dict[str, Any]:
        return await kb_service.search_published_for_agent(
            ctx,
            query=query,
            top_k=top_k,
            use_rerank=use_rerank,
        )

    return "search_knowledge_base"


def create_app(
    settings: Settings | None = None,
    *,
    mock_mode: bool | None = None,
    checkpoint_store: BaseCheckpointStore | None = None,
    tracer: Tracer | None = None,
    lock_manager: BaseSessionLockManager | None = None,
    cancel_manager: BaseSessionCancelManager | None = None,
    llm_client: LLMClient | None = None,
    files_store: Any = None,
    knowledge_service: Any = None,
    metrics_service: Any = None,
    report_service: Any = None,
    business_service: Any = None,
    auto_create_tables: bool = False,
) -> FastAPI:
    """构建 FastAPI 服务实例（支持生产 uvicorn 启动与单测依赖注入）。"""
    effective_settings = settings or get_settings()
    prompts = PromptManager(effective_settings.prompts_path)
    resolved_mock_mode = (
        effective_settings.llm_mock_mode if mock_mode is None else mock_mode
    )
    store = checkpoint_store or create_checkpoint_store(effective_settings)
    usage_tracker = RunUsageTracker()
    obs_tracer = tracer or build_tracked_tracer(effective_settings, usage_tracker)
    session_locks = lock_manager or InMemorySessionLockManager()
    session_cancels = cancel_manager or InMemorySessionCancelManager()

    # 按需安全加载 extensions/（rag 由 M2 KnowledgeService 统一接管双 Qdrant 视图与 DB 预热 BM25，避免重复建客户端）
    enabled_exts = effective_settings.enabled_extensions_list
    rag_enabled = "rag" in enabled_exts
    other_exts = [ext for ext in enabled_exts if ext != "rag"]

    extension_manager: Any = None
    if other_exts:
        try:
            from extensions.loader import load_enabled_extensions

            extension_manager = load_enabled_extensions(
                effective_settings,
                registry,
                prompts=prompts,
                tracer=obs_tracer,
                names=other_exts,
            )
        except ImportError:
            extension_manager = None

    domain_db: DomainDBResources | None = None
    need_domain_db = (
        metrics_service is None
        or report_service is None
        or business_service is None
        or (knowledge_service is None and rag_enabled)
    )
    if need_domain_db:
        domain_db = create_domain_db_resources(effective_settings)

    active_metrics_service: Any = metrics_service
    if active_metrics_service is None and domain_db is not None:
        from domain.metrics.service import MetricsService

        active_metrics_service = MetricsService(
            domain_db,
            app_env=effective_settings.app_env,
            llm_mock_mode=resolved_mock_mode,
            rag_enabled=rag_enabled,
        )

    active_report_service: Any = report_service
    if active_report_service is None and domain_db is not None:
        from domain.reports.service import OpsReportService

        active_report_service = OpsReportService(
            domain_db,
            checkpoint_store=store,
        )

    active_business_service: Any = business_service
    if active_business_service is None and domain_db is not None:
        from domain.business.service import BusinessDataService

        active_business_service = BusinessDataService(domain_db)

    active_kb_service: Any = knowledge_service
    owns_kb_service = False
    if active_kb_service is None and rag_enabled and domain_db is not None and settings is not None:
        with contextlib.suppress(ImportError):
            from domain.knowledge.service import KnowledgeService

            active_kb_service = KnowledgeService(domain_db)
            owns_kb_service = True

    registered_kb_tool_name: str | None = None
    registered_metrics_tools: tuple[str, ...] = ()
    registered_report_tools: tuple[str, ...] = ()
    registered_business_tools: tuple[str, ...] = ()

    assembly = build_business_assembly(mock_mode=resolved_mock_mode)
    if llm_client is None:
        llm = LLMClient.from_settings(
            effective_settings,
            mock_mode=resolved_mock_mode,
            mock_handler=assembly.mock_handler,
        )
    else:
        llm = llm_client
    engine = GraphEngine(
        assembly.graph,
        llm=llm,
        registry=registry,
        prompts=prompts,
        max_steps=effective_settings.engine_max_steps,
        fallback_prompt_name=assembly.fallback_prompt_name,
        checkpoint_store=store,
        tracer=obs_tracer,
        before_run_hooks=(
            extension_manager.context.before_run_hooks if extension_manager is not None else None
        ),
        after_run_hooks=(
            extension_manager.context.after_run_hooks if extension_manager is not None else None
        ),
    )

    container = ServiceContainer(
        settings=effective_settings,
        prompts=prompts,
        llm=llm,
        checkpoint_store=store,
        tracer=obs_tracer,
        engine=engine,
        lock_manager=session_locks,
        cancel_manager=session_cancels,
        extension_manager=extension_manager,
        usage_tracker=usage_tracker,
        knowledge_service=active_kb_service,
        metrics_service=active_metrics_service,
        report_service=active_report_service,
        business_service=active_business_service,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        nonlocal active_kb_service, owns_kb_service
        nonlocal registered_kb_tool_name, registered_metrics_tools, registered_report_tools, registered_business_tools
        if settings is None:
            _load_project_dotenv()
            if active_kb_service is None and rag_enabled and domain_db is not None:
                with contextlib.suppress(ImportError):
                    from domain.knowledge.service import KnowledgeService

                    active_kb_service = KnowledgeService(domain_db)
                    owns_kb_service = True
                    container.knowledge_service = active_kb_service
        provider = create_identity_provider(effective_settings)
        dev_login_provider = create_dev_login_provider(effective_settings)
        application.state.container = container
        prompts.reload()
        await store.initialize(auto_create_tables=auto_create_tables)
        if domain_db is not None and auto_create_tables:
            await domain_db.create_tables_for_tests()
        if active_metrics_service is not None:
            from domain.tools.metrics import register_metrics_tools

            registered_metrics_tools = register_metrics_tools(registry, active_metrics_service)
        if active_report_service is not None:
            from domain.tools.reports import register_report_tools

            registered_report_tools = register_report_tools(registry, active_report_service)
        if active_business_service is not None:
            from domain.tools.business import register_business_tools

            registered_business_tools = register_business_tools(registry, active_business_service)
        if extension_manager is not None:
            await extension_manager.startup()
        if active_kb_service is not None:
            await active_kb_service.startup()
            registered_kb_tool_name = _register_knowledge_search_tool(registry, active_kb_service)
        container.identity_provider = provider
        container.dev_login_provider = dev_login_provider
        try:
            yield
        finally:
            container.identity_provider = None
            container.dev_login_provider = None
            if registered_kb_tool_name is not None:
                registry.unregister_tool(registered_kb_tool_name)
                registered_kb_tool_name = None
            for tool_name in registered_metrics_tools:
                registry.unregister_tool(tool_name)
            registered_metrics_tools = ()
            for tool_name in registered_report_tools:
                registry.unregister_tool(tool_name)
            registered_report_tools = ()
            for tool_name in registered_business_tools:
                registry.unregister_tool(tool_name)
            registered_business_tools = ()
            if active_kb_service is not None and (owns_kb_service or knowledge_service is not None):
                await active_kb_service.shutdown()
                if owns_kb_service and settings is None:
                    container.knowledge_service = None
                    active_kb_service = None
                    owns_kb_service = False
            if domain_db is not None:
                await domain_db.dispose()
            if extension_manager is not None:
                await extension_manager.shutdown()
            await store.close()
            obs_tracer.close()

    application = FastAPI(
        title="lk-agent-runtime API Server",
        version="0.2.0",
        description="轻量自研图编排 Agent 服务：SSE 流式对话、Checkpoint 持久化、人工审批恢复与同会话并发锁。",
        lifespan=lifespan,
    )
    application.state.container = container
    if files_store is not None:
        application.state.files_store = files_store

    # 注册纯 ASGI 同会话并发锁中间件（不缓冲 SSE，且全流式生命周期持锁）
    application.add_middleware(
        SessionConcurrencyLockMiddleware,
        lock_manager=session_locks,
        wait_seconds=effective_settings.session_lock_wait_seconds,
    )

    # Starlette 后注册的中间件先执行，拒绝未认证请求时不触碰会话锁。
    application.add_middleware(IdentityMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Session-Id"],
    )
    protected = [Depends(get_runtime_context)]
    errors = {401: {"description": "缺少或无效的 Bearer 凭证"}}
    application.include_router(chat_router, dependencies=protected, responses=errors)
    application.include_router(resume_router, dependencies=protected, responses=errors)

    # 安全挂载文件上传子路由：若 extensions/files 被裁剪删除，自动跳过不报 ImportError
    with contextlib.suppress(ImportError):
        from server.api.files import router as files_router

        application.include_router(files_router, dependencies=protected, responses=errors)

    # 安全挂载数据表管理与多表 JOIN 试查子路由（依赖 extensions/files，裁剪后自动跳过）
    with contextlib.suppress(ImportError):
        from server.api.datasets import router as datasets_router

        application.include_router(datasets_router, dependencies=protected, responses=errors)

    # 安全挂载 M2 知识库管理与检索调试子路由（全路由强制 Bearer 认证）
    with contextlib.suppress(ImportError):
        from server.api.knowledge import router as knowledge_router

        application.include_router(knowledge_router, dependencies=protected, responses=errors)

    # 挂载 M3a 运营指标与数据源状态子路由（全路由强制 Bearer 认证）
    with contextlib.suppress(ImportError):
        from server.api.metrics import router as metrics_router

        application.include_router(metrics_router, dependencies=protected, responses=errors)

    # 挂载 M4 运营复盘报告只读查询子路由（全路由强制 Bearer 认证）
    with contextlib.suppress(ImportError):
        from server.api.reports import router as reports_router

        application.include_router(reports_router, dependencies=protected, responses=errors)

    # 挂载 PostgreSQL 核心业务管理子路由（订单/明细/退款/商品/用户，全路由强制 Bearer 认证）
    with contextlib.suppress(ImportError):
        from server.api.business import router as business_router

        application.include_router(business_router, dependencies=protected, responses=errors)

    # 仅在 dev/test 且显式启用 AUTH_DEV_LOGIN_ENABLED=true 时挂载本机登录签发路由
    if effective_settings.auth_dev_login_enabled and effective_settings.app_env in {"dev", "test"}:
        from server.api.auth import router as dev_auth_router

        application.include_router(dev_auth_router)

    @application.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return application


# 供 `uv run uvicorn server.app:app --reload` 直接加载的默认 ASGI 实例
app = create_app()
