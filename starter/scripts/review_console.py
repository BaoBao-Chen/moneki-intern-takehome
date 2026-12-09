"""搬山审核台的启动/测试入口。

Makefile 里不直接写中文路径，统一由这个脚本解析 `搬山/review_app`。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT.parents[1] / "搬山" / "review_app"


def main() -> int:
    parser = argparse.ArgumentParser(description="搬山审核台")
    parser.add_argument("command", choices=("serve", "test"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8011)
    args = parser.parse_args()

    if not (APP_DIR / "app.py").is_file():
        print("找不到审核台：%s" % APP_DIR, file=sys.stderr)
        return 1

    if args.command == "test":
        return subprocess.call(
            [sys.executable, "-m", "pytest", str(APP_DIR / "tests"), "-q"],
            cwd=str(ROOT),
        )

    sys.path.insert(0, str(APP_DIR))
    import uvicorn

    uvicorn.run("app:app", host=args.host, port=args.port, app_dir=str(APP_DIR))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
