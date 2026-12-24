from __future__ import annotations

import importlib.util
import json
import struct
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from config.settings import Settings
from core.checkpoint import MemoryCheckpointStore
from core.context import RuntimeContext
from core.registry import ToolRegistry
from extensions.files import (
    AttachmentRef,
    FilesConfig,
    FileStore,
    ReadOnlySQLViolationError,
    execute_readonly_table_query,
    register_file_tools,
    validate_readonly_sql,
)
from extensions.loader import load_enabled_extensions
from server.app import create_app


def _make_minimal_png(width: int = 640, height: int = 480) -> bytes:
    """构造带合法 IHDR 头的最小 PNG 字节流（零 Pillow 依赖）。"""
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr_chunk = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"
    iend_chunk = struct.pack(">I", 0) + b"IEND" + b"\x00\x00\x00\x00"
    return signature + ihdr_chunk + iend_chunk


def _make_large_csv(rows: int = 500) -> bytes:
    lines = ["id,region,amount,note"]
    regions = ("north", "south", "east", "west")
    for i in range(1, rows + 1):
        lines.append(f"{i},{regions[i % 4]},{i * 10},order_note_{i}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_attachment_ref_rejects_inline_base64_and_raw_paths() -> None:
    with pytest.raises(ValidationError):
        AttachmentRef(
            attachment_id="att_0123456789ab",
            filename="photo.png",
            content_type="image/png",
            kind="image",
            size_bytes=100,
            sha256="a" * 64,
            storage_uri="data:image/png;base64,iVBORw0KGgo=",
            owner_user_id="alice",
        )

    with pytest.raises(ValidationError):
        AttachmentRef(
            attachment_id="att_0123456789ab",
            filename="photo.png",
            content_type="image/png",
            kind="image",
            size_bytes=100,
            sha256="a" * 64,
            storage_uri="attachment://att_0123456789ab",
            owner_user_id="alice",
            metadata={"image_base64": "AAAA"},
        )


@pytest.mark.parametrize(
    "bad_sql",
    [
        "",
        "DROP TABLE data",
        "DELETE FROM data WHERE id = 1",
        "INSERT INTO data VALUES (1, 'a', 10, 'x')",
        "UPDATE data SET amount = 0",
        "SELECT * FROM data; DROP TABLE data",
        "COPY data TO '/tmp/leak.csv'",
        "ATTACH '/tmp/evil.db' AS evil",
        "PRAGMA database_list",
        "SELECT * FROM read_csv_auto('/etc/passwd')",
        "SELECT * FROM read_text('.env')",
        "SET enable_external_access = true",
    ],
)
def test_readonly_sql_validator_blocks_dangerous_queries(bad_sql: str) -> None:
    with pytest.raises(ReadOnlySQLViolationError):
        validate_readonly_sql(bad_sql)


def test_query_table_duckdb_and_sqlite_enforce_row_cap(tmp_path: Path) -> None:
    csv_path = tmp_path / "sales.csv"
    csv_path.write_bytes(_make_large_csv(rows=500))

    has_duckdb = importlib.util.find_spec("duckdb") is not None
    expected_primary_engine = "duckdb" if has_duckdb else "sqlite_readonly"

    # 1. prefer_duckdb=True：已装 duckdb 走主引擎，未装时自动降级 sqlite_readonly；均严格校验 hard_max_rows=30 截断
    res_duck = execute_readonly_table_query(
        csv_path,
        "SELECT * FROM data ORDER BY id ASC",
        max_rows=9999,
        hard_max_rows=30,
        prefer_duckdb=True,
    )
    assert res_duck["engine"] == expected_primary_engine
    assert res_duck["total_table_rows"] == 500
    assert res_duck["limit_applied"] == 30
    assert res_duck["row_count"] == 30
    assert res_duck["truncated"] is True
    assert res_duck["rows"][0]["id"] == 1

    # 2. 聚合查询（WITH CTE + GROUP BY）在主引擎与降级引擎下均一致
    agg_duck = execute_readonly_table_query(
        csv_path,
        "WITH scoped AS (SELECT region, amount FROM data WHERE id <= 100) "
        "SELECT region, COUNT(*) AS cnt, SUM(amount) AS total FROM scoped GROUP BY region ORDER BY region",
        max_rows=50,
        hard_max_rows=200,
        prefer_duckdb=True,
    )
    assert agg_duck["engine"] == expected_primary_engine
    assert agg_duck["row_count"] == 4
    assert agg_duck["truncated"] is False
    assert sum(r["cnt"] for r in agg_duck["rows"]) == 100

    # 3. 显式 prefer_duckdb=False 时强制走 SQLite C 级只读降级引擎，同样严格校验 hard_max_rows=30 截断
    res_sqlite = execute_readonly_table_query(
        csv_path,
        "SELECT id, region, amount FROM data ORDER BY id ASC",
        max_rows=100,
        hard_max_rows=30,
        prefer_duckdb=False,
    )
    assert res_sqlite["engine"] == "sqlite_readonly"
    assert res_sqlite["total_table_rows"] == 500
    assert res_sqlite["limit_applied"] == 30
    assert res_sqlite["row_count"] == 30
    assert res_sqlite["truncated"] is True


@pytest.mark.asyncio
async def test_file_tools_rbac_owner_isolation_and_no_base64(tmp_path: Path) -> None:
    cfg = FilesConfig(
        upload_dir=str(tmp_path / "uploads"),
        table_max_rows=20,
        table_hard_max_rows=25,
    )
    store = FileStore(cfg)
    reg = ToolRegistry()
    register_file_tools(reg, store)

    alice_ctx = RuntimeContext(user_id="alice", roles=("user",), session_id="s_alice")
    bob_ctx = RuntimeContext(user_id="bob", roles=("user",), session_id="s_bob")
    guest_ctx = RuntimeContext(user_id="guest1", roles=("guest",), session_id="s_guest")
    admin_ctx = RuntimeContext(user_id="admin1", roles=("admin",), session_id="s_admin")

    # 确认所有文件工具 OpenAI Schema 均自动隐藏 ctx
    for schema in reg.get_openai_tools(admin_ctx):
        params = schema["function"]["parameters"]
        assert "ctx" not in params.get("properties", {})
        assert "ctx" not in params.get("required", [])

    # 上传大 CSV、图片和文档
    csv_ref = store.save_bytes(
        _make_large_csv(rows=120),
        filename="orders.csv",
        content_type="text/csv",
        ctx=alice_ctx,
        session_id="s_alice",
    )
    img_ref = store.save_bytes(
        _make_minimal_png(800, 600),
        filename="receipt.png",
        content_type="image/png",
        ctx=alice_ctx,
        session_id="s_alice",
    )
    doc_ref = store.save_bytes(
        ("第一段业务说明。" * 300).encode("utf-8"),
        filename="policy.md",
        content_type="text/markdown",
        ctx=alice_ctx,
        session_id="s_alice",
    )

    # 1. guest 无权看到或执行 query_table（双重 RBAC 拦截）
    guest_tool_names = [t["function"]["name"] for t in reg.get_openai_tools(guest_ctx)]
    assert "query_table" not in guest_tool_names
    denied_guest = await reg.execute_tool(
        "query_table",
        {"attachment_id": csv_ref.attachment_id, "sql": "SELECT * FROM data LIMIT 5"},
        guest_ctx,
    )
    assert denied_guest.permission_denied is True

    # 2. Bob（同为 user 角色）不可越权查询 Alice 的私有附件
    denied_bob = await reg.execute_tool(
        "query_table",
        {"attachment_id": csv_ref.attachment_id, "sql": "SELECT * FROM data LIMIT 5"},
        bob_ctx,
    )
    denied_payload = json.loads(denied_bob.content)
    assert denied_payload["ok"] is False
    assert denied_payload["error_code"] == "ATTACHMENT_FORBIDDEN"
    assert "权限不足" in denied_payload["error"]

    # 3. Alice 正常查询自己的大表：超过 hard_max_rows=25 自动截断
    ok_alice = await reg.execute_tool(
        "query_table",
        {"attachment_id": csv_ref.attachment_id, "sql": "SELECT * FROM data", "max_rows": 500},
        alice_ctx,
    )
    assert ok_alice.ok is True
    alice_payload = json.loads(ok_alice.content)
    assert alice_payload["row_count"] == 25
    assert alice_payload["truncated"] is True
    assert alice_payload["total_table_rows"] == 120

    # 4. Alice 检查图片附件：只返回 AttachmentRef，绝不包含 Base64
    img_res = await reg.execute_tool(
        "inspect_image",
        {"attachment_id": img_ref.attachment_id},
        alice_ctx,
    )
    assert img_res.ok is True
    img_payload = json.loads(img_res.content)
    assert img_payload["base64_omitted"] is True
    assert img_payload["attachment_ref"]["storage_uri"] == f"attachment://{img_ref.attachment_id}"
    assert img_payload["attachment_ref"]["metadata"]["width"] == 800
    assert img_payload["attachment_ref"]["metadata"]["height"] == 600
    assert "data:image" not in img_res.content

    # 5. 文档分页读取
    doc_res = await reg.execute_tool(
        "read_document",
        {"attachment_id": doc_ref.attachment_id, "offset": 0, "max_chars": 200},
        alice_ctx,
    )
    assert doc_res.ok is True
    doc_payload = json.loads(doc_res.content)
    assert doc_payload["returned_chars"] == 200
    assert doc_payload["truncated"] is True


@pytest.mark.asyncio
async def test_files_upload_api_and_chat_base64_guard(
    tmp_path: Path, jwt_settings: Settings, sign_token: Callable[..., str]
) -> None:
    files_cfg = FilesConfig(upload_dir=str(tmp_path / "api_uploads"), max_upload_mb=1)
    files_store = FileStore(files_cfg)
    app = create_app(
        settings=jwt_settings,
        mock_mode=True,
        checkpoint_store=MemoryCheckpointStore(),
        files_store=files_store,
    )

    alice_hdrs = {"Authorization": f"Bearer {sign_token(sub='alice')}"}
    bob_hdrs = {"Authorization": f"Bearer {sign_token(sub='bob')}"}

    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        # 1. 上传图片 -> 201 且仅返回 AttachmentRef，不含 Base64
        png_bytes = _make_minimal_png(320, 240)
        up_img = await client.post(
            "/api/v1/files/upload",
            headers=alice_hdrs,
            data={"session_id": "sess_img_1"},
            files={"file": ("diagram.png", png_bytes, "image/png")},
        )
        assert up_img.status_code == 201
        img_ref = up_img.json()
        assert img_ref["kind"] == "image"
        assert img_ref["storage_uri"] == f"attachment://{img_ref['attachment_id']}"
        assert img_ref["metadata"]["width"] == 320
        assert img_ref["metadata"]["height"] == 240
        assert "base64," not in up_img.text

        # 2. 上传 CSV 表格 -> 201 且包含表头预览
        up_csv = await client.post(
            "/api/v1/files/upload",
            headers=alice_hdrs,
            data={"session_id": "sess_img_1"},
            files={"file": ("metrics.csv", _make_large_csv(20), "text/csv")},
        )
        assert up_csv.status_code == 201
        csv_ref = up_csv.json()
        assert csv_ref["kind"] == "table"
        assert csv_ref["metadata"]["columns_preview"] == ["id", "region", "amount", "note"]

        # 3. 空文件与超大文件拦截
        empty_res = await client.post(
            "/api/v1/files/upload",
            headers=alice_hdrs,
            files={"file": ("empty.txt", b"", "text/plain")},
        )
        assert empty_res.status_code == 400

        oversize_res = await client.post(
            "/api/v1/files/upload",
            headers=alice_hdrs,
            files={"file": ("huge.bin", b"x" * (1024 * 1024 + 16), "application/octet-stream")},
        )
        assert oversize_res.status_code == 413

        # 4. 权限隔离：Bob 访问或删除 Alice 的附件返回 403
        bob_get = await client.get(f"/api/v1/files/{img_ref['attachment_id']}", headers=bob_hdrs)
        assert bob_get.status_code == 403
        bob_del = await client.delete(f"/api/v1/files/{img_ref['attachment_id']}", headers=bob_hdrs)
        assert bob_del.status_code == 403

        # 5. 对话接口严禁直接传 Base64 图片进 State（返回 400 INLINE_BASE64_FORBIDDEN）
        bad_chat = await client.post(
            "/api/v1/chat/sync",
            headers=alice_hdrs,
            json={
                "session_id": "sess_img_1",
                "message": "分析这张图",
                "attachments": [
                    {
                        "attachment_id": img_ref["attachment_id"],
                        "storage_uri": "data:image/png;base64,iVBORw0KGgo=",
                    }
                ],
            },
        )
        assert bad_chat.status_code == 400
        assert bad_chat.json()["detail"]["error"] == "INLINE_BASE64_FORBIDDEN"

        # 6. 仅传 AttachmentRef 进入对话 -> 200 且持久化到 State 的只有引用、无 Base64
        ok_chat = await client.post(
            "/api/v1/chat/sync",
            headers=alice_hdrs,
            json={
                "session_id": "sess_img_1",
                "message": "记录附件引用",
                "attachments": [img_ref],
            },
        )
        assert ok_chat.status_code == 200
        sess_res = await client.get("/api/v1/sessions/sess_img_1", headers=alice_hdrs)
        assert sess_res.status_code == 200
        state_attachments = sess_res.json()["state_summary"]["data"]["attachments"]
        assert len(state_attachments) == 1
        assert state_attachments[0]["attachment_id"] == img_ref["attachment_id"]
        assert state_attachments[0]["storage_uri"] == f"attachment://{img_ref['attachment_id']}"
        assert "data:image" not in json.dumps(state_attachments)

        # 7. Alice 删除自己的附件 -> 200
        del_ok = await client.delete(f"/api/v1/files/{img_ref['attachment_id']}", headers=alice_hdrs)
        assert del_ok.status_code == 200


@pytest.mark.asyncio
async def test_loader_loads_and_unloads_files_extension(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("FILES_UPLOAD_DIR", str(tmp_path / "loader_uploads"))
    settings = Settings(enabled_extensions="files")
    reg = ToolRegistry()

    manager = load_enabled_extensions(settings, reg)
    assert manager.loaded_names == ["files"]
    loaded_tools = {t["name"] for t in reg.list_tools()}
    assert {
        "list_attachments",
        "inspect_image",
        "inspect_table",
        "read_document",
        "query_table",
    } <= loaded_tools

    await manager.startup()
    await manager.shutdown()
    assert reg.list_tools() == []


def _make_multi_sheet_xlsx_bytes(sheet_count: int = 2, cols: int = 4) -> bytes:
    import io

    openpyxl = pytest.importorskip("openpyxl")

    wb = openpyxl.Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "订单明细"
    headers1 = ["order_id", "channel", "amount", "paid_date"][:cols]
    if cols > 4:
        headers1 = [f"c_{i}" for i in range(cols)]
    ws1.append(headers1)
    if cols == 4:
        ws1.append([1, "自然流量", 100.5, "2026-12-19"])
        ws1.append([2, "广告流量", 200.0, "2026-12-19"])
        ws1.append([3, "自然流量", 150.5, "2026-12-20"])
    else:
        ws1.append([i for i in range(cols)])

    if sheet_count >= 2:
        ws2 = wb.create_sheet("活动汇总")
        ws2.append(["campaign", "visitors", "buyers", "gmv"])
        ws2.append(["双12预热", 1000, 50, 12500.0])
        ws2.append(["会员日", 500, 40, 10000.0])

    for i in range(3, sheet_count + 1):
        extra = wb.create_sheet(f"Sheet{i}")
        extra.append(["k", "v"])
        extra.append([i, i * 10])

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


@pytest.mark.parametrize(
    "bad_sql",
    [
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM read_xlsx('/tmp/evil.xlsx')",
        "SELECT * FROM glob('/*')",
        "SELECT * FROM duckdb_settings()",
        "SELECT * FROM duckdb_secrets()",
        "SELECT current_setting('enable_external_access') FROM data",
        "SELECT * FROM range(1000000)",
        "SELECT * FROM generate_series(1, 1000)",
        "SELECT * FROM sqlite_scan('/tmp/a.db', 't')",
        "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r) SELECT * FROM r",
        "SELECT * FROM other_table",
        "SELECT * FROM main.data",
        "SELECT * FROM data; SELECT * FROM data",
        "SELECT * FROM data UNION ALL SELECT * FROM read_csv_auto('.env')",
    ],
)
def test_sqlglot_ast_blocks_bypasses_and_system_functions(bad_sql: str) -> None:
    with pytest.raises(ReadOnlySQLViolationError):
        validate_readonly_sql(bad_sql)


def test_sqlglot_allows_dollar_quoted_literal_and_canonicalizes() -> None:
    cleaned = validate_readonly_sql("SELECT $$a; DROP TABLE data$$ AS txt FROM data /* comment */")
    assert "DROP TABLE" in cleaned or "a; DROP TABLE data" in cleaned
    assert "$$" not in cleaned
    assert "/*" not in cleaned


def test_duckdb_hardening_lock_configuration_and_timeout_interrupt(tmp_path: Path) -> None:
    duckdb = pytest.importorskip("duckdb")
    from extensions.files.table_query import (
        TableQueryTimeoutError,
        _harden_duckdb_before_query,
    )

    cfg = FilesConfig(
        upload_dir=str(tmp_path / "duck_u"),
        duckdb_memory_limit="256MB",
        duckdb_operator_memory_limit="128MB",
        duckdb_threads=2,
        duckdb_max_temp_size="64MB",
    )
    conn = duckdb.connect(":memory:")
    try:
        _harden_duckdb_before_query(conn, config=cfg, tmp_dir=str(tmp_path), timeout_ms=1000)
        flags = dict(
            conn.execute(
                "SELECT name, value FROM duckdb_settings() WHERE name IN ("
                "'enable_external_access', 'disabled_filesystems', "
                "'allow_community_extensions', 'autoinstall_known_extensions', "
                "'autoload_known_extensions', 'lock_configuration', "
                "'memory_limit', 'operator_memory_limit', 'threads', 'max_execution_time')"
            ).fetchall()
        )
        assert flags["enable_external_access"] == "false"
        assert flags["allow_community_extensions"] == "false"
        assert flags["autoinstall_known_extensions"] == "false"
        assert flags["autoload_known_extensions"] == "false"
        assert flags["lock_configuration"] == "true"
        assert flags["max_execution_time"] == "1000"
        assert flags["threads"] == "2"
        # 验证行为：禁用 LocalFileSystem 实际生效（DuckDB 2.0 duckdb_settings() 脱敏显示为空串）
        with pytest.raises(duckdb.PermissionException, match="LocalFileSystem"):
            conn.execute("SELECT * FROM read_csv_auto('pyproject.toml')")
        # 锁定后尝试改回配置必须抛异常
        with pytest.raises(duckdb.InvalidInputException, match="locked"):
            conn.execute("SET enable_external_access = true")
    finally:
        conn.close()

    # 慢查询笛卡尔积（不可被 COUNT(*) 折叠优化）必须被双保险超时干净中断而不挂死
    csv_path = tmp_path / "cart.csv"
    csv_path.write_bytes(_make_large_csv(rows=600))
    with pytest.raises(TableQueryTimeoutError):
        execute_readonly_table_query(
            csv_path,
            "SELECT SUM(LENGTH(CONCAT(a.note, b.note, c.note))) "
            "FROM data a CROSS JOIN data b CROSS JOIN data c "
            "WHERE (a.id + b.id + c.id) > 0",
            config=cfg,
            timeout_seconds=0.5,
            prefer_duckdb=True,
        )


def test_wide_first_row_does_not_bypass_response_budget(tmp_path: Path) -> None:
    cols = [f"col_{i}" for i in range(60)]
    vals = ["x" * 200 for _ in range(60)]
    csv_path = tmp_path / "wide.csv"
    csv_path.write_text(",".join(cols) + "\n" + ",".join(vals) + "\n", encoding="utf-8")

    res = execute_readonly_table_query(
        csv_path,
        "SELECT * FROM data",
        max_rows=10,
        hard_max_rows=10,
        cell_max_chars=300,
        max_response_chars=1200,
    )
    assert res["truncated"] is True
    assert len(json.dumps(res["rows"], ensure_ascii=False)) <= 1250


@pytest.mark.asyncio
async def test_multisheet_xlsx_types_and_nullif_ratio(tmp_path: Path) -> None:
    cfg = FilesConfig(upload_dir=str(tmp_path / "xlsx_u"))
    store = FileStore(cfg)
    ctx = RuntimeContext(tenant_id="tenant-a", user_id="alice", roles=("user",))
    ref = store.save_bytes(
        _make_multi_sheet_xlsx_bytes(sheet_count=2),
        filename="../../orders.xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ctx=ctx,
    )
    # 路径穿越文件名被清洗
    assert ".." not in ref.filename and "/" not in ref.filename
    assert ref.metadata["sheet_names"] == ["订单明细", "活动汇总"]

    reg = ToolRegistry()
    register_file_tools(reg, store)
    ins = json.loads(
        (await reg.execute_tool("inspect_table", {"attachment_id": ref.attachment_id}, ctx)).content
    )
    assert ins["ok"] is True
    assert ins["sheet_names"] == ["订单明细", "活动汇总"]

    # Sheet 1 数值聚合（验证非 VARCHAR 类型！）
    q1 = json.loads(
        (
            await reg.execute_tool(
                "query_table",
                {
                    "attachment_id": ref.attachment_id,
                    "sheet": "订单明细",
                    "sql": "SELECT channel, SUM(amount) AS total FROM data GROUP BY channel ORDER BY total DESC",
                },
                ctx,
            )
        ).content
    )
    assert q1["ok"] is True
    assert q1["sheet_name"] == "订单明细"
    assert q1["rows"][0] == {"channel": "自然流量", "total": 251}
    assert q1["rows"][1] == {"channel": "广告流量", "total": 200}

    # Sheet 2 切换与 NULLIF 比例计算
    q2 = json.loads(
        (
            await reg.execute_tool(
                "query_table",
                {
                    "attachment_id": ref.attachment_id,
                    "sheet": "活动汇总",
                    "sql": "SELECT campaign, ROUND(buyers * 100.0 / NULLIF(visitors, 0), 2) AS cvr FROM data ORDER BY cvr DESC",
                },
                ctx,
            )
        ).content
    )
    assert q2["ok"] is True
    assert q2["sheet_name"] == "活动汇总"
    assert q2["rows"][0]["campaign"] == "会员日"
    assert q2["rows"][0]["cvr"] == 8.0


@pytest.mark.asyncio
async def test_cross_tenant_isolation_mock_403_and_limits(
    tmp_path: Path,
    jwt_settings: Settings,
    sign_token: Callable[..., str],
) -> None:
    import io
    import secrets
    import zipfile

    from pydantic import SecretStr

    cfg = FilesConfig(
        upload_dir=str(tmp_path / "iso_u"),
        max_upload_mb=1,
        max_xlsx_sheets=2,
        max_table_cols=5,
        max_table_rows=10,
    )
    store = FileStore(cfg)
    app = create_app(
        settings=jwt_settings,
        mock_mode=True,
        checkpoint_store=MemoryCheckpointStore(),
        files_store=store,
    )
    alice_a = {"Authorization": f"Bearer {sign_token(sub='alice', tenant_id='tenant-a', tenant_roles=['user'])}"}
    admin_b = {"Authorization": f"Bearer {sign_token(sub='boss', tenant_id='tenant-b', tenant_roles=['admin'])}"}
    alice_b = {"Authorization": f"Bearer {sign_token(sub='alice', tenant_id='tenant-b', tenant_roles=['user'])}"}
    guest_a = {"Authorization": f"Bearer {sign_token(sub='g', tenant_id='tenant-a', tenant_roles=['guest'])}"}

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        # 1. guest 上传严格 403 FILES_USER_REQUIRED
        g_up = await client.post(
            "/api/v1/files/upload",
            headers=guest_a,
            files={"file": ("a.csv", b"a,b\n1,2\n", "text/csv")},
        )
        assert g_up.status_code == 403
        assert g_up.json()["detail"]["error"] == "FILES_USER_REQUIRED"

        # 2. alice@tenant-a 上传合法 CSV
        up = await client.post(
            "/api/v1/files/upload",
            headers=alice_a,
            files={"file": ("t.csv", b"a,b\n1,2\n", "text/csv")},
        )
        assert up.status_code == 201
        att_ref = up.json()
        att_id = att_ref["attachment_id"]

        # 3. A-09 强租户隔离：tenant-b 的 admin 与同名 alice 均不可见/不可删/不可挂载到对话
        assert (await client.get(f"/api/v1/files/{att_id}", headers=admin_b)).status_code == 404
        assert (await client.delete(f"/api/v1/files/{att_id}", headers=admin_b)).status_code == 404
        assert (await client.get(f"/api/v1/files/{att_id}", headers=alice_b)).status_code == 404
        assert (await client.delete(f"/api/v1/files/{att_id}", headers=alice_b)).status_code == 404
        assert (await client.get("/api/v1/files", headers=admin_b)).json()["count"] == 0
        chat_spoof = await client.post(
            "/api/v1/chat/sync",
            headers=admin_b,
            json={"session_id": "cross-tenant", "message": "偷看", "attachments": [att_ref]},
        )
        assert chat_spoof.status_code == 404

        # 4. 魔数、旧 .xls、ZIP 炸弹、超 Sheet/超列/超行 -> 422
        assert (
            await client.post(
                "/api/v1/files/upload",
                headers=alice_a,
                files={"file": ("bad.xls", b"dummy", "application/vnd.ms-excel")},
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/v1/files/upload",
                headers=alice_a,
                files={"file": ("fake.xlsx", b"not-a-zip", "application/octet-stream")},
            )
        ).status_code == 422
        bad_zip_buf = io.BytesIO()
        with zipfile.ZipFile(bad_zip_buf, "w") as zf:
            zf.writestr("../escape.xml", "bad")
        assert (
            await client.post(
                "/api/v1/files/upload",
                headers=alice_a,
                files={"file": ("bomb.xlsx", bad_zip_buf.getvalue(), "application/octet-stream")},
            )
        ).status_code == 422
        if importlib.util.find_spec("openpyxl") is not None:
            assert (
                await client.post(
                    "/api/v1/files/upload",
                    headers=alice_a,
                    files={"file": ("many_sheets.xlsx", _make_multi_sheet_xlsx_bytes(sheet_count=3), "application/octet-stream")},
                )
            ).status_code == 422
            assert (
                await client.post(
                    "/api/v1/files/upload",
                    headers=alice_a,
                    files={"file": ("wide.xlsx", _make_multi_sheet_xlsx_bytes(sheet_count=1, cols=8), "application/octet-stream")},
                )
            ).status_code == 422
        big_csv = "a,b\n" + "".join(f"{i},{i}\n" for i in range(15))
        assert (
            await client.post(
                "/api/v1/files/upload",
                headers=alice_a,
                files={"file": ("long.csv", big_csv.encode(), "text/csv")},
            )
        ).status_code == 422

    # 5. AUTH_MODE=mock 固定 guest 拦截上传与删除
    token = secrets.token_urlsafe(32)
    mock_settings = jwt_settings.model_copy(
        update={"app_env": "test", "auth_mode": "mock", "auth_mock_token": SecretStr(token)}
    )
    app_mock = create_app(mock_settings, mock_mode=True, files_store=store)
    async with (
        app_mock.router.lifespan_context(app_mock),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_mock),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token}"},
        ) as client,
    ):
        r_up = await client.post(
            "/api/v1/files/upload",
            files={"file": ("m.csv", b"a,b\n1,2\n", "text/csv")},
        )
        assert r_up.status_code == 403
        assert r_up.json()["detail"]["error"] == "FILES_USER_REQUIRED"


def test_cleanup_expired_attachments_dry_run_and_real(tmp_path: Path) -> None:
    import time

    cfg = FilesConfig(upload_dir=str(tmp_path / "ttl_u"), ttl_hours=24)
    store = FileStore(cfg)
    ctx = RuntimeContext(tenant_id="tenant-a", user_id="alice", roles=("user",))
    old_ref = store.save_bytes(b"a,b\n1,2\n", filename="old.csv", content_type="text/csv", ctx=ctx)
    new_ref = store.save_bytes(b"a,b\n3,4\n", filename="new.csv", content_type="text/csv", ctx=ctx)
    # 回拨 old_ref created_at 超过 24 小时
    meta_path = store._meta_path(old_ref.attachment_id)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["created_at"] = time.time() - 30 * 3600
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    dry = store.cleanup_expired(dry_run=True)
    assert dry["count"] == 1 and dry["removed"] == [old_ref.attachment_id]
    assert store.get_ref(old_ref.attachment_id) is not None

    real = store.cleanup_expired(dry_run=False)
    assert real["count"] == 1 and real["removed"] == [old_ref.attachment_id]
    assert store.get_ref(old_ref.attachment_id) is None
    assert store.get_ref(new_ref.attachment_id) is not None


def test_evidence_guard_allows_table_receipt_without_weakening_db_check() -> None:
    from domain.analysis.evidence import NO_EVIDENCE, trusted_answer

    # 无任何工具回执仍严格返回 NO_EVIDENCE
    no_tool = [
        {"role": "user", "content": "昨天 GMV 和转化率是多少？"},
        {"role": "assistant", "content": "昨天 GMV 为 99999 元"},
    ]
    assert trusted_answer(no_tool) == NO_EVIDENCE

    # 有真实 query_table 回执时放行，不误杀表格统计回答
    with_table = [
        {"role": "user", "content": "统计这张表格各渠道 GMV 和转化率"},
        {
            "role": "tool",
            "name": "query_table",
            "content": json.dumps({"ok": True, "attachment_id": "att_0123456789ab", "rows": []}),
        },
        {"role": "assistant", "content": "自然流量 GMV 最高"},
    ]
    assert trusted_answer(with_table) is None


def test_xlsx_stream_matches_openpyxl_with_dates_sparse_and_duplicates(tmp_path: Path) -> None:
    import io
    import time
    from datetime import date

    openpyxl = pytest.importorskip("openpyxl")
    from extensions.files.storage import _inspect_xlsx_openpyxl, _inspect_xlsx_stream

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "销售明细"
    ws.append(["订单号", "日期", "金额", "是否有效", "备注", "金额"])
    ws.append(["ORD-001", date(2026, 12, 1), 100.5, True, None, 10])
    ws.append(["ORD-002", date(2026, 12, 2), None, False, "补发", 20])
    ws2 = wb.create_sheet("空表")
    ws2.append(["列A", "列B"])
    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()

    cfg = FilesConfig(upload_dir=str(tmp_path / "cmp"))
    deadline = time.monotonic() + 30.0
    stream_meta, _ = _inspect_xlsx_stream(data, cfg, deadline=deadline)
    pxl_meta, _ = _inspect_xlsx_openpyxl(data, cfg, deadline=deadline)

    assert stream_meta["sheet_names"] == pxl_meta["sheet_names"] == ["销售明细", "空表"]
    assert stream_meta["row_count"] == pxl_meta["row_count"] == 2
    assert stream_meta["sheets"][0]["sample_rows"][0]["日期"] == "2026-12-01"
    for s_row, p_row in zip(
        stream_meta["sheets"][0]["sample_rows"],
        pxl_meta["sheets"][0]["sample_rows"],
        strict=True,
    ):
        assert {**s_row, "日期": str(s_row["日期"])[:10]} == {
            **p_row,
            "日期": str(p_row["日期"])[:10],
        }
    assert [c["name"] for c in stream_meta["sheets"][0]["columns_schema"]] == [
        "订单号",
        "日期",
        "金额",
        "是否有效",
        "备注",
        "金额_2",
    ]


def test_xlsx_dtd_rejected_by_stream_parser(tmp_path: Path) -> None:
    import io
    import zipfile

    from extensions.files.storage import AttachmentValidationError, inspect_xlsx_metadata

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="S1" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<!DOCTYPE worksheet [<!ENTITY x "boom">]><worksheet/>',
        )

    cfg = FilesConfig(upload_dir=str(tmp_path / "dtd"))
    with pytest.raises(AttachmentValidationError) as exc_info:
        inspect_xlsx_metadata(buf.getvalue(), cfg)
    assert exc_info.value.code == "ZIP_BOMB_REJECTED"


@pytest.mark.asyncio
async def test_xlsx_parquet_cache_hit_inspect_fastpath_and_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    pytest.importorskip("duckdb")
    import extensions.files.table_query as tq
    import extensions.files.tools as tools_mod

    cfg = FilesConfig(upload_dir=str(tmp_path / "cache_u"), ttl_hours=24)
    store = FileStore(cfg)
    ctx = RuntimeContext(tenant_id="tenant-a", user_id="alice", roles=("user",))
    ref = store.save_bytes(
        _make_multi_sheet_xlsx_bytes(sheet_count=2),
        filename="cached.xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ctx=ctx,
    )
    assert ref.metadata.get("parquet_cached") is True
    caches = sorted(tmp_path.glob(f"cache_u/{ref.attachment_id}.s*.parquet"))
    assert len(caches) == 2

    # 强制断言 inspect_table 直接复用元数据、query_table 直接走 Parquet 缓存而不重读 xlsx
    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("缓存命中时不应重新解析原始 .xlsx")

    monkeypatch.setattr(tools_mod, "inspect_xlsx_metadata", _boom)
    monkeypatch.setattr(tq, "load_xlsx_sheet_data", _boom)

    reg = ToolRegistry()
    register_file_tools(reg, store)
    ins = json.loads(
        (await reg.execute_tool("inspect_table", {"attachment_id": ref.attachment_id}, ctx)).content
    )
    assert ins["ok"] is True
    assert ins["sheet_names"] == ["订单明细", "活动汇总"]

    q = json.loads(
        (
            await reg.execute_tool(
                "query_table",
                {
                    "attachment_id": ref.attachment_id,
                    "sheet": "订单明细",
                    "sql": "SELECT COUNT(*) AS cnt FROM data",
                },
                ctx,
            )
        ).content
    )
    assert q["ok"] is True
    assert q["rows"] == [{"cnt": 3}]

    # 过期清理必须连带删除 Parquet 侧边缓存文件
    meta_path = store._meta_path(ref.attachment_id)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["created_at"] = time.time() - 30 * 3600
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    real = store.cleanup_expired(dry_run=False)
    assert real["count"] == 1
    assert list(tmp_path.glob(f"cache_u/{ref.attachment_id}*")) == []


@pytest.mark.asyncio
async def test_table_concurrency_busy_and_oom_error_mapping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    import extensions.files.storage as storage_mod
    from extensions.files.storage import TableBusyError, table_concurrency_slot
    from extensions.files.table_query import TableMemoryExceededError

    # 1. 使用隔离信号量字典验证单槽位占满后排队超时返回 TABLE_BUSY（HTTP 503）
    monkeypatch.setattr(storage_mod, "_CONCURRENCY_SEMAPHORES", {})
    entered = threading.Event()
    release = threading.Event()

    def _holder() -> None:
        with table_concurrency_slot(1, 2.0):
            entered.set()
            release.wait(timeout=5.0)

    t = threading.Thread(target=_holder)
    t.start()
    assert entered.wait(timeout=2.0)
    try:
        with pytest.raises(TableBusyError) as exc_info, table_concurrency_slot(1, 0.1):
            pass
        assert exc_info.value.code == "TABLE_BUSY"
        assert exc_info.value.status_code == 503
    finally:
        release.set()
        t.join(timeout=2.0)

    # 2. query_table 将 TableMemoryExceededError 映射为清晰 error_code
    import extensions.files.tools as tools_mod

    cfg = FilesConfig(upload_dir=str(tmp_path / "oom_u"))
    store = FileStore(cfg)
    ctx = RuntimeContext(tenant_id="tenant-a", user_id="alice", roles=("user",))
    ref = store.save_bytes(b"a,b\n1,2\n", filename="oom.csv", content_type="text/csv", ctx=ctx)

    def _fake_oom(*_args: object, **_kwargs: object) -> None:
        raise TableMemoryExceededError("触达内存上限")

    monkeypatch.setattr(tools_mod, "execute_readonly_table_query", _fake_oom)
    reg = ToolRegistry()
    register_file_tools(reg, store)
    res = json.loads(
        (
            await reg.execute_tool(
                "query_table",
                {"attachment_id": ref.attachment_id, "sql": "SELECT * FROM data"},
                ctx,
            )
        ).content
    )
    assert res["ok"] is False
    assert res["error_code"] == "TABLE_MEMORY_EXCEEDED"


def test_xlsx_upload_without_duckdb_falls_back_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import extensions.files.storage as storage_mod

    monkeypatch.setattr(storage_mod, "_has_duckdb", lambda: False)
    cfg = FilesConfig(upload_dir=str(tmp_path / "noduck"))
    store = FileStore(cfg)
    ctx = RuntimeContext(tenant_id="tenant-a", user_id="alice", roles=("user",))
    ref = store.save_bytes(
        _make_multi_sheet_xlsx_bytes(sheet_count=1),
        filename="noduck.xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ctx=ctx,
    )
    assert ref.metadata.get("parquet_cached") is None
    assert list(tmp_path.glob(f"noduck/{ref.attachment_id}.s*.parquet")) == []

    res = execute_readonly_table_query(
        store._blob_path_for_ref(ref),
        "SELECT COUNT(*) AS cnt FROM data",
        config=cfg,
        prefer_duckdb=False,
    )
    assert res["engine"] == "sqlite_readonly"
    assert res["rows"] == [{"cnt": 3}]


def test_readonly_sql_allows_logical_operators_in_case_and_where() -> None:
    sql_case = (
        "SELECT 商品名称, "
        "SUM(CASE WHEN 销售日期 >= DATE '2026-08-01' AND 销售日期 < DATE '2026-09-01' "
        "THEN 数量 ELSE 0 END) AS 八月销量 "
        "FROM data WHERE (数量 > 0 OR 销售金额 >= 100) AND NOT (商品名称 IS NULL) "
        "GROUP BY 商品名称"
    )
    validated = validate_readonly_sql(sql_case)
    assert "AND" in validated and "OR" in validated

    sql_exists = (
        "SELECT COUNT(*) AS cnt FROM data "
        "WHERE EXISTS (SELECT 1 FROM data d2 WHERE d2.id = data.id AND d2.amount > 0)"
    )
    assert "EXISTS" in validate_readonly_sql(sql_exists)

    # 放行逻辑运算符绝不削弱高危表/函数拦截
    with pytest.raises(ReadOnlySQLViolationError):
        validate_readonly_sql(
            "SELECT * FROM data WHERE EXISTS (SELECT 1 FROM read_csv_auto('.env'))"
        )


def test_format_attachments_prompt_includes_single_sheet_xlsx_columns() -> None:
    from core.context import AgentState
    from domain.graphs.operations import _format_attachments_prompt

    state_single = AgentState(
        data={
            "attachments": [
                {
                    "attachment_id": "att_0123456789ab",
                    "filename": "sales.xlsx",
                    "kind": "table",
                    "metadata": {
                        "row_count": 100,
                        "sheet_names": ["商品销售统计表"],
                        "sheets": [
                            {
                                "name": "商品销售统计表",
                                "columns_schema": [
                                    {"name": "商品名称", "type": "VARCHAR"},
                                    {"name": "销售金额", "type": "BIGINT"},
                                ],
                            }
                        ],
                    },
                }
            ]
        }
    )
    prompt_single = _format_attachments_prompt(state_single)
    assert "sheets=['商品销售统计表']" in prompt_single
    assert "cols=[商品名称:VARCHAR, 销售金额:BIGINT]" in prompt_single

    state_multi = AgentState(
        data={
            "attachments": [
                {
                    "attachment_id": "att_fedcba987654",
                    "filename": "multi.xlsx",
                    "kind": "table",
                    "metadata": {
                        "row_count": 100,
                        "sheet_names": ["订单明细", "活动汇总"],
                        "sheets": [
                            {
                                "name": "订单明细",
                                "columns_schema": [{"name": "订单号", "type": "VARCHAR"}],
                            }
                        ],
                    },
                }
            ]
        }
    )
    prompt_multi = _format_attachments_prompt(state_multi)
    assert "sheets=['订单明细', '活动汇总']" in prompt_multi
    assert "cols=[" not in prompt_multi
