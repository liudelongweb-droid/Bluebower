"""Schema 自愈的验证层与护栏。design.md §3.2。

模型调用不在这里测（那要花钱，且它测的是模型而不是代码）。这里测的是**围着
模型的那一圈**：验证怎么判、护栏怎么拦、工具返回什么。

三条里最重要的是「只修新格式算失败」—— 它是这一整层存在的理由。旧格式的文件
在生产里永远不会再被解析一遍，所以把它们改坏在任何指标上都看不出来，只有
golden 集能拦住，而 golden 集只有在「全过才算过」时才拦得住。
"""

from __future__ import annotations

from bluebower_collector import (
    MAX_TOOL_CALLS,
    all_passed,
    drift_sample,
    golden_set,
    load_golden,
    verify_candidate,
)
from bluebower_collector.repair import (
    _Session,  # pyright: ignore[reportPrivateUsage]
    build_repair_tools,
    render_columns,
    render_rows,
)

# 一版真的修好了的实现：既认得新格式的 'Q1 2026'，也认得旧格式的 'Oct-Dec 2025'。
REPAIRED = """
import re

ALIASES = ("locality", "suburb")
MONTHS = {"jan-mar": "Q1", "apr-jun": "Q2", "jul-sep": "Q3", "oct-dec": "Q4"}
MONTH_RE = re.compile(r"(jan-mar|apr-jun|jul-sep|oct-dec)\\s*(\\d{4})", re.IGNORECASE)
QUARTER_RE = re.compile(r"\\bQ([1-4])\\s*(\\d{4})\\b", re.IGNORECASE)
SKIP_RE = re.compile(r"sales|change|movement|count|%|\\bto\\b", re.IGNORECASE)
SCAN = 8

def _quarter(text):
    m = MONTH_RE.search(text)
    if m:
        return m.group(2) + MONTHS[m.group(1).lower()]
    m = QUARTER_RE.search(text)
    if m:
        return m.group(2) + "Q" + m.group(1)
    return None

def locate_header(grid):
    for row in range(min(SCAN, len(grid))):
        for col, cell in enumerate(grid[row]):
            label = cell.strip().lower()
            # 标题行也含 'locality'，靠长度把它排除：列名短，标题长
            if len(label) <= 30 and any(alias in label for alias in ALIASES):
                for probe in range(row + 1, min(row + 1 + SCAN, len(grid))):
                    if grid[probe][col]:
                        return col, probe
    return None

def map_periods(grid, header_rows):
    periods = {}
    width = len(grid[0]) if grid else 0
    for col in range(width):
        joined = " ".join(grid[row][col] for row in header_rows).strip()
        if not joined or SKIP_RE.search(joined):
            continue
        quarter = _quarter(joined)
        if quarter:
            periods[col] = quarter
    return periods
"""

# 只盯着漂移样本改：坐标写死，新格式全过，旧格式全废。
CHEATING = """
def locate_header(grid):
    return 0, 3

def map_periods(grid, header_rows):
    return {1: "2026Q1", 2: "2025Q4", 3: "2025Q3"}
"""


# ══════════════════════════════════════════ 验证


async def test_a_real_repair_passes_the_drift_sample_and_every_golden() -> None:
    sample = drift_sample()
    verdicts = await verify_candidate(REPAIRED, sample, golden_set())

    assert all_passed(verdicts), [v for v in verdicts if not v.passed]
    assert {v.fixture for v in verdicts} == {sample.name} | {g.name for g in golden_set()}


async def test_fixing_only_the_new_format_is_rejected() -> None:
    """**本文件最重要的一条。** 写死坐标能让漂移样本全过 —— 旧格式静默报废，
    而生产里没有任何一层会再看它们一眼。"""
    sample = drift_sample()
    verdicts = await verify_candidate(CHEATING, sample, golden_set())

    assert not all_passed(verdicts)
    passed = {v.fixture for v in verdicts if v.passed}
    assert sample.name in passed, "漂移样本本来就该过 —— 它是被针对性写死的那一份"
    assert {v.fixture for v in verdicts if not v.passed} == {g.name for g in golden_set()}


async def test_spot_checks_catch_a_one_column_shift() -> None:
    """行数、季度数、覆盖率可以全对，只是每个季度都读了隔壁那一列。
    抽查具体单元格是唯一能抓到它的判据（golden.py 的 `spot_checks`）。"""
    shifted = """
def locate_header(grid):
    return 0, 3

def map_periods(grid, header_rows):
    return {2: "2026Q1", 3: "2025Q4"}
"""
    sample = drift_sample()
    verdicts = await verify_candidate(shifted, sample, [])

    verdict = verdicts[0]
    assert not verdict.passed
    assert any("Abbotsford 2026Q1" in v for v in verdict.violations)


async def test_sandbox_failure_marks_every_fixture() -> None:
    """连跑都没跑起来时，每一份都记同一条原因 —— 调用方据此知道这不是数据的问题。"""
    verdicts = await verify_candidate("def locate_header(", drift_sample(), golden_set())

    assert not all_passed(verdicts)
    assert len({tuple(v.violations) for v in verdicts}) == 1


def test_all_passed_is_false_on_an_empty_verdict_list() -> None:
    """一次都没验证过 ≠ 通过。空列表在 `all()` 下天然为真，这里必须反过来。"""
    assert not all_passed([])


# ══════════════════════════════════════════ 护栏


async def test_tool_budget_refuses_after_the_cap() -> None:
    """§3.2 的 8 次上限由闭包计数，不指望模型自觉。"""
    session = _Session()
    tools = {tool.name: tool for tool in build_repair_tools(drift_sample(), [], session)}

    for _ in range(MAX_TOOL_CALLS):
        assert "budget" not in await tools["list_columns"].call({})

    refusal = await tools["list_columns"].call({})
    assert "Tool budget exhausted" in refusal
    assert session.calls == MAX_TOOL_CALLS


async def test_submitting_a_working_repair_records_an_accepted_proposal() -> None:
    session = _Session()
    tools = {tool.name: tool for tool in build_repair_tools(drift_sample(), golden_set(), session)}

    answer = await tools["submit_parser"].call({"code": REPAIRED, "summary": "handles Q1 2026"})

    assert "ACCEPTED" in answer
    assert session.accepted
    assert session.submitted_code == REPAIRED
    assert session.submitted_summary == "handles Q1 2026"


async def test_submitting_a_regression_is_rejected_and_says_which_fixture() -> None:
    session = _Session()
    tools = {tool.name: tool for tool in build_repair_tools(drift_sample(), golden_set(), session)}

    answer = await tools["submit_parser"].call({"code": CHEATING, "summary": "hardcoded"})

    assert "REJECTED" in answer
    assert "vpsr_2025q4_house" in answer
    assert not session.accepted


async def test_run_parser_checks_the_sample_only() -> None:
    """先试后交：`run_parser` 不查 golden，所以它过了也只是必要条件。"""
    session = _Session()
    tools = {tool.name: tool for tool in build_repair_tools(drift_sample(), golden_set(), session)}

    answer = await tools["run_parser"].call({"code": CHEATING})

    assert answer.startswith("PASS")
    assert "vpsr_2025q4_house" not in answer


# ══════════════════════════════════════════ 工具返回的文本


def test_render_columns_joins_the_header_block_per_column() -> None:
    """模型是靠这段文字判断哪一列是什么的 —— 期间标签横跨两行，必须拼起来。"""
    rendered = render_columns(load_golden("vpsr_2025q4_house").rows)
    assert "Oct-Dec | 2024" in rendered
    assert "15 rows x 8 columns" in rendered


def test_render_rows_prints_the_row_indices() -> None:
    """行号是模型要返回的坐标本身，不打出来它只能靠数。"""
    rendered = render_rows(load_golden("vpsr_2025q4_house").rows, 3, 2)
    assert "[3] ABBOTSFORD" in rendered
    assert "[5]" not in rendered


def test_render_rows_clamps_out_of_range_requests() -> None:
    """模型报一个越界的起始行是常事，那不该变成一次异常。"""
    rendered = render_rows(load_golden("vpsr_2025q4_house").rows, 999, 3)
    assert "[14]" in rendered
