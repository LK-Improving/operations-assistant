from __future__ import annotations

import secrets
from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from config.settings import Settings
from core.context import RuntimeContext
from domain.db import create_domain_db_resources
from domain.metrics.models import ChannelDailyMetricORM, DailyMetricORM
from domain.metrics.service import MetricsError, MetricsService
from server.app import create_app
from tests.metrics_helpers import SAMPLE_METRICS_CSV, create_seeded_metrics_service


@pytest.mark.asyncio
async def test_metrics_idempotent_import_and_decimal_weighted_conversion(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'metrics.db').as_posix()}"
    anchor = date(2026, 12, 20)
    db, svc = await create_seeded_metrics_service(db_url, tenant_id="tenant-a", today=anchor)
    try:
        # 第二次重复导入必须幂等，不增加行数
        res2 = await svc.import_csv_file(
            tenant_id="tenant-a",
            ingested_by="test-seed",
            csv_path=SAMPLE_METRICS_CSV,
            anchor_date=anchor,
            data_source_label="SQLite",
        )
        assert res2.imported_days == 31
        assert res2.imported_channel_rows == 124
        async with db.session_factory() as session:
            d_cnt = (
                await session.execute(select(func.count()).select_from(DailyMetricORM))
            ).scalar_one()
            c_cnt = (
                await session.execute(select(func.count()).select_from(ChannelDailyMetricORM))
            ).scalar_one()
        assert d_cnt == 31 and c_cnt == 124

        # 缺失基线日（最早一天）DoD/YoY 均为 None；超范围日期 found=False
        ctx_a = RuntimeContext(tenant_id="tenant-a", roles=("user",))
        earliest = await svc.get_overview(ctx_a, date_param="2026-11-20")
        assert earliest.found is True
        assert earliest.gmv_change_pct is None
        assert earliest.conversion_change_pp is None
        assert earliest.yoy_gmv_change_pct is None

        missing = await svc.get_overview(ctx_a, date_param="2020-01-01")
        assert missing.found is False
        assert missing.gmv_yuan is None

        # 租户隔离：tenant-b 看不到 tenant-a 数据
        ctx_b = RuntimeContext(tenant_id="tenant-b", roles=("admin",))
        b_over = await svc.get_overview(ctx_b)
        assert b_over.found is False
        b_trend = await svc.get_trend(ctx_b, days=30)
        assert b_trend.points == []

        # 区间加权转化率验证（严禁日转化率算术平均）
        trend = await svc.get_trend(ctx_a, days=7)
        assert len(trend.points) == 7
        tot_uv = sum(p.visitors for p in trend.points)
        tot_buyers = sum(p.paying_buyers for p in trend.points)
        expected_weighted = round(tot_buyers / tot_uv * 100, 2)
        assert trend.summary.weighted_conversion_pct == expected_weighted
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_reimport_replaces_only_supplied_days_for_one_tenant() -> None:
    anchor = date(2026, 12, 20)
    db, svc = await create_seeded_metrics_service("sqlite+aiosqlite:///:memory:", today=anchor)
    try:
        rows = SAMPLE_METRICS_CSV.read_bytes().splitlines()
        for tenant, data in [("tenant-b", rows[-4:]), ("tenant-a", rows[-1:])]:
            await svc.import_csv_bytes(
                tenant_id=tenant, ingested_by="test", anchor_date=anchor,
                csv_bytes=b"\n".join([rows[0], *data]),
            )
        ctx = RuntimeContext(tenant_id="tenant-a")
        daily = await svc.get_overview(ctx, date_param="今天")
        channels = await svc.get_channels(ctx, date_param="今天")
        assert channels.visitors == daily.visitors == 1200
        assert len(channels.channels) == 1
        assert len((await svc.get_channels(ctx, date_param="昨天")).channels) == 4
        other = RuntimeContext(tenant_id="tenant-b")
        assert len((await svc.get_channels(other, date_param="今天")).channels) == 4
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_metrics_weighted_vs_arithmetic_mean(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'weighted.db').as_posix()}"
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=db_url,
        llm_mock_mode=True,
        tracing_enabled=False,
        checkpoint_backend="memory",
        enabled_extensions="",
    )
    db = create_domain_db_resources(settings)
    await db.create_tables_for_tests()
    svc = MetricsService(db, app_env="test", today_fn=lambda: date(2026, 12, 2))
    csv_data = (
        "metric_date,channel,visitors,paying_buyers,paid_orders,gmv_amount,cancelled_amount,test_order_amount,refund_amount,net_gmv_amount\n"
        "2026-12-01,自然流量,100,50,50,5000.00,0.00,0.00,0.00,5000.00\n"
        "2026-12-02,自然流量,9900,99,99,9900.00,0.00,0.00,0.00,9900.00\n"
    ).encode()
    try:
        await svc.import_csv_bytes(tenant_id="tenant-a", ingested_by="admin", csv_bytes=csv_data)
        res = await svc.get_trend(
            RuntimeContext(tenant_id="tenant-a"),
            start_date="2026-12-01",
            end_date="2026-12-02",
        )
        # 算术平均=(50%+1%)/2=25.5%，加权=(50+99)/(100+9900)=1.49%
        assert res.summary.weighted_conversion_pct == 1.49
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_metrics_csv_validation_errors(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'val.db').as_posix()}"
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=db_url,
        llm_mock_mode=True,
        tracing_enabled=False,
        checkpoint_backend="memory",
        enabled_extensions="",
    )
    db = create_domain_db_resources(settings)
    await db.create_tables_for_tests()
    svc = MetricsService(db, app_env="test")
    try:
        # 净成交额不一致
        bad_net = (
            "metric_date,channel,visitors,paying_buyers,paid_orders,gmv_amount,cancelled_amount,test_order_amount,refund_amount,net_gmv_amount\n"
            "2026-12-01,自然流量,100,10,10,1000.00,100.00,50.00,50.00,999.00\n"
        ).encode()
        with pytest.raises(MetricsError) as exc1:
            await svc.import_csv_bytes(tenant_id="tenant-a", ingested_by="a", csv_bytes=bad_net)
        assert exc1.value.code == "METRICS_CONSISTENCY_ERROR"

        # 买家 > 访客
        bad_buyers = (
            "metric_date,channel,visitors,paying_buyers,paid_orders,gmv_amount,cancelled_amount,test_order_amount,refund_amount,net_gmv_amount\n"
            "2026-12-01,自然流量,10,20,20,1000.00,0.00,0.00,0.00,1000.00\n"
        ).encode()
        with pytest.raises(MetricsError) as exc2:
            await svc.import_csv_bytes(tenant_id="tenant-a", ingested_by="a", csv_bytes=bad_buyers)
        assert exc2.value.code == "METRICS_CONSISTENCY_ERROR"

        # 缺必填列
        with pytest.raises(MetricsError) as exc3:
            await svc.import_csv_bytes(tenant_id="tenant-a", ingested_by="a", csv_bytes=b"a,b\n1,2\n")
        assert exc3.value.code == "METRICS_VALIDATION_ERROR"
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_metrics_api_rbac_sanitized_status_and_mock_blocked(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    secret_db_url = f"sqlite+aiosqlite:///{(tmp_path / 'api_secret_name.db').as_posix()}"
    db, svc = await create_seeded_metrics_service(secret_db_url, tenant_id="tenant-a")
    app = create_app(jwt_settings, metrics_service=svc)
    user_hdr = {"Authorization": f"Bearer {sign_token(tenant_id='tenant-a', tenant_roles=['user'])}"}
    admin_hdr = {"Authorization": f"Bearer {sign_token(tenant_id='tenant-a', tenant_roles=['admin'])}"}
    csv_bytes = SAMPLE_METRICS_CSV.read_bytes()
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
        ):
            status_resp = await client.get("/api/v1/metrics/status", headers=user_hdr)
            assert status_resp.status_code == 200
            status_body = status_resp.json()
            assert status_body["connected"] is True
            assert status_body["dialect"] == "sqlite"
            assert status_body["total_days"] == 31
            assert "sqlite+aiosqlite" not in status_resp.text
            assert "api_secret_name.db" not in status_resp.text
            assert "本地模拟数据" not in status_resp.text

            overview_resp = await client.get("/api/v1/metrics/overview", headers=user_hdr)
            assert overview_resp.status_code == 200
            assert overview_resp.json()["found"] is True

            channels_resp = await client.get("/api/v1/metrics/channels?date=今天", headers=user_hdr)
            assert channels_resp.status_code == 200
            ch_body = channels_resp.json()
            assert ch_body["found"] is True
            assert len(ch_body["channels"]) == 4
            assert ch_body["conversion_analysis"]["status"] == "ok"

            # 非 admin 导入严格 403
            denied = await client.post(
                "/api/v1/metrics/import",
                headers=user_hdr,
                files={"file": ("metrics.csv", csv_bytes, "text/csv")},
            )
            assert denied.status_code == 403
            assert denied.json()["detail"]["error"] == "METRICS_ADMIN_REQUIRED"

            # admin 导入成功
            allowed = await client.post(
                "/api/v1/metrics/import",
                headers=admin_hdr,
                files={"file": ("metrics.csv", csv_bytes, "text/csv")},
            )
            assert allowed.status_code == 200
            assert allowed.json()["imported_days"] == 31
    finally:
        await db.dispose()

    # AUTH_MODE=mock 固定 guest 角色同样拦截 /import
    token = secrets.token_urlsafe(32)
    mock_settings = jwt_settings.model_copy(
        update={
            "app_env": "test",
            "auth_mode": "mock",
            "auth_mock_token": SecretStr(token),
            "database_url": secret_db_url,
        }
    )
    db2, svc2 = await create_seeded_metrics_service(secret_db_url, tenant_id="default")
    app2 = create_app(mock_settings, metrics_service=svc2)
    try:
        async with (
            app2.router.lifespan_context(app2),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app2),
                base_url="http://test",
                headers={"Authorization": f"Bearer {token}"},
            ) as client,
        ):
            assert (await client.get("/api/v1/metrics/status")).status_code == 200
            r = await client.post(
                "/api/v1/metrics/import",
                files={"file": ("metrics.csv", csv_bytes, "text/csv")},
            )
            assert r.status_code == 403
    finally:
        await db2.dispose()
