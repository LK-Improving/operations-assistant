from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from extensions.files.ecommerce_seed import write_ecommerce_csv_files  # noqa: E402


def main() -> None:
    out_dir = Path("data/samples/ecommerce")
    written = write_ecommerce_csv_files(out_dir)
    for alias, path in written.items():
        size_kb = path.stat().st_size / 1024
        print(f"wrote {alias:12s} -> {path} ({size_kb:.1f} KB)")


if __name__ == "__main__":
    main()
