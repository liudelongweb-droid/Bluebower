"""模型路由表与成本核算。design.md §13。

价格是**每百万 token**。`unit_price_snapshot` 必须随 span 存 —— 见 attributes.py 的说明。
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Final

# ---------------------------------------------------------------- 模型 ID
# 只用精确的 ID 字符串，不追加日期后缀。
MODEL_OPUS: Final = "claude-opus-5"
MODEL_SONNET: Final = "claude-sonnet-5"
MODEL_HAIKU: Final = "claude-haiku-4-5"


@dataclass(frozen=True, slots=True)
class UnitPrice:
    input_per_mtok: float
    output_per_mtok: float


# Sonnet 5 促销价截止日。之后回到 $3/$15。
_SONNET_PROMO_END: Final = date(2026, 8, 31)

_BASE: Final[dict[str, UnitPrice]] = {
    MODEL_OPUS: UnitPrice(5.00, 25.00),
    MODEL_SONNET: UnitPrice(3.00, 15.00),
    MODEL_HAIKU: UnitPrice(1.00, 5.00),
}
_SONNET_PROMO: Final = UnitPrice(2.00, 10.00)

# 缓存倍率。cache_control ttl="1h" 的写入是 2x（5m 是 1.25x）。
# §13 选 1h：单候选若触发 Research 可能耗时数分钟，20 个候选跑下来 5m TTL 会过期。
CACHE_READ_MULTIPLIER: Final = 0.10
CACHE_WRITE_MULTIPLIER_1H: Final = 2.00
CACHE_WRITE_MULTIPLIER_5M: Final = 1.25


def unit_price(model: str, *, at: datetime | None = None) -> UnitPrice:
    """按时点解析单价。写 span 时调用一次，把结果作为快照存下来。"""
    when = (at or datetime.now(UTC)).date()
    if model == MODEL_SONNET and when <= _SONNET_PROMO_END:
        return _SONNET_PROMO
    try:
        return _BASE[model]
    except KeyError:
        # 未知模型不猜价：返回 0 并让 span 里的 cost 为 0，
        # 而不是用错的单价污染 Cost Agent 的输入。
        return UnitPrice(0.0, 0.0)


def compute_cost_usd(
    *,
    price: UnitPrice,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    cache_ttl_1h: bool = True,
) -> float:
    """`input_tokens` 是**未缓存的余量**，不含 cache_read / cache_write。

    总提示词大小 = input_tokens + cache_read + cache_write（§13 的核对方式）。
    """
    write_mult = CACHE_WRITE_MULTIPLIER_1H if cache_ttl_1h else CACHE_WRITE_MULTIPLIER_5M
    per_mtok = 1_000_000
    return (
        input_tokens * price.input_per_mtok
        + cache_read_tokens * price.input_per_mtok * CACHE_READ_MULTIPLIER
        + cache_write_tokens * price.input_per_mtok * write_mult
        + output_tokens * price.output_per_mtok
    ) / per_mtok


# ---------------------------------------------------------------- 路由表
@dataclass(frozen=True, slots=True)
class ModelRoute:
    model: str
    effort: str | None
    """`output_config.effort`。⚠️ Haiku 4.5 **不支持** effort，传了会报错 → None。"""
    max_tokens: int
    """⚠️ Opus 5 的 thinking 默认开启，且 max_tokens 是 thinking + 正文的**共同**上限。
    按「输出一个 JSON 评分」来估会在思考中途被截断。"""


ROUTES: Final[dict[str, ModelRoute]] = {
    # design.md §13。Orchestrator 不在此表 —— 它是确定性代码，不调模型。
    "acquisition_normalize": ModelRoute(MODEL_HAIKU, None, 8_000),
    "acquisition_repair": ModelRoute(MODEL_SONNET, "medium", 32_000),
    "triage": ModelRoute(MODEL_HAIKU, None, 2_000),
    # 调研之后的硬约束复核。Haiku + 极小 max_tokens：它只回答「这段调研里有没有
    # 踩到这几条红线」，而它挡在 Valuation（Opus，$0.078/次）前面 —— 一次拦截
    # 省下的钱是这次调用的一百倍以上。
    "constraint_check": ModelRoute(MODEL_HAIKU, None, 1_500),
    # 自由输入 → 结构化准则（§5.1.1 的 CriterionProposal）。**唯一一条由用户
    # 直接触发的模型调用**，不属于任何一次 run —— 用户在输入框前等着，所以
    # max_tokens 压到 8k：一个 proposal 而已，给多了只会让思考更久。
    #
    # 不用 Haiku：这条路真正的价值在于模型敢说「这条准则做不出来」，而那是个
    # 需要世界知识的判断（有没有公开数据能对齐、中介会不会写进描述）。
    # 判断力不够的模型会一律给出看起来合理的准则，那正是 rejection 路径要防的事。
    "criterion_proposal": ModelRoute(MODEL_SONNET, "medium", 8_000),
    # 反馈理由 -> 主题（§5.5）。与解构同属「用户在等」的那一类，也同样不属于任何
    # 一次 run。max_tokens 给到 16k 是因为它的输出按主题条数增长，而每条都要带上
    # 逐字的原话 —— 那些引文是卡片全部说服力的来源，被截断就等于把它变成一句
    # 「你似乎在意土地面积」。
    #
    # 不用 Haiku 的理由与解构那条不同：这里要的是**克制**。样本稀薄时正确答案是
    # 空列表，而判断力不够的模型总能从十句话里凑出三条主题 —— 凑出来的那几条
    # 在卡片上与真的完全一样，然后被接受成一条参与全部打分的准则。
    "theme_induction": ModelRoute(MODEL_SONNET, "medium", 16_000),
    "research": ModelRoute(MODEL_SONNET, "medium", 32_000),
    "valuation": ModelRoute(MODEL_OPUS, "high", 32_000),
    "quality_agent": ModelRoute(MODEL_SONNET, "medium", 32_000),
    "cost_agent": ModelRoute(MODEL_SONNET, "medium", 32_000),
}
