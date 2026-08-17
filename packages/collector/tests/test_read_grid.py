"""`read_grid` —— VPSR 链条上唯一碰真实 Excel 的一环。

其余环节（`parse_grid`、策略、合理性规则）都在网格上跑，用 JSON 快照测。这一环不行：
它要把 polars + fastexcel 读出来的东西**归一化成矩形字符串网格**，而那一步的失败方式
全是静默的 ——

  · 数值列读成 float，`1240000.0` 变成字符串 `"1240000.0"`
  · 短行不补齐，策略函数按列索引取值时 IndexError
  · 空单元格给 `None` 而不是 `""`，`.lower()` 当场炸

三种都不是「解析器认不出格式」，而是「解析器认出来了，读到的东西不对」。所以这里真的
写一个 .xlsx 出来再读回来，断言它与源网格逐格相同。

xlsxwriter 是 dev 依赖，只为这个测试而装 —— 生产代码只读不写 Excel。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from bluebower_collector import Grid, load_golden, parse_grid, read_grid
from bluebower_contracts import PropertyType

GOLDEN_ROW_RANGE = (1, 1_000)

pytest.importorskip("xlsxwriter", reason="写 .xlsx 只在开发环境需要")


def _write_xlsx(path: Path, rows: Grid) -> None:
    """把网格写成一个真实的 .xlsx。

    ⚠️ 刻意让数字列以**数值**写入（不是文本）—— 真实 VPSR 文件就是这样，而
    `_to_int` 那句「源文件的数值是字符串」只对部分列成立。数值列经 polars 读回来是
    float，`read_grid` 必须把 `1240000.0` 归一化掉，否则 `int(float(...))` 之前的
    字符串比对全部错位。
    """
    import xlsxwriter

    book = xlsxwriter.Workbook(str(path))
    sheet = book.add_worksheet("Medians")
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            if cell and cell.replace(".", "", 1).isdigit():
                sheet.write_number(r, c, float(cell))
            else:
                sheet.write_string(r, c, cell)
    book.close()


def test_numeric_cells_come_back_as_clean_integer_strings(tmp_path: Path) -> None:
    """中位价写进去是**数值**，读回来必须是 `"1240000"` 而不是 `"1240000.0"`。

    这是整条链上最实在的一个要求：`_to_int` 会先剥非数字字符再 `int(float(...))`，
    所以两种写法最终都能转成整数 —— 但 golden 的抽查、日志、以及策略函数里
    「这一格看起来像数字吗」的判断全都对着字符串做。多一个 `.0` 不会报错，
    只会让抽查失配，而失配的原因看起来像「解析读错了列」。

    顺带记下 polars/fastexcel 的实际行为：`5.9` 原样回来，但 `6.0` 变成 `"6"` ——
    只有**末尾的 .0** 会被吃掉。中位价是整数，所以这对本解析器无害；真要读一列
    「恰好是整数的百分比」时，这条测试就是那个提醒。
    """
    golden = load_golden("vpsr_2025q4_house")
    path = tmp_path / "median-house-q4-2025.xlsx"
    _write_xlsx(path, golden.rows)

    grid = read_grid(path)

    assert len(grid) == len(golden.rows)
    assert grid[3][0] == "ABBOTSFORD"
    assert grid[3][1] == "1240000", "不能是 1240000.0"
    assert grid[3][5] == "1310000"
    assert grid[6][7] == "5.9", "非整数的小数位原样保留"
    assert grid[14][7] == "6", "末尾的 .0 会被吃掉 —— 记录事实，不是要求"
    # 文本原样，空单元格是 "" 而不是 None（策略函数会对它调 .lower()）
    assert grid[0][1] == "Oct-Dec"
    assert grid[2][0] == "Locality"
    assert grid[8][3] == "", "FOOTSCRAY 的 Apr-Jun 在源里是空的"


def test_the_parsed_workbook_passes_the_golden_expectations(tmp_path: Path) -> None:
    """整条链：.xlsx → read_grid → parse_grid → 抽查具体单元格。

    分开写两条测试是刻意的：上一条挂了说明**读**错了，这一条挂了说明**解析**错了。
    合成一条时，一个数值格式问题会表现成「抽查值不对」，指向完全错误的方向。
    """
    golden = load_golden("vpsr_2025q4_house")
    path = tmp_path / "median-house-q4-2025.xlsx"
    _write_xlsx(path, golden.rows)

    result = parse_grid(
        read_grid(path), property_type=PropertyType.HOUSE, row_range=GOLDEN_ROW_RANGE
    )

    assert golden.complaints(result) == []


def test_short_rows_are_padded_to_a_rectangle(tmp_path: Path) -> None:
    """策略函数按列索引直接取值（`grid[r][c]`），所以网格必须是矩形的。

    Excel 里行尾的空单元格不占位置 —— 不补齐的话，最后一行短两格，
    而 `map_periods` 扫到那两列时是 IndexError，不是「这列没数据」。
    """
    path = tmp_path / "ragged.xlsx"
    _write_xlsx(path, [["Locality", "Oct-Dec 2025", "No. of Sales"], ["ABBOTSFORD"]])

    grid = read_grid(path)

    assert {len(row) for row in grid} == {3}
    assert grid[1] == ["Abbotsford".upper(), "", ""]
