"""HTTP 身份验证。签发方只为一个已核验的租户签发访问令牌。"""

from __future__ import annotations

import re
import time
from pathlib import Path
from secrets import compare_digest
from typing import Literal, Protocol

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, RSAPublicKey
from cryptography.hazmat.primitives.serialization import (
    load_pem_private_key,
    load_pem_public_key,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator

from config.settings import Settings


class AuthenticationError(Exception):
    """调用方统一返回 401，不回显原始凭证或验证细节。"""


class AuthenticatedIdentity(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)
    tenant_id: str = Field(min_length=1, max_length=128)
    tenant_roles: tuple[Literal["guest", "user", "admin"], ...] = Field(min_length=1)

    @field_validator("user_id", "tenant_id")
    @classmethod
    def validate_identifier(cls, value: str) -> str:
        if not value.isprintable() or value != value.strip():
            raise ValueError("Invalid identity identifier")
        return value


class IdentityProvider(Protocol):
    async def authenticate(self, token: str) -> AuthenticatedIdentity: ...


class JWTIdentityProvider:
    def __init__(self, issuer: str, audience: str, public_key_path: str) -> None:
        if not all(s and s == s.strip() for s in (issuer, audience, public_key_path)):
            raise ValueError(
                "JWT 模式需要 AUTH_JWT_ISSUER、AUTH_JWT_AUDIENCE 和 AUTH_JWT_PUBLIC_KEY_PATH"
            )
        try:
            key = load_pem_public_key(Path(public_key_path).read_bytes())
        except (OSError, ValueError, UnsupportedAlgorithm) as exc:
            raise ValueError("无法读取 JWT 签发方的 PEM 公钥") from exc
        if not isinstance(key, RSAPublicKey) or key.key_size < 2048:
            raise ValueError("JWT 验签需要至少 2048 位的 RSA 公钥")
        self._key = key
        self._issuer = issuer
        self._audience = audience

    async def authenticate(self, token: str) -> AuthenticatedIdentity:
        try:
            claims = jwt.decode(
                token,
                self._key,
                algorithms=["RS256"],
                issuer=self._issuer,
                audience=self._audience,
                options={
                    "require": ["iss", "aud", "exp", "sub", "tenant_id", "tenant_roles"],
                    "strict_aud": True,
                },
            )
            for name in ("exp", "nbf", "iat"):
                if name in claims and type(claims[name]) is not int:
                    raise AuthenticationError
            # 通用 roles 和 platform_roles 均不参与运行时角色映射。
            return AuthenticatedIdentity(
                user_id=claims["sub"],
                tenant_id=claims["tenant_id"],
                tenant_roles=claims["tenant_roles"],
            )
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError):
            raise AuthenticationError from None


class MockIdentityProvider:
    """单一服务端测试身份。凭证只验证访问权，不能选择用户或角色。"""

    def __init__(self, token: str) -> None:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", token):
            raise ValueError("本地 AUTH_MOCK_TOKEN 需要 32～128 个 URL 安全字符")
        self._token = token

    async def authenticate(self, token: str) -> AuthenticatedIdentity:
        if not token.isascii() or not compare_digest(token, self._token):
            raise AuthenticationError
        return AuthenticatedIdentity(
            user_id="local_guest", tenant_id="mock", tenant_roles=("guest",)
        )


def create_identity_provider(settings: Settings) -> IdentityProvider:
    if settings.server_allow_header_identity:
        raise ValueError("身份头已停用，请移除 SERVER_ALLOW_HEADER_IDENTITY 或设置为 false")
    if settings.auth_mode == "mock":
        if settings.app_env not in {"dev", "test"}:
            raise ValueError("AUTH_MODE=mock 仅允许在 dev/test 环境使用")
        return MockIdentityProvider(settings.auth_mock_token.get_secret_value())
    return JWTIdentityProvider(
        settings.auth_jwt_issuer,
        settings.auth_jwt_audience,
        settings.auth_jwt_public_key_path,
    )


class IssuedToken(BaseModel):
    """本地开发登录签发结果（不含密码原文）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    expires_at: int
    user_id: str
    tenant_id: str
    tenant_roles: tuple[Literal["guest", "user", "admin"], ...]


class DevLoginProvider:
    """仅限本机 dev/test 环境使用的单账号登录签发器（用配置 RSA 私钥签发短期 RS256 JWT）。"""

    def __init__(
        self,
        *,
        username: str,
        password: str,
        issuer: str,
        audience: str,
        private_key_path: str,
        tenant_id: str,
        tenant_roles: tuple[Literal["guest", "user", "admin"], ...],
        ttl_seconds: int = 86400,
    ) -> None:
        cleaned_user = username.strip()
        if not cleaned_user or not password:
            raise ValueError("启用本地开发登录需要配置 AUTH_DEV_LOGIN_USERNAME 与 AUTH_DEV_LOGIN_PASSWORD")
        if not all(s and s == s.strip() for s in (issuer, audience, private_key_path, tenant_id)):
            raise ValueError(
                "启用本地开发登录需要 AUTH_JWT_ISSUER、AUTH_JWT_AUDIENCE、AUTH_JWT_PRIVATE_KEY_PATH 与 AUTH_DEV_LOGIN_TENANT_ID"
            )
        if not tenant_roles:
            raise ValueError("AUTH_DEV_LOGIN_ROLES 至少需要一个合法角色（guest / user / admin）")
        try:
            key = load_pem_private_key(Path(private_key_path).read_bytes(), password=None)
        except (OSError, ValueError, TypeError, UnsupportedAlgorithm) as exc:
            raise ValueError("无法读取 JWT 签发方的 PEM 私钥") from exc
        if not isinstance(key, RSAPrivateKey) or key.key_size < 2048:
            raise ValueError("JWT 签发需要至少 2048 位的 RSA 私钥")
        self._username_bytes = cleaned_user.encode("utf-8")
        self._password_bytes = password.encode("utf-8")
        self._private_key = key
        self._issuer = issuer
        self._audience = audience
        self._user_id = cleaned_user
        self._tenant_id = tenant_id
        self._tenant_roles = tenant_roles
        self._ttl_seconds = max(60, int(ttl_seconds))

    def authenticate_and_issue(self, username: str, password: str) -> IssuedToken:
        user_ok = compare_digest(username.strip().encode("utf-8"), self._username_bytes)
        pwd_ok = compare_digest(password.encode("utf-8"), self._password_bytes)
        if not (user_ok and pwd_ok):
            raise AuthenticationError
        now = int(time.time())
        exp = now + self._ttl_seconds
        claims = {
            "iss": self._issuer,
            "aud": self._audience,
            "iat": now,
            "nbf": now,
            "exp": exp,
            "sub": self._user_id,
            "tenant_id": self._tenant_id,
            "tenant_roles": list(self._tenant_roles),
        }
        token = jwt.encode(claims, self._private_key, algorithm="RS256")
        return IssuedToken(
            access_token=token,
            expires_in=self._ttl_seconds,
            expires_at=exp,
            user_id=self._user_id,
            tenant_id=self._tenant_id,
            tenant_roles=self._tenant_roles,
        )


def create_dev_login_provider(settings: Settings) -> DevLoginProvider | None:
    if not settings.auth_dev_login_enabled:
        return None
    if settings.app_env not in {"dev", "test"}:
        raise ValueError("AUTH_DEV_LOGIN_ENABLED 仅允许在 dev/test 环境使用")
    if settings.auth_mode != "jwt":
        raise ValueError("启用本地开发登录需要 AUTH_MODE=jwt")
    allowed = {"guest", "user", "admin"}
    raw_roles = [r.strip().lower() for r in settings.auth_dev_login_roles.split(",") if r.strip()]
    if not raw_roles or any(r not in allowed for r in raw_roles):
        raise ValueError("AUTH_DEV_LOGIN_ROLES 仅允许 guest / user / admin")
    validated_roles: tuple[Literal["guest", "user", "admin"], ...] = tuple(raw_roles)  # type: ignore[assignment]
    return DevLoginProvider(
        username=settings.auth_dev_login_username,
        password=settings.auth_dev_login_password.get_secret_value(),
        issuer=settings.auth_jwt_issuer,
        audience=settings.auth_jwt_audience,
        private_key_path=settings.auth_jwt_private_key_path,
        tenant_id=settings.auth_dev_login_tenant_id,
        tenant_roles=validated_roles,
        ttl_seconds=settings.auth_dev_login_ttl_seconds,
    )
