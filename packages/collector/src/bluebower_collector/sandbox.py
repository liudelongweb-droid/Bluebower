"""跑候选解析策略 —— 父进程这一侧。design.md §3.2。

**父进程一次也不 exec 模型写的代码。** 子进程（`_sandbox_child`）跑完之后回来的
是两个纯数据结构：表头位置和「列 → 季度」的映射。父进程把这两样**重放**成一个
`ParseStrategy`，再喂给受信任的 `parse_grid`。

这个安排换来的东西是：数值清洗、逐行迭代、合理性规则、golden 抽查全都留在受信任
代码里。模型能影响的只有「读哪一列」，而不能影响「读出来算不算过」—— 一个能自己
写校验结果的修复 agent，产出的是一个必然通过的补丁。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .vic_sales import Grid, ParseStrategy

log = logging.getLogger(__name__)

_CHILD = Path(__file__).with_name("_sandbox_child.py")
"""⚠️ 按**路径**跑，不是 `python -m bluebower_collector._sandbox_child`。

`-m` 会先导入父包，也就是 anthropic + polars + telemetry 整条链（约 1.5s，
每个候选一次）。子进程一个都不需要它们。按路径跑还顺带让 `-I` 成立 ——
隔离模式下 PYTHONPATH 与 user site 都不生效，而这段代码本来就只用标准库。
"""

CANDIDATE_TIMEOUT_S = 15.0
"""单次候选执行的墙钟上限。表头解析是几十行的纯计算，秒级已经宽裕得离谱 ——
这个数字防的是死循环，不是性能。"""

_ENV_PASSTHROUGH = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LD_LIBRARY_PATH")
"""传给子进程的环境变量白名单。**不是** `os.environ.copy()` —— 那会把
`ANTHROPIC_API_KEY`、`DATABASE_URL` 一起递给一段刚写出来的代码。
SYSTEMROOT 在 Windows 上不给会让解释器起不来。"""


@dataclass(frozen=True, slots=True)
class StrategyOutcome:
    """候选策略在一个网格上给出的答案。"""

    header: tuple[int, int] | None
    periods: dict[int, str] = field(default_factory=dict)

    def as_strategy(self) -> ParseStrategy:
        """把记录下来的答案重放成一个 `ParseStrategy`。

        两个函数都忽略入参 —— 它们不是在解析，而是在复述子进程已经算完的结果。
        每个网格各自重放各自的那一份，所以「忽略 grid」不会串味。
        """
        return ParseStrategy(
            locate_header=lambda _grid: self.header,
            map_periods=lambda _grid, _rows: dict(self.periods),
            name="candidate",
        )


@dataclass(frozen=True, slots=True)
class CandidateRun:
    ok: bool
    outcomes: dict[str, StrategyOutcome] = field(default_factory=dict)
    error: str = ""
    """失败原因，写成一句能直接发回给模型的话。"""


async def run_candidate(
    code: str,
    grids: dict[str, Grid],
    *,
    timeout_s: float = CANDIDATE_TIMEOUT_S,
) -> CandidateRun:
    """在子进程里跑候选代码，拿回它对每个网格的答案。

    **任何失败都是一句话，不是一个异常**：语法错、缺函数、越界、超时，对修复
    循环而言都是「这次不行，原因是」，而模型能据此改的正是那句原因。
    """
    request = json.dumps({"code": code, "grids": grids})
    env = {name: os.environ[name] for name in _ENV_PASSTHROUGH if name in os.environ}

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(_CHILD),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(request.encode("utf-8")), timeout=timeout_s
        )
    except TimeoutError:
        process.kill()
        await process.wait()
        return CandidateRun(False, error=f"candidate did not finish within {timeout_s:.0f}s")

    if process.returncode != 0:
        detail = stderr.decode("utf-8", "replace").strip().splitlines()
        return CandidateRun(
            False,
            error=f"sandbox exited {process.returncode}: {detail[-1] if detail else 'no output'}",
        )

    try:
        payload: dict[str, Any] = json.loads(stdout.decode("utf-8", "replace"))
    except ValueError:
        return CandidateRun(False, error="sandbox produced output that was not JSON")

    if not payload.get("ok"):
        return CandidateRun(False, error=str(payload.get("error", "unknown sandbox failure")))

    outcomes: dict[str, StrategyOutcome] = {}
    for name, raw in dict(payload["outcomes"]).items():
        header = raw.get("header")
        outcomes[str(name)] = StrategyOutcome(
            header=(int(header[0]), int(header[1])) if header else None,
            periods={int(col): str(quarter) for col, quarter in dict(raw["periods"]).items()},
        )
    return CandidateRun(True, outcomes=outcomes)
