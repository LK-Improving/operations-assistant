from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from config.settings import Settings
from core.checkpoint import MemoryCheckpointStore
from core.context import AgentState, RuntimeContext
from core.registry import ToolRegistry
from domain.analysis.evidence import trusted_answer
from domain.analysis.security import detect_internal_leak
from domain.business.service import BusinessDataService
from domain.business.sql_guard import BusinessSQLSecurityError, prepare_tenant_scoped_sql
from domain.db import create_domain_db_resources
from domain.tables_view import project_turn_tables
from domain.tools.business import register_business_tools
from server.app import create_app


def test_sql_guard_enforces_whitelist_and_tenant_scoping() -> None:
    prepared = prepare_tenant_scoped_sql(
        """
        WITH r_agg AS (
            SELECT order_id, SUM(refund_amount) AS ref_amt
            FROM refunds
            WHERE refund_status = 'approved'
            GROUP BY order_id
        )
        SELECT u.username, o.order_id, o.paid_amount, COALESCE(r.ref_amt, 0) AS ref_amt
        FROM users u
        JOIN orders o ON u.user_id = o.user_id
        LEFT JOIN r_agg r ON o.order_id = r.order_id
        WHERE u.username = '吴敏强'
        ORDER BY o.order_date DESC
        LIMIT 5
        """,
        dialect="postgresql",
    )
    assert set(prepared.tables_queried) == {"users", "orders", "refunds"}
    assert "biz_users" in prepared.executable_sql
    assert ":__tenant_id" in prepared.executable_sql
    assert "NOT MATERIALIZED" in prepared.executable_sql
    assert "biz_users" not in prepared.logical_sql
    assert "__tenant_id" not in prepared.logical_sql

    # 攻击用例必须全部被拦截
    attacks = [
        "SELECT * FROM biz_users",
        "SELECT * FROM agent_checkpoints",
        "SELECT * FROM kb_documents",
        "SELECT * FROM public.biz_users",
        "SELECT * FROM pg_catalog.pg_tables",
        "SELECT * FROM information_schema.tables",
        "WITH users AS (SELECT * FROM biz_users) SELECT * FROM users",
        "WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM t) SELECT * FROM t",
        "DELETE FROM orders WHERE order_id = 'ORD000001'",
        "SELECT * FROM users; DROP TABLE biz_users",
        "SELECT pg_sleep(5) FROM users",
        "SELECT current_setting('is_superuser') FROM users",
        "SELECT * FROM users WHERE user_id = :__tenant_id",
        "SELECT * FROM users FOR UPDATE",
    ]
    for bad_sql in attacks:
        with pytest.raises(BusinessSQLSecurityError):
            prepare_tenant_scoped_sql(bad_sql, dialect="postgresql")


@pytest.mark.asyncio
async def test_business_service_seed_query_rbac_and_tenant_isolation(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'biz.db').as_posix()}"
    settings = Settings(_env_file=None, app_env="test", database_url=db_url, llm_mock_mode=True)
    db = create_domain_db_resources(settings)
    await db.create_tables_for_tests()
    try:
        svc = BusinessDataService(db)
        ctx_a = RuntimeContext(tenant_id="tenant-a", user_id="admin", roles=("admin",))
        ctx_user_a = RuntimeContext(tenant_id="tenant-a", user_id="ops1", roles=("user",))
        ctx_guest_a = RuntimeContext(tenant_id="tenant-a", user_id="g1", roles=("guest",))
        ctx_b = RuntimeContext(tenant_id="tenant-b", user_id="boss", roles=("admin",))

        seeded = await svc.seed_ecommerce(ctx_a, seed=20261224, user_count=60, order_count=120)
        assert seeded["counts"]["users"] == 60
        assert seeded["counts"]["products"] == 120
        assert seeded["counts"]["orders"] == 120
        assert seeded["counts"]["order_items"] >= 120

        # 幂等重跑不重复写入
        seeded2 = await svc.seed_ecommerce(ctx_a, seed=20261224, user_count=60, order_count=120)
        assert seeded2["created_tables"] == []
        assert len(seeded2["skipped_tables"]) == 5

        # 注册 AI 工具并验证 RBAC 与租户隔离
        reg = ToolRegistry()
        register_business_tools(reg, svc)
        assert reg.get_openai_tools(ctx_guest_a) == []
        assert [t["function"]["name"] for t in reg.get_openai_tools(ctx_user_a)] == [
            "query_business_db"
        ]
        denied = await reg.execute_tool(
            "query_business_db", {"sql": "SELECT COUNT(*) AS cnt FROM users"}, ctx_guest_a
        )
        assert denied.permission_denied

        ok_res = await reg.execute_tool(
            "query_business_db",
            {
                "sql": (
                    "SELECT u.user_id, u.username, COUNT(o.order_id) AS order_cnt, "
                    "ROUND(SUM(o.paid_amount), 2) AS total_spent "
                    "FROM users u JOIN orders o ON u.user_id = o.user_id "
                    "GROUP BY u.user_id, u.username ORDER BY total_spent DESC LIMIT 5"
                )
            },
            ctx_user_a,
        )
        assert ok_res.ok
        payload = json.loads(ok_res.content)
        assert payload["ok"] is True
        assert payload["row_count"] > 0
        assert payload["columns"] == ["user_id", "username", "order_cnt", "total_spent"]

        # 跨租户隔离：tenant-b 查询只能看到 0 条记录
        b_res = await reg.execute_tool(
            "query_business_db",
            {"sql": "SELECT COUNT(*) AS cnt FROM users"},
            ctx_b,
        )
        assert json.loads(b_res.content)["rows"] == [{"cnt": 0}]

        # 验证 evidence 守卫放行与 TablePreviewView 投影及安全防泄漏
        state = AgentState(
            messages=[
                {"role": "user", "content": "哪个商品销售额最高"},
                {"role": "tool", "name": "query_business_db", "content": ok_res.content},
            ]
        )
        assert trusted_answer(state.messages) is None
        preview = project_turn_tables(state)
        assert len(preview.tables) == 1
        assert preview.tables[0].filename == "系统业务数据库"
        assert detect_internal_leak("我调用了 query_business_db 查询 biz_users") is not None
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_business_http_api_crud_facets_detail_import_and_isolation(
    tmp_path: Path,
    jwt_settings: Settings,
    sign_token: Callable[..., str],
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'biz_api.db').as_posix()}"
    settings = jwt_settings.model_copy(update={"database_url": db_url})
    db = create_domain_db_resources(settings)
    await db.create_tables_for_tests()
    biz_svc = BusinessDataService(db)
    app = create_app(
        settings=settings,
        mock_mode=True,
        checkpoint_store=MemoryCheckpointStore(),
        business_service=biz_svc,
    )
    admin_a = {
        "Authorization": f"Bearer {sign_token(sub='admin', tenant_id='tenant-a', tenant_roles=['admin'])}"
    }
    admin_b = {
        "Authorization": f"Bearer {sign_token(sub='boss', tenant_id='tenant-b', tenant_roles=['admin'])}"
    }
    guest_a = {
        "Authorization": f"Bearer {sign_token(sub='g', tenant_id='tenant-a', tenant_roles=['guest'])}"
    }

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            # 初始状态为空
            st0 = (await client.get("/api/v1/business/status", headers=admin_a)).json()
            assert st0["initialized"] is False and st0["total_records"] == 0

            # guest 禁止 seed 与 import
            assert (await client.post("/api/v1/business/seed", headers=guest_a)).status_code == 403

            # 通过 service 小批量种子数据以加快单测速度，再校验 HTTP 查询/枚举/详情/导入
            await biz_svc.seed_ecommerce(
                RuntimeContext(tenant_id="tenant-a", user_id="admin", roles=("admin",)),
                seed=20261224,
                user_count=40,
                order_count=80,
            )

            st1 = (await client.get("/api/v1/business/status", headers=admin_a)).json()
            assert st1["initialized"] is True and st1["counts"]["orders"] == 80

            # 订单多条件筛选 + 排序 + 分页
            q_resp = await client.post(
                "/api/v1/business/orders/query",
                headers=admin_a,
                json={
                    "page": 1,
                    "page_size": 10,
                    "sort_by": "paid_amount",
                    "sort_dir": "desc",
                    "filters": [{"column": "order_status", "op": "eq", "value": "paid"}],
                },
            )
            assert q_resp.status_code == 200
            q_body = q_resp.json()
            assert q_body["total_filtered_rows"] > 0
            assert all(r["order_status"] == "paid" for r in q_body["rows"])

            # 分类字段枚举统计
            f_resp = await client.post(
                "/api/v1/business/orders/facets",
                headers=admin_a,
                json={"columns": ["order_status", "channel"]},
            )
            assert f_resp.status_code == 200
            assert sum(x["count"] for x in f_resp.json()["facets"]["order_status"]) == 80

            # 单条订单详情（含关联客户、商品明细与退款）
            first_order_id = q_body["rows"][0]["order_id"]
            d_resp = await client.get(
                f"/api/v1/business/orders/{first_order_id}", headers=admin_a
            )
            assert d_resp.status_code == 200
            d_body = d_resp.json()
            assert d_body["record"]["order_id"] == first_order_id
            assert d_body["related"]["customer"] is not None
            assert len(d_body["related"]["items"]) >= 1

            # 跨租户隔离：tenant-b 查状态为 0、查 tenant-a 订单详情返回 404
            assert (await client.get("/api/v1/business/status", headers=admin_b)).json()[
                "total_records"
            ] == 0
            assert (
                await client.get(f"/api/v1/business/orders/{first_order_id}", headers=admin_b)
            ).status_code == 404

            # CSV 增量导入更新用户表
            csv_data = (
                "user_id,username,city,region,member_level,signup_date,acquisition_channel\n"
                "U99999,测试用户甲,上海,华东,钻石,2026-12-20,自然搜索\n"
            ).encode()
            imp_resp = await client.post(
                "/api/v1/business/users/import",
                headers=admin_a,
                files={"file": ("users_extra.csv", csv_data, "text/csv")},
            )
            assert imp_resp.status_code == 201
            assert imp_resp.json()["imported_rows"] == 1
            u_detail = await client.get("/api/v1/business/users/U99999", headers=admin_a)
            assert u_detail.status_code == 200
            assert u_detail.json()["record"]["username"] == "测试用户甲"
    finally:
        await db.dispose()
