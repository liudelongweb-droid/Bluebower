"""标签的加载与校验。见 `eval.labels`。

标签是这套评估里唯一不可再生的输入，而它下游全是算术 —— 算术不会拒绝一个
7 分或一个重复条目，它只会给出一个错的、看起来正常的结果。所以校验必须在
加载期完成，而这些用例锁的就是「哪些坏数据会被挡在门外」。

⚠️ 两轴的标签**形状不同**：`fit` 是 1–10 的主观评分，`sold_price` 是一个真实
成交价。这里的大半用例是在守这个区分 —— 把 value 也做成 1–10 是最容易走回去的
那条路，而它会让指标变成「模型与自己一致」。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from bluebower_contracts import FIT_RELEVANT
from eval.labels import GoldenSetError, coverage, load_golden

pytestmark = pytest.mark.smoke

VALID = """
subsets = ["smoke", "full"]

[[listing]]
listing_id = "a"
address = "1 Test St"
subset = "smoke"
fit = 10
sold_price = 1900000

[[listing]]
listing_id = "b"
address = "2 Test St"
subset = "full"
fit = 8

[[listing]]
listing_id = "c"
address = "3 Test St"
subset = "smoke"
fit = 0
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "golden.toml"
    path.write_text(text, encoding="utf-8")
    return path


# ══════════════════════════════════════════ 该挡下的


def test_missing_file_says_how_to_make_one() -> None:
    """报错要给出下一步。「文件不存在」本身不是信息。"""
    with pytest.raises(GoldenSetError, match="export_golden_set"):
        load_golden(Path("does/not/exist.toml"))


def test_duplicate_listing_id_is_rejected(tmp_path: Path) -> None:
    """重复条目会让同一套房源在分母里被数两次，而 precision 照样算得出来。"""
    text = VALID + '\n[[listing]]\nlisting_id = "a"\nfit = 3\nsubset = "smoke"\n'
    with pytest.raises(GoldenSetError, match="duplicate"):
        load_golden(write(tmp_path, text))


@pytest.mark.parametrize("bad", [11, 12, -1, 99])
def test_out_of_range_fit_is_rejected(tmp_path: Path, bad: int) -> None:
    """越界的分会静默改变 Spearman 的秩和 precision 的分子。"""
    text = f'subsets = ["smoke"]\n[[listing]]\nlisting_id = "a"\nsubset = "smoke"\nfit = {bad}\n'
    with pytest.raises(GoldenSetError, match="expected"):
        load_golden(write(tmp_path, text))


def test_negative_sold_price_is_rejected(tmp_path: Path) -> None:
    """负成交价会让溢价率变成一个看起来正常的负数。"""
    text = (
        'subsets = ["smoke"]\n[[listing]]\nlisting_id = "a"\nsubset = "smoke"\n'
        "fit = 3\nsold_price = -5\n"
    )
    with pytest.raises(GoldenSetError, match="positive"):
        load_golden(write(tmp_path, text))


def test_unknown_subset_is_rejected(tmp_path: Path) -> None:
    """拼错 `smoke` 会让那条静默退出 smoke 子集 —— 覆盖率悄悄下降，
    而门禁比的正是同一子集的前后两次。"""
    text = 'subsets = ["smoke", "full"]\n[[listing]]\nlisting_id = "a"\nsubset = "smoek"\nfit = 3\n'
    with pytest.raises(GoldenSetError, match="expected one of"):
        load_golden(write(tmp_path, text))


def test_empty_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(GoldenSetError, match="no \\[\\[listing\\]\\]"):
        load_golden(write(tmp_path, 'subsets = ["smoke"]\n'))


# ══════════════════════════════════════════ 该放行的


def test_unlabelled_fit_is_excluded_not_treated_as_zero(tmp_path: Path) -> None:
    """`fit = 0` 是「还没标」，**不是最差**。

    当 0 处理会把未标注的房源变成 precision 的负例，指标于是随着标注进度
    而不是模型质量变化 —— 这与 `Verdict.UNKNOWN` 防的是同一件事。
    """
    golden = load_golden(write(tmp_path, VALID))
    assert len(golden.labels) == 3
    assert {label.listing_id for label in golden.with_fit()} == {"a", "b"}


def test_the_two_axes_have_independent_denominators(tmp_path: Path) -> None:
    """fit 轴的分母是「标了 fit 的」，value 轴的是「录了成交价的」。

    后者通常小得多 —— 房子得先卖掉。合成一个覆盖率会让 value 轴的样本不足
    被 fit 轴的充足掩盖过去。
    """
    golden = load_golden(write(tmp_path, VALID))
    assert len(golden.with_fit()) == 2  # a, b
    assert len(golden.with_sold_price()) == 1  # 只有 a 卖了


def test_a_sold_price_alone_does_not_count_as_a_fit_label(tmp_path: Path) -> None:
    """录了成交价但没评过 fit —— 它进 value 轴，不进 fit 轴。"""
    text = (
        'subsets = ["smoke"]\n[[listing]]\nlisting_id = "a"\nsubset = "smoke"\n'
        "fit = 0\nsold_price = 1800000\n"
    )
    golden = load_golden(write(tmp_path, text))
    assert golden.with_fit() == []
    assert len(golden.with_sold_price()) == 1


def test_subset_filter_selects_the_ci_slice(tmp_path: Path) -> None:
    golden = load_golden(write(tmp_path, VALID))
    assert {label.listing_id for label in golden.subset("smoke").labels} == {"a", "c"}
    assert {label.listing_id for label in golden.subset("full").labels} == {"b"}
    assert len(golden.subset(None).labels) == 3


def test_relevance_threshold_applies_to_fit_only(tmp_path: Path) -> None:
    """value 轴**没有**相关性阈值可言 —— 它的「相关」由成交价与挂牌价的关系
    决定（见 `harness`），不是由一条主观分数线。"""
    assert FIT_RELEVANT == 8
    golden = load_golden(write(tmp_path, VALID))
    assert golden.fit_relevant_ids() == {"a", "b"}  # a=10, b=8


def test_coverage_reports_the_denominator_that_moved(tmp_path: Path) -> None:
    """房源下架后不再被评分，于是悄悄退出分母 —— 指标「变好了」最常见的假象。"""
    golden = load_golden(write(tmp_path, VALID))
    labelled = golden.with_fit()
    assert coverage(labelled, ["a", "b"]) == (2, 2)
    assert coverage(labelled, ["a"]) == (1, 2)
    assert coverage(labelled, []) == (0, 2)
    # 有分数但没标注的不算进来 —— 分母是「已标注」，不是「已评分」
    assert coverage(labelled, ["a", "b", "c", "zzz"]) == (2, 2)
