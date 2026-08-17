"""Schema 自愈。design.md §3.2 的 agentic 部分。

**这是本系统第二个真正的 agent**（第一个是 Research，§3.3）。它是 agent 而不是
一次结构化调用，理由和 Research 同源：终止条件归模型 —— 看几行样本才够判断这次
漂移是什么形状、改一版还是改三版、什么时候可以提交，都不是一个能写死的循环边界。

## 修的是什么

只有两个函数：`locate_header` 与 `map_periods`（vic_sales.py 的 `ParseStrategy`）。
不是「重写解析器」—— 数值清洗、逐行迭代、合理性规则、golden 抽查全部留在受信任
代码里。模型能影响「读哪一列」，影响不了「读出来算不算过」。让模型能改校验，
产出的就是一个必然通过的补丁。

## 护栏（§3.2）

  · 工具调用上限 8 次 —— 由本模块的闭包计数，不指望模型自觉
  · 墙钟超时 —— 与 Research 同一个理由：卡住的循环要能被人叫停
  · 候选代码只在子进程沙箱里跑（sandbox.py），父进程只重放它的输出
  · **产物是提案，不是修复**：本模块不写任何源文件，`SchemaRepairProposal`
    回到调用方手里，由人变成一个 PR

最后一条是整段代码里最该保留的一条。一个能自动把自己写的解析器合进主干的系统，
在数据源那天恰好只是多了一行空表头时，会安静地把一整个季度的中位价解析成零。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from anthropic import beta_async_tool
from bluebower_contracts import FixtureVerdict, PropertyType, SchemaRepairProposal
from bluebower_telemetry import ROUTES, InstrumentedAnthropic, tool_span

from . import vic_sales
from .golden import DRIFT_SAMPLE_NAME, GoldenGrid, golden_set, load_golden
from .sandbox import CandidateRun, run_candidate
from .vic_sales import HEADER_SCAN_ROWS, Grid, ParseStrategy, parse_grid, read_grid

log = logging.getLogger(__name__)

MAX_TOOL_CALLS = 8
"""§3.2 的护栏。8 次够看两轮结构 + 试两版代码 + 提交一次；再多通常是模型在
把同一个错误换个写法重试，而那时候人看一眼比再花 8 次工具调用便宜。"""

WALL_CLOCK_TIMEOUT_S = 420.0
"""比 Research 的 180s 宽：这条路每次 `run_parser` 都要起一个子进程。"""

_GOLDEN_ROW_RANGE = (1, 1_000_000)
"""golden 快照只有十几行，生产那条「suburb 行数应在 200..1200」的规则对它必然
失败。fixture 的行数由 `GoldenGrid.expected_suburb_rows` **精确**校验，比区间更严，
所以这里把区间放开不是放水。"""


@dataclass(frozen=True, slots=True)
class DriftSample:
    """这次要修的那份数据。可以来自真实文件，也可以是内置的漂移快照。"""

    name: str
    rows: Grid
    property_type: PropertyType
    violations: list[str]
    """当前策略在它上面的失败原因 —— 修复循环的起点。"""
    expected: GoldenGrid | None = None
    """已知的正确答案。真实文件没有（那正是要修的原因），内置快照有 ——
    有的时候验证会连抽查一起做，于是自测能断言修复真的读对了列，而不只是没报错。"""


def sample_from_grid(
    name: str,
    rows: Grid,
    *,
    property_type: PropertyType,
    expected: GoldenGrid | None = None,
) -> DriftSample:
    """用当前策略试一次，把失败原因带上。"""
    result = parse_grid(
        rows,
        property_type=property_type,
        row_range=_GOLDEN_ROW_RANGE if expected is not None else vic_sales.SUBURB_ROW_RANGE,
    )
    violations = result.violations or (expected.complaints(result) if expected else [])
    return DriftSample(name, rows, property_type, violations, expected)


def sample_from_file(path: Path, *, property_type: PropertyType) -> DriftSample:
    return sample_from_grid(path.name, read_grid(path), property_type=property_type)


def drift_sample() -> DriftSample:
    """内置的漂移快照。没有真实的新文件时用它演示与自测。"""
    golden = load_golden(DRIFT_SAMPLE_NAME)
    return sample_from_grid(
        golden.name, golden.rows, property_type=golden.property_type, expected=golden
    )


# ────────────────────────────────────────────────────────────── 验证


async def verify_candidate(
    code: str,
    sample: DriftSample,
    goldens: list[GoldenGrid],
) -> list[FixtureVerdict]:
    """候选代码在漂移样本 + 全部 golden 上各跑一次。

    **一次子进程跑完所有网格**，不是每个网格起一个：候选代码只 exec 一次，
    也就不可能出现「在 fixture A 上是一个实现、在 fixture B 上是另一个」。

    沙箱本身失败（语法错、缺函数、超时）时，每一份都记同一条原因 —— 调用方
    据此知道这次连跑都没跑起来，而不是某一份数据不对。
    """
    grids: dict[str, Grid] = {sample.name: sample.rows}
    for golden in goldens:
        grids[golden.name] = golden.rows

    run: CandidateRun = await run_candidate(code, grids)
    if not run.ok:
        return [
            FixtureVerdict(fixture=name, passed=False, violations=[run.error]) for name in grids
        ]

    verdicts: list[FixtureVerdict] = []
    for name, grid in grids.items():
        outcome = run.outcomes.get(name)
        if outcome is None:
            verdicts.append(
                FixtureVerdict(fixture=name, passed=False, violations=["sandbox skipped this grid"])
            )
            continue
        verdicts.append(_verdict(name, grid, outcome.as_strategy(), sample, goldens))
    return verdicts


def _verdict(
    name: str,
    grid: Grid,
    strategy: ParseStrategy,
    sample: DriftSample,
    goldens: list[GoldenGrid],
) -> FixtureVerdict:
    expected = next((g for g in goldens if g.name == name), None)
    if expected is None and name == sample.name:
        expected = sample.expected

    result = parse_grid(
        grid,
        property_type=expected.property_type if expected else sample.property_type,
        row_range=_GOLDEN_ROW_RANGE if expected else vic_sales.SUBURB_ROW_RANGE,
        strategy=strategy,
    )
    complaints = expected.complaints(result) if expected else list(result.violations)
    return FixtureVerdict(fixture=name, passed=not complaints, violations=complaints)


def all_passed(verdicts: list[FixtureVerdict]) -> bool:
    """**全过才算过。** 只让漂移样本过、把历史格式改坏，是这一层唯一要拦的错法。"""
    return bool(verdicts) and all(v.passed for v in verdicts)


# ────────────────────────────────────────────────────────────── 渲染（工具的返回值）


def render_columns(grid: Grid) -> str:
    """每一列在表头块里的文字，拼起来。模型据此判断哪一列是什么。"""
    height = len(grid)
    width = len(grid[0]) if grid else 0
    lines = [f"grid is {height} rows x {width} columns", "column: header text (first rows joined)"]
    for col in range(width):
        joined = " | ".join(
            grid[row][col] for row in range(min(HEADER_SCAN_ROWS, height)) if grid[row][col]
        )
        lines.append(f"  [{col}] {joined or '(empty)'}")
    return "\n".join(lines)


def render_rows(grid: Grid, start: int, count: int) -> str:
    """带行号的原始行。行号是模型要返回的坐标，所以必须显式打出来。"""
    if not grid:
        return "grid is empty"
    start = max(0, min(start, len(grid) - 1))
    stop = min(len(grid), start + max(1, count))
    lines = [f"rows {start}..{stop - 1} of {len(grid)}"]
    for row in range(start, stop):
        cells = " | ".join(f"{cell or '·'}" for cell in grid[row])
        lines.append(f"  [{row}] {cells}")
    return "\n".join(lines)


def render_verdicts(verdicts: list[FixtureVerdict]) -> str:
    lines: list[str] = []
    for verdict in verdicts:
        if verdict.passed:
            lines.append(f"PASS  {verdict.fixture}")
        else:
            lines.append(f"FAIL  {verdict.fixture}: {'; '.join(verdict.violations)}")
    return "\n".join(lines)


# ────────────────────────────────────────────────────────────── prompt

_SYSTEM = f"""You repair a data-source parser that has stopped working because the
publisher changed the file layout — not because anything is broken in the code.

The Victorian Property Sales Report is an Excel file whose header block drifts
between quarterly releases: the number of header rows changes, the suburb column
gets renamed, period labels get rewritten ("Oct-Dec 2025" one release, "Q4 2025"
the next).

## What you may change

Exactly two functions. Everything else — number cleaning, row iteration, the
sanity rules, the golden checks — is trusted code you cannot reach.

```python
def locate_header(grid: list[list[str]]) -> tuple[int, int] | None:
    \"\"\"Return (suburb_column_index, first_data_row_index), or None if the
    layout is unrecognisable. Every cell is already a stripped string; empty
    cells are "". The grid is rectangular.\"\"\"

def map_periods(grid: list[list[str]], header_rows: range) -> dict[int, str]:
    \"\"\"Return {{column_index: quarter}} for the median-price columns only.
    Quarter format is exactly "2025Q4". header_rows is range(first_data_row).\"\"\"
```

Write both functions in full, as plain module-level code. You may import only
pure-computation modules (re, math, datetime, itertools, collections, string,
typing) — the sandbox rejects anything else.

## What "done" means

Your replacement must parse the drifted sample **and** every golden fixture that
already works today. A fix that only handles the new layout is a regression, and
`submit_parser` will reject it: those older files are never re-parsed in
production, so nothing else would ever catch the breakage.

Do not special-case a fixture by name, and do not hardcode column indices that
happen to work — the next release will move them again. Recognise the layout.

## Budget

You have {MAX_TOOL_CALLS} tool calls in total. Spend them like this: look at the
structure, write a candidate, test it with `run_parser`, then `submit_parser`.
When a submission is rejected, read which fixture failed and why — the message
names the exact cell that came out wrong.

Stop as soon as `submit_parser` accepts. If you cannot get there within the
budget, say plainly what you learned and what is still wrong; a truthful dead end
is more useful to the person reading this than a guess that was never verified.
"""


def _current_implementation() -> str:
    """把生产实现原样交给模型 —— 修一段代码的起点是那段代码。

    用 `inspect.getsource` 而不是复制粘贴：复制一份就会漂，而漂掉之后模型是
    照着旧实现改的，diff 会莫名其妙地大。
    """
    parts = [
        inspect.getsource(vic_sales._locate_header),  # pyright: ignore[reportPrivateUsage]
        inspect.getsource(vic_sales._map_periods),  # pyright: ignore[reportPrivateUsage]
    ]
    constants = (
        f"HEADER_SCAN_ROWS = {vic_sales.HEADER_SCAN_ROWS}\n"
        f"SUBURB_HEADER_ALIASES = {vic_sales.SUBURB_HEADER_ALIASES}\n"
    )
    return constants + "\n" + "\n".join(parts)


def _user_prompt(sample: DriftSample, goldens: list[GoldenGrid]) -> str:
    golden_lines = "\n".join(f"  · {g.name} — {g.note}" for g in goldens)
    return f"""## The file that no longer parses

`{sample.name}` — the current strategy fails on it with:
{chr(10).join(f"  · {v}" for v in sample.violations) or "  · (no violations recorded)"}

## Golden fixtures that must keep passing

{golden_lines}

## The current implementation (this is what you are rewriting)

```python
{_current_implementation()}
```

Start by looking at the drifted file's structure.
"""


# ────────────────────────────────────────────────────────────── agent


@dataclass
class _Session:
    """一次修复循环的可变状态。工具闭包写它，循环结束后读它。"""

    calls: int = 0
    submitted_code: str = ""
    submitted_summary: str = ""
    verdicts: list[FixtureVerdict] = field(default_factory=list)
    accepted: bool = False

    def budget_left(self) -> bool:
        return self.calls < MAX_TOOL_CALLS

    def spend(self) -> str | None:
        """记一次工具调用。超预算返回要回给模型的那句话。"""
        if not self.budget_left():
            return (
                f"Tool budget exhausted ({MAX_TOOL_CALLS} calls). No further tools will run. "
                "Stop now and state what you found and what remains broken."
            )
        self.calls += 1
        return None


def build_repair_tools(
    sample: DriftSample,
    goldens: list[GoldenGrid],
    session: _Session,
) -> list[Any]:
    """工具面。§3.2 列的是 `list_columns` / `sample_rows` / `run_parser` / `submit_parser`。

    ⚠️ 设计文档里这些工具带一个 `file` 参数，这里**刻意不带**：一次循环只修一份
    数据，而一个能收路径的工具等于让模型指定读哪个文件 —— 那是它唯一能碰到文件
    系统的地方，而它本来一点也不需要碰。
    """

    @beta_async_tool
    async def list_columns() -> str:
        """The shape of the file being repaired, and the header text of every column.

        Call this first: it tells you how many header rows there are, which column
        holds the suburb names, and how the period labels are written in this release.
        """
        with tool_span("list_columns"):
            if refusal := session.spend():
                return refusal
            return render_columns(sample.rows)

    @beta_async_tool
    async def sample_rows(start: int = 0, count: int = 6) -> str:
        """Raw cells of `count` rows starting at row `start`, with row indices.

        Call this when you need to see actual data rows — for example to confirm
        where the header block ends and the suburb rows begin.
        """
        with tool_span("sample_rows"):
            if refusal := session.spend():
                return refusal
            return render_rows(sample.rows, start, count)

    @beta_async_tool
    async def run_parser(code: str) -> str:
        """Run a candidate implementation against the drifted file only, and report
        what it parsed or why it failed.

        Call this to test an idea before submitting it. It does not check the golden
        fixtures, so passing here is necessary but not sufficient.
        """
        with tool_span("run_parser"):
            if refusal := session.spend():
                return refusal
            verdicts = await verify_candidate(code, sample, [])
            return render_verdicts(verdicts)

    @beta_async_tool
    async def submit_parser(code: str, summary: str) -> str:
        """Submit a candidate as the proposed repair. It is verified against the
        drifted file **and** every golden fixture, and rejected unless all pass.

        `summary` explains what changed in the layout and how the new code handles
        both it and the old layouts; it becomes the description a human reads when
        reviewing the patch. Call this only once you expect it to pass.
        """
        with tool_span("submit_parser"):
            if refusal := session.spend():
                return refusal
            verdicts = await verify_candidate(code, sample, goldens)
            session.submitted_code = code
            session.submitted_summary = summary
            session.verdicts = verdicts
            session.accepted = all_passed(verdicts)
            if session.accepted:
                return (
                    "ACCEPTED — every fixture passed. The patch has been recorded as a "
                    "proposal for human review. Stop here.\n" + render_verdicts(verdicts)
                )
            return (
                "REJECTED — not every fixture passed. Fix the failures below and submit "
                "again.\n" + render_verdicts(verdicts)
            )

    return [list_columns, sample_rows, run_parser, submit_parser]


async def repair_vpsr(
    *,
    client: InstrumentedAnthropic,
    sample: DriftSample,
    goldens: list[GoldenGrid] | None = None,
) -> SchemaRepairProposal:
    """跑一次修复循环，返回一个**提案**。

    本函数不写任何文件、不改任何源码、不碰数据库。调用方（scripts/repair_vpsr.py）
    决定把提案怎么落地 —— 而设计里唯一允许的落地方式是开 PR（§3.2 护栏）。
    """
    goldens = golden_set() if goldens is None else goldens
    session = _Session()
    started = datetime.now(UTC)

    try:
        await asyncio.wait_for(
            client.run_tools(
                route=ROUTES["acquisition_repair"],
                tools=build_repair_tools(sample, goldens, session),
                system=_SYSTEM,
                messages=[{"role": "user", "content": _user_prompt(sample, goldens)}],
                span_name="llm.acquisition_repair",
            ),
            timeout=WALL_CLOCK_TIMEOUT_S,
        )
    except TimeoutError:
        log.warning("repair wall-clock timeout sample=%s", sample.name)
        return _proposal(session, failure=f"wall-clock timeout after {WALL_CLOCK_TIMEOUT_S:.0f}s")

    elapsed = (datetime.now(UTC) - started).total_seconds()
    log.info(
        "repair finished sample=%s accepted=%s tool_calls=%d in %.1fs",
        sample.name,
        session.accepted,
        session.calls,
        elapsed,
    )
    if session.accepted:
        return _proposal(session)
    if not session.submitted_code:
        return _proposal(session, failure="the model never submitted a candidate")
    return _proposal(session, failure="the submitted candidate did not pass every fixture")


def _proposal(session: _Session, *, failure: str | None = None) -> SchemaRepairProposal:
    return SchemaRepairProposal(
        source="vpsr",
        accepted=session.accepted,
        strategy_code=session.submitted_code,
        summary=session.submitted_summary,
        verification=session.verdicts,
        tool_calls=session.calls,
        failure=failure,
    )
