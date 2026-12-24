from __future__ import annotations

from datetime import date
from pathlib import Path

from config.settings import Settings
from domain.db import DomainDBResources, create_domain_db_resources
from domain.metrics.service import MetricsService, shanghai_today

SAMPLE_METRICS_CSV = (
    Path(__file__).resolve().parents[1] / "scripts" / "samples" / "ops_metrics_30d.csv"
)


async def create_seeded_metrics_service(
    database_url: str,
    *,
    tenant_id: str = "tenant-a",
    today: date | None = None,
    data_source_label: str = "SQLite",
) -> tuple[DomainDBResources, MetricsService]:
    """为单元测试创建已建表并灌入 ops_metrics_30d.csv 的真实 SQLite MetricsService。"""
    anchor = today or shanghai_today()
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=database_url,
        llm_mock_mode=True,
        tracing_enabled=False,
        checkpoint_backend="memory",
        enabled_extensions="",
    )
    db = create_domain_db_resources(settings)
    await db.create_tables_for_tests()
    service = MetricsService(
        db,
        app_env="test",
        llm_mock_mode=True,
        rag_enabled=False,
        today_fn=lambda: anchor,
    )
    await service.import_csv_file(
        tenant_id=tenant_id,
        ingested_by="test-seed",
        csv_path=SAMPLE_METRICS_CSV,
        anchor_date=anchor,
        data_source_label=data_source_label,
    )
    return db, service
