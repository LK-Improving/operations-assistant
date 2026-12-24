from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_KEY_DIR = PROJECT_ROOT / "data" / "dev_auth"


def _ensure_keypair(key_dir: Path, *, rotate: bool = False) -> tuple[Path, Path]:
    key_dir.mkdir(parents=True, exist_ok=True)
    priv_path = key_dir / "issuer_private.pem"
    pub_path = key_dir / "issuer.pem"
    if rotate or not priv_path.is_file() or not pub_path.is_file():
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        priv_path.write_bytes(
            private_key.private_bytes(
                encoding=Encoding.PEM,
                format=PrivateFormat.PKCS8,
                encryption_algorithm=NoEncryption(),
            )
        )
        pub_path.write_bytes(
            private_key.public_key().public_bytes(
                encoding=Encoding.PEM,
                format=PublicFormat.SubjectPublicKeyInfo,
            )
        )
    return priv_path, pub_path


def issue_dev_jwt(
    *,
    private_key_path: Path,
    issuer: str,
    audience: str,
    sub: str,
    tenant_id: str,
    roles: list[str],
    ttl_seconds: int = 3600,
) -> str:
    now = int(time.time())
    claims = {
        "iss": issuer,
        "aud": audience,
        "iat": now,
        "nbf": now,
        "exp": now + max(60, int(ttl_seconds)),
        "sub": sub,
        "tenant_id": tenant_id,
        "tenant_roles": roles,
    }
    return jwt.encode(claims, private_key_path.read_bytes(), algorithm="RS256")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="本地开发离线 RS256 JWT 签发工具（严禁用于生产环境）"
    )
    parser.add_argument("--key-dir", default=str(DEFAULT_KEY_DIR))
    parser.add_argument("--rotate", action="store_true", help="重新生成 2048 位 RSA 密钥对")
    parser.add_argument("--issuer", default=os.getenv("AUTH_JWT_ISSUER") or "https://dev-issuer.local")
    parser.add_argument("--audience", default=os.getenv("AUTH_JWT_AUDIENCE") or "operations-assistant-dev")
    parser.add_argument("--sub", default="dev_admin")
    parser.add_argument("--tenant-id", default="tenant-a")
    parser.add_argument("--roles", default="admin", help="逗号分隔：guest,user,admin")
    parser.add_argument("--ttl", type=int, default=3600, help="有效期秒数（默认 3600）")
    parser.add_argument("--token-only", action="store_true", help="仅输出 JWT 字符串")
    parser.add_argument("--allow-non-dev", action="store_true", help="显式允许在非 dev/test 下执行")
    args = parser.parse_args()

    app_env = os.getenv("APP_ENV", "dev").strip().lower()
    if app_env == "prod" and not args.allow_non_dev:
        print("拒绝执行：APP_ENV=prod 时禁止运行本地开发 JWT 签发脚本。", file=sys.stderr)
        return 1

    roles = [r.strip().lower() for r in args.roles.split(",") if r.strip()]
    allowed = {"guest", "user", "admin"}
    if not roles or any(r not in allowed for r in roles):
        print(f"非法角色 {roles}，仅允许 guest / user / admin。", file=sys.stderr)
        return 1

    key_dir = Path(args.key_dir).resolve()
    priv_path, pub_path = _ensure_keypair(key_dir, rotate=args.rotate)
    token = issue_dev_jwt(
        private_key_path=priv_path,
        issuer=args.issuer.strip(),
        audience=args.audience.strip(),
        sub=args.sub.strip(),
        tenant_id=args.tenant_id.strip(),
        roles=roles,
        ttl_seconds=args.ttl,
    )

    if args.token_only:
        print(token)
        return 0

    print("=== 本地开发 RS256 密钥与短期 JWT 已生成 ===")
    print(f"私钥（请勿提交）: {priv_path}")
    print(f"公钥（写入 .env）: {pub_path}")
    print()
    print("请在 .env 中配置以下项以启用管理员 JWT 鉴权：")
    print("  AUTH_MODE=jwt")
    print(f"  AUTH_JWT_ISSUER={args.issuer.strip()}")
    print(f"  AUTH_JWT_AUDIENCE={args.audience.strip()}")
    print(f"  AUTH_JWT_PUBLIC_KEY_PATH={pub_path.as_posix()}")
    print()
    print(f"身份: sub={args.sub.strip()} tenant_id={args.tenant_id.strip()} tenant_roles={roles} ttl={args.ttl}s")
    print("Bearer Token:")
    print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
