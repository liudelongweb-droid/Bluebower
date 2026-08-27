"""缓存前缀的断点位置。design.md §13。

## 这条测试挡的是一次静默的浪费

前缀缓存按「最长匹配的前缀」查找，而断点决定了可以匹配到哪里。原先只有一个断点、
打在 suburb 基线那一块上，于是缓存条目覆盖「tools + 全部 system 块」这一整段 ——
**suburb 一换，前面三块（画像 / rubric / 准则集）明明一个字没动，也跟着 miss**。

而 `sort_for_dispatch` 按 lane → 陈旧时长排序，不按 suburb 分组（那是对的，调度
优先级不该为缓存让路）。实测评过分的十套横跨六个 suburb。

失败方式是完全静默的：不报错、分数照样出、只是 `cache_read_input_tokens` 变小。
所以断点的**位置**值得钉住，而不是只钉「有没有缓存」。
"""

from __future__ import annotations

from datetime import UTC, datetime

from bluebower_contracts import (
    CriterionSet,
    MarketContext,
    PropertyType,
    SemanticCriterion,
    UserPreference,
    ValuationRubric,
)
from bluebower_telemetry import build_valuation_system


def _preference() -> UserPreference:
    return UserPreference.model_construct(
        version=2,
        changed_at=datetime.now(UTC),
        budget_min=800_000,
        budget_max=2_250_000,
        min_beds=3,
        min_baths=2,
        property_types=["house"],
        target_suburbs=["Ashwood", "Glen Iris"],
        weights={"land": 0.4},
        negative_constraints=[],
    )


def _rubric() -> ValuationRubric:
    return ValuationRubric.model_construct(
        version_hash="rub-1", changed_at=datetime.now(UTC), prompt="score it", anchors={90: "great"}
    )


def _criteria() -> CriterionSet:
    return CriterionSet(
        version=2,
        changed_at=datetime.now(UTC),
        criteria=[
            SemanticCriterion(key="condition", label="Move-in ready", description="renovated")
        ],
    )


def _market(suburb: str) -> MarketContext:
    return MarketContext.model_construct(
        suburb=suburb,
        property_type=PropertyType.HOUSE,
        vic_median_price=1_500_000,
        vic_median_trend_4q=0.02,
        baseline_published_at=datetime.now(UTC),
        domain_avm_estimate=None,
        comparable_listings=[],
    )


def _blocks(suburb: str) -> list[dict[str, object]]:
    return build_valuation_system(_preference(), _rubric(), _market(suburb), _criteria())


def test_there_are_exactly_two_breakpoints() -> None:
    """一个跟着人走，一个跟着 suburb 走 —— 因为这两段的变化频率不同。"""
    marked = [i for i, b in enumerate(_blocks("Ashwood")) if "cache_control" in b]
    assert len(marked) == 2, "断点数量变了就意味着缓存边界变了，这需要是一个显式决定"


def test_the_user_scoped_prefix_survives_a_suburb_change() -> None:
    """**本文件最重要的一条。** 换个 suburb，前面那一段必须逐字不变。"""
    a, b = _blocks("Ashwood"), _blocks("Camberwell")
    cut = next(i for i, x in enumerate(a) if "cache_control" in x)

    assert [x["text"] for x in a[: cut + 1]] == [x["text"] for x in b[: cut + 1]]
    assert a[cut + 1]["text"] != b[cut + 1]["text"], "suburb 那一块本来就该变"


def test_the_first_breakpoint_sits_on_the_last_user_scoped_block() -> None:
    """断点要打在**跟着人走的最后一块**上，而不是随便某一块。

    准则集缺席时（既有部署可能没配准则），它应当落到 rubric 上，
    而不是留在画像上白白丢掉一块可缓存的内容。
    """
    with_criteria = _blocks("Ashwood")
    cut = next(i for i, x in enumerate(with_criteria) if "cache_control" in x)
    assert "Scoring criteria" in str(with_criteria[cut]["text"])

    without = build_valuation_system(_preference(), _rubric(), _market("Ashwood"), None)
    cut2 = next(i for i, x in enumerate(without) if "cache_control" in x)
    assert "Scoring rubric" in str(without[cut2]["text"])


def test_the_suburb_block_is_last_so_the_breakpoint_covers_the_tools() -> None:
    """渲染顺序是 tools → system → messages，所以最后一个断点把工具定义
    也一起缓存了。suburb 块不在最后就丢掉这份收益。"""
    blocks = _blocks("Ashwood")
    assert "cache_control" in blocks[-1]
    assert "market baseline" in str(blocks[-1]["text"]).lower()


def test_nothing_in_the_prefix_varies_per_request() -> None:
    """⚠️ 同样的输入必须装出逐字相同的前缀。

    一个时间戳、一个 UUID、一次字典无序遍历都会让整段缓存静默失效 ——
    而症状只是 `cache_read_input_tokens` 变成 0，没有任何报错。
    """
    assert [b["text"] for b in _blocks("Ashwood")] == [b["text"] for b in _blocks("Ashwood")]
