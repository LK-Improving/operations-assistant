from __future__ import annotations

import logging

from extensions.files.models import (
    AttachmentKind,
    AttachmentRef,
    FilesConfig,
    contains_inline_base64,
)
from extensions.files.storage import FileStore, TableBusyError, normalize_table_alias
from extensions.files.table_query import (
    ReadOnlySQLViolationError,
    TableMemoryExceededError,
    TableQueryTimeoutError,
    TableSource,
    execute_readonly_multi_table_query,
    execute_readonly_table_query,
    validate_readonly_sql,
)
from extensions.files.tools import register_file_tools
from extensions.loader import ExtensionContext

EXTENSION_NAME = "files"
EXTENSION_VERSION = "0.2.0"

logger = logging.getLogger("agent.extensions.files")


def setup(ext_ctx: ExtensionContext) -> FileStore:
    """扩展装配入口：初始化沙箱 FileStore 并注册只读表格/文档/图片引用工具。"""
    config = FilesConfig.from_env()
    store = FileStore(config)
    tool_names = register_file_tools(ext_ctx.registry, store)
    ext_ctx.metadata["files_store"] = store
    ext_ctx.metadata["files_tools"] = tool_names
    logger.info(
        "files 扩展已加载（upload_dir=%s, max_upload_mb=%d, table_hard_max_rows=%d, tools=%s）",
        config.upload_path,
        config.max_upload_mb,
        config.table_hard_max_rows,
        tool_names,
    )
    return store


async def startup(ext_ctx: ExtensionContext) -> None:
    """启动期刷新 .env 配置（uvicorn 在 lifespan 中才 load_dotenv），并可选执行过期附件清理。"""
    store = ext_ctx.metadata.get("files_store")
    if isinstance(store, FileStore):
        refreshed = FilesConfig.from_env()
        store.config = refreshed
        store.base_dir = refreshed.upload_path
        store.base_dir.mkdir(parents=True, exist_ok=True)
        logger.info(
            "files 扩展启动配置已刷新（upload_dir=%s, max_upload_mb=%d, max_zip_mb=%d, max_table_rows=%d）",
            store.base_dir,
            refreshed.max_upload_mb,
            refreshed.max_zip_uncompressed_bytes // (1024 * 1024),
            refreshed.max_table_rows,
        )
        if refreshed.auto_cleanup_on_startup:
            report = store.cleanup_expired(dry_run=False)
            logger.info("files 扩展启动期清理完成：%s", report)


async def shutdown(ext_ctx: ExtensionContext) -> None:
    """扩展卸载钩子：注销全部文件类工具。"""
    tool_names = ext_ctx.metadata.pop("files_tools", [])
    for name in tool_names:
        ext_ctx.registry.unregister_tool(name)


__all__ = [
    "EXTENSION_NAME",
    "EXTENSION_VERSION",
    "AttachmentKind",
    "AttachmentRef",
    "FileStore",
    "FilesConfig",
    "ReadOnlySQLViolationError",
    "TableBusyError",
    "TableMemoryExceededError",
    "TableQueryTimeoutError",
    "TableSource",
    "contains_inline_base64",
    "execute_readonly_multi_table_query",
    "execute_readonly_table_query",
    "normalize_table_alias",
    "register_file_tools",
    "setup",
    "shutdown",
    "startup",
    "validate_readonly_sql",
]
