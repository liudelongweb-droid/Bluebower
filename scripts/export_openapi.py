"""把 FastAPI 的 OpenAPI schema 导出成文件，给 `npm run gen:api` 用。

    uv run python scripts/export_openapi.py            # → apps/web/openapi.json
    uv run python scripts/export_openapi.py --out -    # → stdout

## 为什么不直接对着跑起来的服务生成

`npm run gen:api` 原本写的是 `openapi-typescript http://localhost:8000/api/openapi.json`。
那条路要求先起 API、而起 API 要求先有 Postgres 和 .env —— 于是「重新生成前端类型」
成了一件需要准备环境的事，而它本该是一条命令。**从没跑过一次**，前端类型至今是
手写的，这就是原因。

`app.openapi()` 不跑 lifespan，也就不连数据库：这个脚本 import 应用、要一份
schema、写盘，全程离线。CI 里也就能跑 —— 一个需要数据库才能校验的契约，
在 PR 上没人会去校验。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

DEFAULT_OUT = Path("apps/web/openapi.json")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        default=str(DEFAULT_OUT),
        help="输出路径，`-` 表示 stdout",
    )
    args = parser.parse_args()

    # import 放在函数里：`--help` 不该为了打一段帮助文字去加载整个应用
    from bluebower_api.main import app

    schema = json.dumps(app.openapi(), indent=2, ensure_ascii=False, sort_keys=True) + "\n"

    if args.out == "-":
        sys.stdout.write(schema)
        return 0

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(schema, encoding="utf-8")
    print(f"wrote {out} ({len(schema):,} bytes)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
