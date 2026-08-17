"""VPSR 解析器。design.md §3.2。

**为什么这一处值得先写测试**：它错的方式是静默的。解析器读错一列不会抛异常 ——
它会返回一批形状完全正常的 `MarketBaseline`，只是每个季度的中位价都来自隔壁那
一列。那批数字会进 `market_context()`，变成 divergence 的分母，最后变成一句
「要价比同区中位价高 18%」的理由。整条链上没有任何一层会再看它一眼。

所以这里断言的不是「能解析」，而是**具体单元格的具体数值**（golden 的
`spot_checks`）—— 那是唯一能把「读错列」和「读对了」分开的判据。
"""

from __future__ import annotations

from bluebower_collector import (
    DRIFT_SAMPLE_NAME,
    GOLDEN_NAMES,
    Grid,
    ParseStrategy,
    golden_set,
    load_golden,
    parse_grid,
)
from bluebower_contracts import PropertyType

GOLDEN_ROW_RANGE = (1, 1_000)
"""快照只有十几行；生产的 200..1200 是关于真实文件的规则。见 repair.py 同名常量。"""


# ══════════════════════════════════════════ 当前策略认得的格式


def test_golden_set_parses_exactly() -> None:
    """两份历史格式都要**精确**解析对：季度、suburb 数、抽查单元格。"""
    for golden in golden_set():
        result = parse_grid(
            golden.rows, property_type=golden.property_type, row_range=GOLDEN_ROW_RANGE
        )
        assert golden.complaints(result) == [], golden.name


def test_multi_row_header_finds_unnamed_median_columns() -> None:
    """中位价列**没有列名** —— 期间标签分散在两行表头里，必须纵向拼接才认得出。

    这正是「按列名别名匹配」的策略对真实文件永远失败的原因（模块 docstring）。
    """
    golden = load_golden("vpsr_2025q4_house")
    result = parse_grid(golden.rows, property_type=PropertyType.HOUSE, row_range=GOLDEN_ROW_RANGE)
    assert result.quarters == ["2024Q4", "2025Q1", "2025Q2", "2025Q3", "2025Q4"]


def test_quarter_filter_selects_one_period() -> None:
    golden = load_golden("vpsr_2025q4_house")
    result = parse_grid(
        golden.rows,
        property_type=PropertyType.HOUSE,
        quarter="2025Q4",
        row_range=GOLDEN_ROW_RANGE,
    )
    assert result.quarters == ["2025Q4"]
    assert {b.quarter for b in result.baselines} == {"2025Q4"}


def test_unknown_quarter_is_a_violation_not_an_empty_result() -> None:
    """要的季度不在文件里，得说出文件里**有**哪些 —— 空结果说明不了是哪种失败。"""
    golden = load_golden("vpsr_2025q4_house")
    result = parse_grid(
        golden.rows,
        property_type=PropertyType.HOUSE,
        quarter="2030Q1",
        row_range=GOLDEN_ROW_RANGE,
    )
    assert not result.ok
    assert "2025Q4" in result.violations[0]


# ══════════════════════════════════════════ 漂移样本（修复循环的输入）


def test_drift_sample_fails_with_the_current_strategy() -> None:
    """修复循环的前提。这一条挂了说明漂移样本已经不漂了，golden 集该更新。"""
    golden = load_golden(DRIFT_SAMPLE_NAME)
    result = parse_grid(golden.rows, property_type=golden.property_type, row_range=GOLDEN_ROW_RANGE)
    assert not result.ok
    assert "no suburb column" in result.violations[0]


def test_drift_sample_is_not_in_the_golden_set() -> None:
    """它是输入，不是判据 —— 放进 golden 集等于在修好之前就宣布支持这个格式。"""
    assert DRIFT_SAMPLE_NAME not in GOLDEN_NAMES


# ══════════════════════════════════════════ 对外来策略的不信任
#
# 下面这些策略是自愈循环里由模型写出来的。`parse_grid` 对它们的返回值一律不信：
# 每一条都必须变成 violation，而不是异常 —— 修复循环拿到「解析器给错了列」能改，
# 拿到一个 IndexError 只知道「崩了」。


def _grid() -> Grid:
    return load_golden("vpsr_2025q4_house").rows


def _fixed(header: tuple[int, int] | None, periods: dict[int, str]) -> ParseStrategy:
    return ParseStrategy(lambda _g: header, lambda _g, _r: dict(periods), name="test")


def test_header_outside_the_grid_is_a_violation() -> None:
    result = parse_grid(
        _grid(),
        property_type=PropertyType.HOUSE,
        strategy=_fixed((99, 3), {1: "2025Q4"}),
        row_range=GOLDEN_ROW_RANGE,
    )
    assert not result.ok
    assert "outside grid shape" in result.violations[0]


def test_period_column_outside_the_grid_is_dropped() -> None:
    """越界的列**丢掉**而不是崩 —— 剩下的列还对的话，那次尝试仍有参考价值。"""
    result = parse_grid(
        _grid(),
        property_type=PropertyType.HOUSE,
        strategy=_fixed((0, 3), {1: "2024Q4", 99: "2025Q4"}),
        row_range=GOLDEN_ROW_RANGE,
    )
    assert result.ok
    assert result.quarters == ["2024Q4"]


def test_mapping_the_suburb_column_as_a_period_is_a_violation() -> None:
    """把 suburb 列也当中位价列时，覆盖率校验**反而会通过** —— 那一列全是文本，
    解析出 0 个数字，分母却算它一份。所以必须单独拦一次。"""
    result = parse_grid(
        _grid(),
        property_type=PropertyType.HOUSE,
        strategy=_fixed((0, 3), {0: "2025Q4", 1: "2024Q4"}),
        row_range=GOLDEN_ROW_RANGE,
    )
    assert not result.ok
    assert "suburb column" in result.violations[0]


def test_percentage_column_read_as_medians_is_a_violation() -> None:
    """列映射整体错位到「Change (%)」那一列 —— 本仓库里最阴的一种错法。

    `5.6` 变成 `5`，于是**所有**既有校验都通过：行数对、季度对、覆盖率 1.00。
    §3.2 写的「中位价 > 0」拦不住它（5 确实大于 0），只有量级规则能。
    """
    result = parse_grid(
        _grid(),
        property_type=PropertyType.HOUSE,
        strategy=_fixed((0, 3), {7: "2025Q4"}),
        row_range=GOLDEN_ROW_RANGE,
    )
    assert not result.ok
    assert "outside 50,000..20,000,000" in result.violations[0]


def test_row_count_outside_the_expected_range_is_a_violation() -> None:
    """真实 VPSR 有数百行 suburb。行数掉到十几，说明表头定位错了或读错了工作表。"""
    result = parse_grid(
        _grid(),
        property_type=PropertyType.HOUSE,
        strategy=_fixed((0, 3), {1: "2025Q4"}),
        row_range=(100, 200),
    )
    assert not result.ok
    assert "suburb rows outside expected" in result.violations[0]


def test_no_period_columns_is_a_violation() -> None:
    result = parse_grid(
        _grid(),
        property_type=PropertyType.HOUSE,
        strategy=_fixed((0, 3), {}),
        row_range=GOLDEN_ROW_RANGE,
    )
    assert not result.ok
    assert "no period columns" in result.violations[0]
