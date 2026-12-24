from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import FastAPI
from pydantic import SecretStr

from config.settings import Settings
from server.app import create_app
from server.auth import AuthenticationError, create_identity_provider
from server.dependencies import RuntimeContextDep

SPOOFED = {"X-User-Id": "mallory", "X-User-Roles": "admin", "X-Tenant-Id": "tenant-b"}


def identity_app(settings: Settings) -> FastAPI:
    app = create_app(settings)

    @app.get("/test-identity")
    async def identity(ctx: RuntimeContextDep):
        return ctx.model_dump()

    return app


@pytest.mark.parametrize(
    "changes",
    [
        {
            "app_env": "prod",
            "auth_mode": "mock",
            "auth_mock_token": SecretStr(secrets.token_urlsafe()),
        },
        {"app_env": "staging", "auth_mode": "mock"},
        {"app_env": "dev", "auth_mode": "mock", "auth_mock_token": SecretStr("")},
        {"server_allow_header_identity": True},
        {"auth_jwt_issuer": ""},
        {"auth_jwt_audience": " "},
        {"auth_jwt_public_key_path": ""},
        {"auth_jwt_public_key_path": "missing-public-key.pem"},
    ],
)
async def test_invalid_config_prevents_startup(jwt_settings: Settings, changes: dict) -> None:
    app = create_app(jwt_settings.model_copy(update=changes))
    store = app.state.container.checkpoint_store
    store.initialize = AsyncMock()
    with pytest.raises(ValueError):
        async with app.router.lifespan_context(app):
            pytest.fail("unexpected startup")
    store.initialize.assert_not_awaited()


def test_invalid_key_rejected(jwt_settings: Settings) -> None:
    Path(jwt_settings.auth_jwt_public_key_path).write_bytes(b"invalid public key")
    with pytest.raises(ValueError, match="PEM"):
        create_identity_provider(jwt_settings)
    wrong_type = ec.generate_private_key(ec.SECP256R1()).public_key()
    Path(jwt_settings.auth_jwt_public_key_path).write_bytes(
        wrong_type.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    )
    with pytest.raises(ValueError, match="RSA"):
        create_identity_provider(jwt_settings)


@pytest.mark.parametrize("name", ["iss", "aud", "exp", "sub", "tenant_id", "tenant_roles"])
async def test_required_claims(jwt_settings: Settings, sign_token: Callable, name: str) -> None:
    provider = create_identity_provider(jwt_settings)
    with pytest.raises(AuthenticationError):
        await provider.authenticate(
            sign_token(omit=name, roles=["admin"], platform_roles=["admin"])
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"iss": "https://other.test"},
        {"aud": "other"},
        {"aud": ["runtime-test", "other"]},
        {"exp": 1},
        {"exp": "9999999999"},
        {"exp": {}},
        {"nbf": int(time.time()) + 3600},
        {"iat": int(time.time()) + 3600},
        {"sub": ""},
        {"sub": " alice"},
        {"tenant_id": " "},
        {"tenant_id": ["a", "b"]},
        {"tenant_roles": []},
        {"tenant_roles": "admin"},
        {"tenant_roles": ["user", "*"]},
        {"tenant_roles": ["platform_admin"]},
        {"tenant_roles": ["unknown"]},
    ],
)
async def test_invalid_claims(jwt_settings: Settings, sign_token: Callable, changes: dict) -> None:
    with pytest.raises(AuthenticationError):
        await create_identity_provider(jwt_settings).authenticate(sign_token(**changes))


async def test_only_trusted_tenant_roles_reach_context(
    jwt_settings: Settings, sign_token: Callable
) -> None:
    app = identity_app(jwt_settings)
    token = sign_token(platform_roles=["admin"], roles=["admin"])
    headers = {**SPOOFED, "Authorization": f"Bearer {token}", "X-Session-Id": "s1"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        first = (await client.get("/test-identity", headers=headers)).json()
        second = (await client.get("/test-identity", headers=headers)).json()
        assert first["user_id"] == "alice"
        assert first["tenant_id"] == "tenant-a"
        assert first["roles"] == ["user"]
        assert first["session_id"] == "s1"
        assert first["trace_id"] != second["trace_id"]
        assert first["metadata"] == {}
        assert token not in str(first)
        admin_token = sign_token(sub="bob", tenant_id="tenant-b", tenant_roles=["admin"])
        admin = await client.get(
            "/test-identity", headers={"Authorization": f"Bearer {admin_token}"}
        )
        assert admin.json()["roles"] == ["admin"]
        assert admin.json()["tenant_id"] == "tenant-b"

        reply = await client.post("/api/v1/chat/sync", headers=headers, json={"message": "hello"})
        assert reply.status_code == 200
        saved = await app.state.container.checkpoint_store.get_latest_checkpoint("s1")
        assert (saved.user_id, saved.tenant_id) == ("alice", "tenant-a")


async def test_all_operations_require_auth_before_locks_and_body(
    jwt_settings: Settings, sign_token: Callable
) -> None:
    app = create_app(jwt_settings)
    lock = app.state.container.lock_manager
    lock.acquire = AsyncMock(side_effect=AssertionError("unexpected lock"))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get("/health")).json() == {"status": "ok"}
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert (await client.get(path)).status_code == 401
        schema = await client.get(
            "/openapi.json", headers={"Authorization": f"Bearer {sign_token()}"}
        )
        for path, methods in schema.json()["paths"].items():
            if path == "/health":
                continue
            for method, operation in methods.items():
                assert operation["security"] and "401" in operation["responses"]
                url = path.format(
                    session_id="s1",
                    attachment_id="a1",
                    kb_id="kb1",
                    doc_id="doc1",
                    report_id="r1",
                    approval_id="a1",
                    resource="orders",
                    record_id="ORD000001",
                )
                response = await client.request(
                    method, url, headers=SPOOFED, json={"session_id": "s1"}
                )
                assert response.status_code == 401, (method, path)
                assert response.headers["www-authenticate"] == "Bearer"
                assert response.json()["error"] == "UNAUTHENTICATED"
                assert "x-session-lock" not in response.headers
        lock.acquire.assert_not_awaited()


async def test_wrong_signatures_and_headers_return_generic_http_error(
    jwt_settings: Settings, sign_token: Callable, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(jwt_settings)
    token = sign_token()
    claims = jwt.decode(token, options={"verify_signature": False})
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    invalid = [
        "broken",
        jwt.encode(claims, other, algorithm="RS256"),
        jwt.encode(claims, secrets.token_bytes(32), algorithm="HS256"),
        jwt.encode(claims, None, algorithm="none"),
        sign_token(exp=1),
    ]
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        for value in invalid:
            response = await client.post(
                "/api/v1/resume", headers={"Authorization": f"Bearer {value}"}
            )
            assert response.status_code == 401
            assert value not in response.text and value not in caplog.text
        auth = ("Authorization", f"Bearer {token}")
        for headers in ([auth, auth], [("Authorization", f"Basic {token}")]):
            assert (await client.get("/openapi.json", headers=headers)).status_code == 401


async def test_local_mock_uses_one_server_identity(jwt_settings: Settings) -> None:
    token = secrets.token_urlsafe()
    settings = jwt_settings.model_copy(
        update={"app_env": "test", "auth_mode": "mock", "auth_mock_token": SecretStr(token)}
    )
    app = identity_app(settings)
    headers = {**SPOOFED, "Authorization": f"Bearer {token}"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get("/test-identity", headers=SPOOFED)).status_code == 401
        bad = {"Authorization": "Bearer invalid"}
        assert (await client.get("/test-identity", headers=bad)).status_code == 401
        result = (await client.get("/test-identity", headers=headers)).json()
        assert (result["tenant_id"], result["user_id"], result["roles"]) == (
            "mock",
            "local_guest",
            ["guest"],
        )
        remote = httpx.ASGITransport(app=app, client=("192.0.2.1", 80))
        async with httpx.AsyncClient(transport=remote, base_url="http://test") as external:
            assert (await external.get("/test-identity", headers=headers)).status_code == 401


async def test_missing_lifespan_fails_closed(jwt_settings: Settings) -> None:
    app = create_app(jwt_settings)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/v1/sessions/s1")).status_code == 503


@pytest.mark.parametrize(
    "changes",
    [
        {"app_env": "prod", "auth_dev_login_enabled": True},
        {"app_env": "staging", "auth_dev_login_enabled": True},
        {
            "app_env": "dev",
            "auth_mode": "mock",
            "auth_mock_token": SecretStr(secrets.token_urlsafe()),
            "auth_dev_login_enabled": True,
        },
        {
            "app_env": "dev",
            "auth_dev_login_enabled": True,
            "auth_dev_login_username": "dev-admin",
            "auth_dev_login_password": SecretStr(""),
        },
        {
            "app_env": "dev",
            "auth_dev_login_enabled": True,
            "auth_dev_login_username": "dev-admin",
            "auth_dev_login_password": SecretStr("secret-pw"),
            "auth_jwt_private_key_path": "missing-private-key.pem",
        },
        {
            "app_env": "dev",
            "auth_dev_login_enabled": True,
            "auth_dev_login_username": "dev-admin",
            "auth_dev_login_password": SecretStr("secret-pw"),
            "auth_dev_login_roles": "superadmin",
        },
        {
            "app_env": "dev",
            "auth_dev_login_enabled": True,
            "auth_dev_login_username": "dev-admin",
            "auth_dev_login_password": SecretStr("secret-pw"),
            "auth_dev_login_extra_accounts": SecretStr("badformat"),
        },
        {
            "app_env": "dev",
            "auth_dev_login_enabled": True,
            "auth_dev_login_username": "dev-admin",
            "auth_dev_login_password": SecretStr("secret-pw"),
            "auth_dev_login_extra_accounts": SecretStr("user:pw123:superadmin"),
        },
    ],
)
async def test_dev_login_invalid_config_prevents_startup(
    jwt_settings: Settings, changes: dict
) -> None:
    app = create_app(jwt_settings.model_copy(update=changes))
    store = app.state.container.checkpoint_store
    store.initialize = AsyncMock()
    with pytest.raises(ValueError):
        async with app.router.lifespan_context(app):
            pytest.fail("unexpected startup")
    store.initialize.assert_not_awaited()


async def test_dev_login_disabled_by_default_and_loopback_flow(
    jwt_settings: Settings, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from cryptography.hazmat.primitives.serialization import NoEncryption, PrivateFormat

    priv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_path = tmp_path / "issuer_private.pem"
    pub_path = tmp_path / "issuer.pem"
    priv_path.write_bytes(
        priv_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    )
    pub_path.write_bytes(
        priv_key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    )
    password = secrets.token_urlsafe(12)

    # 默认关闭：路由不挂载且被认证中间件拦截
    disabled_app = identity_app(jwt_settings)
    async with (
        disabled_app.router.lifespan_context(disabled_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=disabled_app), base_url="http://test"
        ) as client,
    ):
        resp = await client.post(
            "/api/v1/auth/login", json={"username": "demo", "password": password}
        )
        assert resp.status_code == 401

    # dev/test 显式开启：校验错误凭证、非回环拒绝、正确凭证换取可用 RS256 JWT
    enabled_settings = jwt_settings.model_copy(
        update={
            "app_env": "test",
            "auth_jwt_public_key_path": str(pub_path),
            "auth_jwt_private_key_path": str(priv_path),
            "auth_dev_login_enabled": True,
            "auth_dev_login_username": "demo",
            "auth_dev_login_password": SecretStr(password),
            "auth_dev_login_tenant_id": "tenant-a",
            "auth_dev_login_roles": "admin",
            "auth_dev_login_ttl_seconds": 3600,
        }
    )
    app = identity_app(enabled_settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        bad = await client.post(
            "/api/v1/auth/login", json={"username": "demo", "password": "wrong"}
        )
        assert bad.status_code == 401
        assert bad.json()["detail"]["error"] == "INVALID_CREDENTIALS"
        assert password not in bad.text and password not in caplog.text

        bad_user = await client.post(
            "/api/v1/auth/login", json={"username": "other", "password": password}
        )
        assert bad_user.status_code == 401
        assert bad_user.json()["detail"]["error"] == "INVALID_CREDENTIALS"

        ok = await client.post(
            "/api/v1/auth/login", json={"username": "demo", "password": password}
        )
        assert ok.status_code == 200
        payload = ok.json()
        assert payload["token_type"] == "bearer"
        assert payload["user_id"] == "demo"
        assert payload["tenant_id"] == "tenant-a"
        assert payload["tenant_roles"] == ["admin"]
        assert payload["expires_in"] == 3600
        assert password not in ok.text

        me = await client.get(
            "/test-identity", headers={"Authorization": f"Bearer {payload['access_token']}"}
        )
        assert me.status_code == 200
        assert me.json()["user_id"] == "demo"
        assert me.json()["tenant_id"] == "tenant-a"
        assert me.json()["roles"] == ["admin"]

        remote = httpx.ASGITransport(app=app, client=("192.0.2.1", 80))
        async with httpx.AsyncClient(transport=remote, base_url="http://test") as external:
            ext_resp = await external.post(
                "/api/v1/auth/login", json={"username": "demo", "password": password}
            )
            assert ext_resp.status_code == 401


async def test_dev_login_extra_accounts_and_guest_flow(
    jwt_settings: Settings, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from cryptography.hazmat.primitives.serialization import NoEncryption, PrivateFormat

    priv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_path = tmp_path / "issuer_private.pem"
    pub_path = tmp_path / "issuer.pem"
    priv_path.write_bytes(
        priv_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    )
    pub_path.write_bytes(
        priv_key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    )
    admin_pwd = secrets.token_urlsafe(12)
    user_pwd = secrets.token_urlsafe(12)

    # 默认关闭时，/api/v1/auth/guest 同样不放行
    disabled_app = identity_app(jwt_settings)
    async with (
        disabled_app.router.lifespan_context(disabled_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=disabled_app), base_url="http://test"
        ) as client,
    ):
        resp = await client.post("/api/v1/auth/guest")
        assert resp.status_code == 401

    # 重复用户名启动 fail-closed 报错
    dup_settings = jwt_settings.model_copy(
        update={
            "app_env": "test",
            "auth_jwt_public_key_path": str(pub_path),
            "auth_jwt_private_key_path": str(priv_path),
            "auth_dev_login_enabled": True,
            "auth_dev_login_username": "admin",
            "auth_dev_login_password": SecretStr(admin_pwd),
            "auth_dev_login_extra_accounts": SecretStr(f"admin:{user_pwd}:user"),
        }
    )
    dup_app = create_app(dup_settings)
    dup_app.state.container.checkpoint_store.initialize = AsyncMock()
    with pytest.raises(ValueError, match="重复"):
        async with dup_app.router.lifespan_context(dup_app):
            pytest.fail("unexpected startup with duplicate username")

    # 简写多账号 + 访客登录完整链路
    shorthand_settings = jwt_settings.model_copy(
        update={
            "app_env": "test",
            "auth_jwt_public_key_path": str(pub_path),
            "auth_jwt_private_key_path": str(priv_path),
            "auth_dev_login_enabled": True,
            "auth_dev_login_username": "admin",
            "auth_dev_login_password": SecretStr(admin_pwd),
            "auth_dev_login_tenant_id": "tenant-a",
            "auth_dev_login_roles": "admin",
            "auth_dev_login_extra_accounts": SecretStr(f"user:{user_pwd}:user"),
            "auth_dev_guest_login_enabled": True,
            "auth_dev_login_ttl_seconds": 3600,
        }
    )
    app = identity_app(shorthand_settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        bad = await client.post(
            "/api/v1/auth/login", json={"username": "user", "password": "wrong"}
        )
        assert bad.status_code == 401
        assert bad.json()["detail"]["error"] == "INVALID_CREDENTIALS"
        assert user_pwd not in bad.text and user_pwd not in caplog.text

        user_login = await client.post(
            "/api/v1/auth/login", json={"username": "user", "password": user_pwd}
        )
        assert user_login.status_code == 200
        user_payload = user_login.json()
        assert user_payload["user_id"] == "user"
        assert user_payload["tenant_id"] == "tenant-a"
        assert user_payload["tenant_roles"] == ["user"]
        assert user_pwd not in user_login.text

        me_user = await client.get(
            "/test-identity", headers={"Authorization": f"Bearer {user_payload['access_token']}"}
        )
        assert me_user.status_code == 200
        assert me_user.json()["user_id"] == "user"
        assert me_user.json()["roles"] == ["user"]

        guest_login = await client.post("/api/v1/auth/guest")
        assert guest_login.status_code == 200
        guest_payload = guest_login.json()
        assert guest_payload["user_id"] == "guest"
        assert guest_payload["tenant_id"] == "tenant-a"
        assert guest_payload["tenant_roles"] == ["guest"]

        me_guest = await client.get(
            "/test-identity", headers={"Authorization": f"Bearer {guest_payload['access_token']}"}
        )
        assert me_guest.status_code == 200
        assert me_guest.json()["user_id"] == "guest"
        assert me_guest.json()["tenant_id"] == "tenant-a"
        assert me_guest.json()["roles"] == ["guest"]

        remote = httpx.ASGITransport(app=app, client=("192.0.2.1", 80))
        async with httpx.AsyncClient(transport=remote, base_url="http://test") as external:
            ext_guest = await external.post("/api/v1/auth/guest")
            assert ext_guest.status_code == 401

    # JSON 数组格式额外账号 + 显式关闭访客登录返回 403 GUEST_LOGIN_DISABLED
    json_accounts = json.dumps(
        [{"username": "analyst", "password": user_pwd, "roles": ["user"], "tenant_id": "tenant-b"}]
    )
    json_settings = shorthand_settings.model_copy(
        update={
            "auth_dev_login_extra_accounts": SecretStr(json_accounts),
            "auth_dev_guest_login_enabled": False,
        }
    )
    json_app = identity_app(json_settings)
    async with (
        json_app.router.lifespan_context(json_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=json_app), base_url="http://test"
        ) as client,
    ):
        analyst_resp = await client.post(
            "/api/v1/auth/login", json={"username": "analyst", "password": user_pwd}
        )
        assert analyst_resp.status_code == 200
        analyst_payload = analyst_resp.json()
        assert analyst_payload["user_id"] == "analyst"
        assert analyst_payload["tenant_id"] == "tenant-b"
        assert analyst_payload["tenant_roles"] == ["user"]

        guest_disabled = await client.post("/api/v1/auth/guest")
        assert guest_disabled.status_code == 403
        assert guest_disabled.json()["detail"]["error"] == "GUEST_LOGIN_DISABLED"
