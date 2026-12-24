from __future__ import annotations

# ruff: noqa: E402
import argparse
import asyncio
import os
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import get_settings
from domain.db import create_domain_db_resources
from domain.metrics.service import MetricsService, shanghai_today

DEFAULT_CSV = PROJECT_ROOT / "scripts" / "samples" / "ops_metrics_30d.csv"


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    app_env = os.getenv("APP_ENV", settings.app_env).strip().lower()
    if app_env == "prod" and not args.allow_non_dev:
        print("拒绝执行：APP_ENV=prod 时需显式传入 --allow-non-dev 才允许执行导入脚本。", file=sys.stderr)
        return 1

    csv_path = Path(args.csv).resolve()
    if not csv_path.is_file():
        print(f"未找到 CSV 文件：{csv_path}", file=sys.stderr)
        return 1

    anchor = date.fromisoformat(args.anchor_date) if args.anchor_date else shanghai_today()
    db = create_domain_db_resources(settings, database_url=args.database_url or None)
    try:
        svc = MetricsService(db, app_env=app_env)
        result = await svc.import_csv_file(
            tenant_id=args.tenant_id,
            ingested_by="scripts/seed_metrics.py",
            csv_path=csv_path,
            anchor_date=anchor,
        )
        print(
            f"OK: 已幂等导入 tenant_id={result.tenant_id} "
            f"source={result.source} "
            f"anchor_date={anchor.isoformat()} (Asia/Shanghai) "
            f"range={result.range_start}..{result.range_end} "
            f"days={result.imported_days} "
            f"channel_rows={result.imported_channel_rows}"
        )
        return 0
    finally:
        await db.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="幂等导入脱敏运营指标 CSV 到 PostgreSQL/SQLite（默认按 Asia/Shanghai 对齐今日）"
    )
    parser.add_argument("--tenant-id", required=True, help="目标租户 ID（必填，严禁隐式跨租户写入）")
    parser.add_argument("--csv", default=str(DEFAULT_CSV), help="CSV 文件路径（默认 31 天 4 渠道样本）")
    parser.add_argument(
        "--anchor-date",
        default="",
        help="相对偏移 day_offset=0 对应的自然日 YYYY-MM-DD（默认 Asia/Shanghai 当日）",
    )
    parser.add_argument("--database-url", default="", help="可选覆盖 DATABASE_URL")
    parser.add_argument("--allow-non-dev", action="store_true", help="显式允许在 prod 环境下执行")
    return asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
