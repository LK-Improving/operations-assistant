from __future__ import annotations

# ruff: noqa: E402
import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from extensions.files.models import FilesConfig
from extensions.files.storage import FileStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="清理超过 TTL 的临时上传附件（同时删除原文件与 .meta.json，跳过软链接与越界路径）",
    )
    parser.add_argument("--ttl-hours", type=int, default=None, help="覆盖 FILES_TTL_HOURS（默认 24 小时）")
    parser.add_argument("--upload-dir", type=str, default=None, help="覆盖 FILES_UPLOAD_DIR")
    parser.add_argument("--dry-run", action="store_true", help="仅列出待清理附件 ID，不执行实际删除")
    args = parser.parse_args(argv)

    config = FilesConfig.from_env()
    if args.upload_dir:
        config = config.model_copy(update={"upload_dir": args.upload_dir})
    store = FileStore(config)
    result = store.cleanup_expired(ttl_hours=args.ttl_hours, dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
