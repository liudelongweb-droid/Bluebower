"""候选代码的沙箱。design.md §3.2 的护栏一侧。

这些用例断言的都是同一件事的不同侧面：**没有任何一种失败会变成异常**。
修复循环里，「语法错」「缺函数」「越界」「死循环」对模型而言都是一句可以据此
改代码的话；变成异常的话，循环会在第一次不完美的尝试上整个塌掉 —— 而不完美的
第一次尝试正是这个循环存在的理由。

每条用例都真的起一个子进程（约 0.2s）。不 mock：这一层的价值全在进程边界上，
mock 掉边界等于只测了自己写的 JSON 拼装。
"""

from __future__ import annotations

from bluebower_collector import run_candidate

GRID = [
    ["Suburb", "Jan-Mar 2024"],
    ["ABBOTSFORD", "1188000"],
]

WORKING = """
def locate_header(grid):
    return 0, 1

def map_periods(grid, header_rows):
    return {1: "2024Q1"}
"""


async def test_working_candidate_returns_its_answers() -> None:
    run = await run_candidate(WORKING, {"g": GRID})
    assert run.ok, run.error
    outcome = run.outcomes["g"]
    assert outcome.header == (0, 1)
    assert outcome.periods == {1: "2024Q1"}


async def test_replayed_strategy_ignores_the_grid_it_is_given() -> None:
    """父进程**从不 exec 模型的代码** —— 它重放子进程记下的答案。

    这条用例把重放策略喂一个完全不同的网格，答案照旧：那正是「重放」的含义，
    也是模型改不到 `parse_grid` 那半边逻辑的原因。
    """
    run = await run_candidate(WORKING, {"g": GRID})
    strategy = run.outcomes["g"].as_strategy()
    assert strategy.locate_header([["something", "else"]]) == (0, 1)


async def test_syntax_error_is_a_sentence_not_an_exception() -> None:
    run = await run_candidate("def locate_header(grid)\n    return 0, 1\n", {"g": GRID})
    assert not run.ok
    assert "SyntaxError" in run.error


async def test_missing_function_is_reported_by_name() -> None:
    run = await run_candidate("def locate_header(grid):\n    return 0, 1\n", {"g": GRID})
    assert not run.ok
    assert "map_periods" in run.error


async def test_exception_inside_the_candidate_names_the_grid() -> None:
    """一份网格上崩了要说是哪一份 —— 修复循环据此知道是新格式还是旧格式的问题。"""
    code = """
def locate_header(grid):
    return grid[999][0]

def map_periods(grid, header_rows):
    return {}
"""
    run = await run_candidate(code, {"the_new_file": GRID})
    assert not run.ok
    assert "IndexError" in run.error
    assert "the_new_file" in run.error


async def test_filesystem_import_is_refused() -> None:
    """重写的是「怎么读表头」—— 那件事不需要碰文件系统、网络或子进程。"""
    code = """
import os

def locate_header(grid):
    return 0, 1

def map_periods(grid, header_rows):
    return {}
"""
    run = await run_candidate(code, {"g": GRID})
    assert not run.ok
    assert "not allowed" in run.error


async def test_open_is_not_in_the_sandbox_builtins() -> None:
    code = """
def locate_header(grid):
    open("/etc/passwd")
    return 0, 1

def map_periods(grid, header_rows):
    return {}
"""
    run = await run_candidate(code, {"g": GRID})
    assert not run.ok
    assert "NameError" in run.error


async def test_infinite_loop_is_killed() -> None:
    """死循环是模型写解析器时最现实的一种事故（`while grid[r][c] == ""` 忘了 r += 1）。"""
    code = """
def locate_header(grid):
    while True:
        pass

def map_periods(grid, header_rows):
    return {}
"""
    run = await run_candidate(code, {"g": GRID}, timeout_s=3.0)
    assert not run.ok
    assert "did not finish" in run.error
