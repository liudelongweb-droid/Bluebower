"""沙箱子进程 —— 唯一会 exec 模型所写代码的地方。design.md §3.2。

    python -I _sandbox_child.py   < request.json > response.json

**只用标准库，且不从本包 import 任何东西。** 它虽然放在包目录里，却是被按路径
启动的（见 sandbox.py 的 `_CHILD`）—— 加一条 `from .vic_sales import ...` 会让
它只能用 `-m` 跑，而那要先导入 anthropic + polars 整条链，每个候选多花约 1.5s。

请求（stdin，一行 JSON）：
    {"code": "...", "grids": {"名字": [[单元格, ...], ...]}}

响应（stdout，一行 JSON）：
    {"ok": true,  "outcomes": {"名字": {"header": [列, 行] | null, "periods": {"列": "2026Q1"}}}}
    {"ok": false, "error": "一句话"}

## 这一层拦得住什么，拦不住什么

拦得住：**误伤**。受限 builtins 挡掉 `open` / `eval` / `__import__` 的自由使用，
import 白名单挡掉 `os`、`subprocess`、`socket`，父进程的超时挡掉死循环，
精简过的环境变量让子进程连 `ANTHROPIC_API_KEY` 都读不到。

拦不住：**蓄意逃逸**。CPython 的受限执行从来不是安全边界 —— 沿着对象图爬回
`object.__subclasses__()` 是公开手法，本文件不假装能防它。真正的边界是三条
**结构性**的：这段代码只在本地开发者的机器上、由本地开发者手动触发时才会跑；
它的输出不进生产，只能变成一个等人 review 的 PR；父进程从不 exec 它，只重放
它返回的两个数据结构（见 sandbox.py）。

要真正的隔离，那是容器或 gVisor 的事，不是 `__builtins__` 的事。
"""

from __future__ import annotations

import json
import sys
from typing import Any

ALLOWED_IMPORTS = frozenset(
    {"re", "math", "datetime", "itertools", "collections", "collections.abc", "string", "typing"}
)
"""解析表头用得到的纯计算模块。`os` / `sys` / `pathlib` / `subprocess` 不在其中 ——
重写的是「怎么读表头」，那件事不需要碰文件系统。"""

_BLOCKED_BUILTINS = frozenset(
    {"open", "eval", "exec", "compile", "input", "breakpoint", "help", "memoryview", "vars"}
)


def _guarded_import(
    name: str,
    globals_: dict[str, Any] | None = None,
    locals_: dict[str, Any] | None = None,
    fromlist: tuple[str, ...] = (),
    level: int = 0,
) -> Any:
    root = name.split(".")[0]
    if name not in ALLOWED_IMPORTS and root not in ALLOWED_IMPORTS:
        raise ImportError(f"import {name!r} is not allowed in the repair sandbox")
    return __import__(name, globals_, locals_, fromlist, level)


def _namespace() -> dict[str, Any]:
    import builtins

    safe = {
        name: getattr(builtins, name)
        for name in dir(builtins)
        if not name.startswith("_") and name not in _BLOCKED_BUILTINS
    }
    safe["__import__"] = _guarded_import
    return {"__builtins__": safe, "__name__": "candidate_strategy"}


def _outcome(namespace: dict[str, Any], rows: list[list[str]]) -> dict[str, Any]:
    locate = namespace["locate_header"]
    map_periods = namespace["map_periods"]

    located = locate(rows)
    header: list[int] | None = None
    header_rows = range(0)
    if located is not None:
        col, row = located
        header = [int(col), int(row)]
        header_rows = range(int(row))

    periods = map_periods(rows, header_rows)
    return {
        "header": header,
        # JSON 的键只能是字符串；父进程转回 int
        "periods": {str(int(col)): str(quarter) for col, quarter in dict(periods).items()},
    }


def main() -> int:
    request: dict[str, Any] = json.loads(sys.stdin.read())
    namespace = _namespace()

    try:
        exec(compile(request["code"], "<candidate_strategy>", "exec"), namespace)
    # 捕获 Exception 而不是具体类型：任何失败都要变成给模型的一句话
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__} while defining: {exc}"}))
        return 0

    for required in ("locate_header", "map_periods"):
        if not callable(namespace.get(required)):
            print(json.dumps({"ok": False, "error": f"no callable named {required!r} was defined"}))
            return 0

    outcomes: dict[str, Any] = {}
    grids: dict[str, list[list[str]]] = request["grids"]
    for name, rows in grids.items():
        try:
            outcomes[name] = _outcome(namespace, rows)
        except Exception as exc:
            print(
                json.dumps({"ok": False, "error": f"{type(exc).__name__} on grid {name!r}: {exc}"})
            )
            return 0

    print(json.dumps({"ok": True, "outcomes": outcomes}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
