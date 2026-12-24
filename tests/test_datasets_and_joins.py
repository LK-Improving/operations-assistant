from __future__ import annotations

import importlib.util
import json
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from config.settings import Settings
from core.checkpoint import MemoryCheckpointStore
from core.context import RuntimeContext
from core.registry import ToolRegistry
from extensions.files import (
    FilesConfig,
    FileStore,
    ReadOnlySQLViolationError,
    TableSource,
    execute_readonly_multi_table_query,
    register_file_tools,
)
from extensions.files.ecommerce_seed import (
    ECOMMERCE_DATASET_GROUP,
    generate_ecommerce_tables,
    seed_ecommerce_into_store,
)
from server.app import create_app


@pytest.mark.asyncio
async def test_multi_table_join_ecommerce_and_sqlite_fallback(tmp_path: Path) -> None:
    cfg = FilesConfig(upload_dir=str(tmp_path / "mt_u"))
    store = FileStore(cfg)
    ctx = RuntimeContext(tenant_id="tenant-a", user_id="admin", roles=("admin",))
    refs, skipped = seed_ecommerce_into_store(store, ctx)
    assert len(refs) == 5 and skipped == []

    # 幂等重复调用不会重复创建
    refs2, skipped2 = seed_ecommerce_into_store(store, ctx)
    assert len(refs2) == 5 and set(skipped2) == {"users", "products", "orders", "order_items", "refunds"}

    by_alias = {str(r.metadata["table_alias"]): r for r in refs}
    sources = [
        TableSource(alias=a, path=store._blob_path_for_ref(by_alias[a]))
        for a in ("users", "products", "orders", "order_items", "refunds")
    ]

    # 防扇出验证：orders.paid_amount 应等于 order_items 按 order_id 聚合后的总额
    sql_check = (
        "WITH item_agg AS ("
        "  SELECT order_id, ROUND(SUM(line_amount), 2) AS items_sum FROM order_items GROUP BY order_id"
        ") "
        "SELECT COUNT(*) AS mismatch_cnt FROM orders o "
        "JOIN item_agg ia ON o.order_id = ia.order_id "
        "WHERE ABS(o.paid_amount - ia.items_sum) > 0.05"
    )
    expected_primary_engine = "duckdb" if importlib.util.find_spec("duckdb") is not None else "sqlite_readonly"
    res_duck = execute_readonly_multi_table_query(sources, sql_check, config=cfg, prefer_duckdb=True)
    assert res_duck["engine"] == expected_primary_engine
    assert res_duck["rows"] == [{"mismatch_cnt": 0}]
    assert res_duck["table_aliases"] == ["users", "products", "orders", "order_items", "refunds"]

    # 未挂载的表别名必须被严格拦截
    with pytest.raises(ReadOnlySQLViolationError):
        execute_readonly_multi_table_query(
            sources[:2],
            "SELECT * FROM orders LIMIT 5",
            config=cfg,
        )

    # 零重依赖 sqlite_readonly 多表 JOIN 降级验证（小样本）
    mini = generate_ecommerce_tables(seed=7, user_count=30, order_count=80)
    mini_sources = []
    for alias, fname, data in mini[:3]:
        p = tmp_path / fname
        p.write_bytes(data)
        mini_sources.append(TableSource(alias=alias, path=p))
    res_sq = execute_readonly_multi_table_query(
        [mini_sources[0], mini_sources[2]],
        "SELECT u.region, COUNT(o.order_id) AS cnt FROM orders o JOIN users u ON o.user_id = u.user_id GROUP BY u.region ORDER BY cnt DESC",
        config=cfg,
        prefer_duckdb=False,
    )
    assert res_sq["engine"] == "sqlite_readonly"
    assert res_sq["row_count"] > 0

    # 通过 query_table 工具执行多表 JOIN
    reg = ToolRegistry()
    register_file_tools(reg, store)
    tool_res = json.loads(
        (
            await reg.execute_tool(
                "query_table",
                {
                    "tables": [
                        {"alias": "orders", "attachment_id": by_alias["orders"].attachment_id},
                        {"alias": "refunds", "attachment_id": by_alias["refunds"].attachment_id},
                    ],
                    "sql": (
                        "WITH r AS (SELECT order_id, SUM(refund_amount) AS ref_amt FROM refunds "
                        "WHERE refund_status = 'approved' GROUP BY order_id) "
                        "SELECT o.channel, COUNT(*) AS cnt, "
                        "ROUND(SUM(o.paid_amount - COALESCE(r.ref_amt, 0)), 2) AS net_gmv "
                        "FROM orders o LEFT JOIN r ON o.order_id = r.order_id "
                        "WHERE o.order_status IN ('paid', 'refunded') "
                        "GROUP BY o.channel ORDER BY net_gmv DESC"
                    ),
                },
                ctx,
            )
        ).content
    )
    assert tool_res["ok"] is True
    assert tool_res["row_count"] == 5
    assert "多表关联" in tool_res["filename"]

    # 常驻表（persistent=True）必须免疫 TTL 过期清理
    meta_path = store._meta_path(by_alias["orders"].attachment_id)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["created_at"] = time.time() - 72 * 3600
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert store.cleanup_expired(ttl_hours=24, dry_run=False)["count"] == 0


@pytest.mark.asyncio
async def test_datasets_api_crud_filter_join_and_tenant_isolation(
    tmp_path: Path,
    jwt_settings: Settings,
    sign_token: Callable[..., str],
) -> None:
    cfg = FilesConfig(upload_dir=str(tmp_path / "ds_api"))
    store = FileStore(cfg)
    app = create_app(
        settings=jwt_settings,
        mock_mode=True,
        checkpoint_store=MemoryCheckpointStore(),
        files_store=store,
    )
    admin_a = {"Authorization": f"Bearer {sign_token(sub='admin', tenant_id='tenant-a', tenant_roles=['admin'])}"}
    admin_b = {"Authorization": f"Bearer {sign_token(sub='boss', tenant_id='tenant-b', tenant_roles=['admin'])}"}
    guest_a = {"Authorization": f"Bearer {sign_token(sub='g', tenant_id='tenant-a', tenant_roles=['guest'])}"}

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        # guest 禁止导入/seed
        assert (await client.post("/api/v1/datasets/seed-ecommerce", headers=guest_a)).status_code == 403

        # 一键导入电商测试集 + 幂等复查
        seed_r = await client.post("/api/v1/datasets/seed-ecommerce", headers=admin_a)
        assert seed_r.status_code == 200
        seed_body = seed_r.json()
        assert seed_body["dataset_group"] == ECOMMERCE_DATASET_GROUP
        assert seed_body["created_count"] == 5

        seed_r2 = await client.post("/api/v1/datasets/seed-ecommerce", headers=admin_a)
        assert seed_r2.json()["created_count"] == 0

        # 列表筛选
        lst = (await client.get(f"/api/v1/datasets?dataset_group={ECOMMERCE_DATASET_GROUP}&q=orders", headers=admin_a)).json()
        assert lst["count"] == 2  # orders 与 order_items 均含 orders

        orders_ref = next(d for d in seed_body["datasets"] if d["metadata"]["table_alias"] == "orders")
        users_ref = next(d for d in seed_body["datasets"] if d["metadata"]["table_alias"] == "users")

        # 多条件 AND 筛选 + 排序 + 分页
        q_res = await client.post(
            f"/api/v1/datasets/{orders_ref['attachment_id']}/query",
            headers=admin_a,
            json={
                "page": 1,
                "page_size": 10,
                "sort_by": "paid_amount",
                "sort_dir": "desc",
                "filters": [
                    {"column": "order_status", "op": "eq", "value": "paid"},
                    {"column": "paid_amount", "op": "gte", "value": 500},
                ],
            },
        )
        assert q_res.status_code == 200
        q_body = q_res.json()
        assert q_body["total_filtered_rows"] > 0
        assert q_body["total_filtered_rows"] < q_body["total_table_rows"]
        assert len(q_body["rows"]) <= 10
        assert all(r["order_status"] == "paid" and r["paid_amount"] >= 500 for r in q_body["rows"])

        # 非法列名必须返回 400
        bad_col = await client.post(
            f"/api/v1/datasets/{orders_ref['attachment_id']}/query",
            headers=admin_a,
            json={"filters": [{"column": "nonexistent_col", "op": "eq", "value": "x"}]},
        )
        assert bad_col.status_code == 400

        # 分类字段去重值与计数（指定列 + 自动探测 + 非法列拒绝 + 租户隔离）
        f_explicit = await client.post(
            f"/api/v1/datasets/{orders_ref['attachment_id']}/facets",
            headers=admin_a,
            json={"columns": ["order_status", "channel", "payment_method"], "max_values": 20},
        )
        assert f_explicit.status_code == 200
        f_body = f_explicit.json()
        assert f_body["total_table_rows"] == 25000
        status_vals = {item["value"] for item in f_body["facets"]["order_status"]}
        assert {"paid", "refunded", "cancelled", "test"}.issubset(status_vals)
        assert sum(item["count"] for item in f_body["facets"]["order_status"]) == 25000
        assert len(f_body["facets"]["channel"]) == 5

        f_auto = await client.post(
            f"/api/v1/datasets/{orders_ref['attachment_id']}/facets",
            headers=admin_a,
            json={"max_values": 20},
        )
        assert f_auto.status_code == 200
        auto_facets = f_auto.json()["facets"]
        assert "order_status" in auto_facets
        assert "order_id" not in auto_facets  # 高基数主键列不纳入下拉枚举

        bad_facet = await client.post(
            f"/api/v1/datasets/{orders_ref['attachment_id']}/facets",
            headers=admin_a,
            json={"columns": ["no_such_col"]},
        )
        assert bad_facet.status_code == 400

        assert (
            await client.post(
                f"/api/v1/datasets/{orders_ref['attachment_id']}/facets",
                headers=admin_b,
                json={},
            )
        ).status_code == 404

        # 跨表 JOIN 试查
        j_res = await client.post(
            "/api/v1/datasets/join-preview",
            headers=admin_a,
            json={
                "tables": [
                    {"alias": "orders", "attachment_id": orders_ref["attachment_id"]},
                    {"alias": "users", "attachment_id": users_ref["attachment_id"]},
                ],
                "sql": (
                    "SELECT u.member_level, COUNT(*) AS cnt FROM orders o "
                    "JOIN users u ON o.user_id = u.user_id GROUP BY u.member_level ORDER BY cnt DESC"
                ),
            },
        )
        assert j_res.status_code == 200
        assert j_res.json()["row_count"] == 5

        # 强租户隔离：tenant-b admin 看不到也无法 JOIN/删除 tenant-a 数据表
        assert (await client.get("/api/v1/datasets", headers=admin_b)).json()["count"] == 0
        assert (
            await client.post(
                "/api/v1/datasets/join-preview",
                headers=admin_b,
                json={
                    "tables": [{"alias": "orders", "attachment_id": orders_ref["attachment_id"]}],
                    "sql": "SELECT * FROM orders LIMIT 1",
                },
            )
        ).status_code == 404
        assert (await client.delete(f"/api/v1/datasets/{orders_ref['attachment_id']}", headers=admin_b)).status_code == 404

        # 更新别名（非法拒绝 + 合法成功）+ 删除
        bad_patch = await client.patch(
            f"/api/v1/datasets/{orders_ref['attachment_id']}",
            headers=admin_a,
            json={"table_alias": "1bad-name;"},
        )
        assert bad_patch.status_code == 422

        ok_patch = await client.patch(
            f"/api/v1/datasets/{orders_ref['attachment_id']}",
            headers=admin_a,
            json={"table_alias": "orders_v2", "description": "主订单表"},
        )
        assert ok_patch.status_code == 200
        assert ok_patch.json()["metadata"]["table_alias"] == "orders_v2"

        del_r = await client.delete(f"/api/v1/datasets/{orders_ref['attachment_id']}", headers=admin_a)
        assert del_r.status_code == 200 and del_r.json()["deleted"] is True
