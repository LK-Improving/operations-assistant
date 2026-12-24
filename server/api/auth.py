from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from server.auth import AuthenticationError, IssuedToken
from server.dependencies import ContainerDep

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=256)


@router.post("/login", response_model=IssuedToken)
async def dev_login(
    body: LoginRequest,
    container: ContainerDep,
) -> IssuedToken:
    """仅限本机 dev/test 环境的账号密码登录接口（签发短期 RS256 JWT）。"""
    provider = container.dev_login_provider
    if provider is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "AUTH_UNAVAILABLE", "message": "本地开发登录服务尚未初始化。"},
        )
    try:
        return provider.authenticate_and_issue(body.username, body.password)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=401,
            detail={"error": "INVALID_CREDENTIALS", "message": "账号或密码错误。"},
        ) from exc
