"""写入一套准则集。

    uv run python scripts/seed_criteria.py

**权重目前是手填的占位值，不是解出来的。** 正式流程是「市场先验 × 候选集内方差
→ 用户排序（ROC）→ 成对比较精修」，那一步还没实现；在它到位之前，这些数字只是
让判定链路能跑起来的脚手架，`weight_source` 如实标成 MARKET_PRIOR 而不是假装
它们有更强的依据。

⚠️ `label` / `destination_label` / `description` 全部是英文 —— 它们会进 prompt
与 `fit_rationale`（CLAUDE.md 语言规则）。
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime

from bluebower_contracts import (
    CriterionSet,
    ProximityCriterion,
    SemanticCriterion,
    ThresholdCriterion,
    TravelMode,
    WeightSource,
    ZoneQualityCriterion,
)
from bluebower_memory import create_pool

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("seed")

CRITERIA = CriterionSet(
    version=1,
    changed_at=datetime.now(UTC),
    criteria=[
        ThresholdCriterion(
            key="land",
            label="Land size",
            field="land_size_sqm",
            floor=380,
            ideal=700,
            weight=0.30,
            weight_source=WeightSource.MARKET_PRIOR,
            weight_rationale="placeholder pending the ranking and pairwise steps",
        ),
        ProximityCriterion(
            key="commute",
            label="Drive home from work",
            destination_label="Olympic Blvd, Melbourne",
            destination_lat=-37.8216,
            destination_lon=144.9781,
            mode=TravelMode.DRIVING,
            weekday=True,
            depart_at="20:00",
            from_destination=True,
            max_minutes=30,
            ideal_minutes=20,
            weight=0.25,
            weight_source=WeightSource.MARKET_PRIOR,
            weight_rationale="placeholder pending the ranking and pairwise steps",
        ),
        ThresholdCriterion(
            key="price",
            label="Asking price",
            field="asking_price",
            ceiling=2_250_000,
            ideal=1_600_000,
            weight=0.20,
            weight_source=WeightSource.MARKET_PRIOR,
            weight_rationale="placeholder pending the ranking and pairwise steps",
        ),
        # 曾经是 `WithinZoneCriterion(zone_names=["Balwyn High School"])`，二值。
        # 那个形状要求买家**事先就知道哪些学校好** —— 而那正是他想让系统回答的事。
        # 后果是这批候选里 3 套（Ashwood / Koonung 学区）直接 0 分，
        # 而它们与 Balwyn 的真实差距根本不是 1 和 0。
        #
        # 数字来自 Better Education 的 2025 VCE **公立**学校榜（这三所都是公立；
        # 同一站的全校榜上 Balwyn 是第 43，公立榜上是第 6 —— 用错榜单会得到完全
        # 不同的结论）：
        #
        #     学校                        公立排名   40+ 占比   中位分   3-4 单元人数
        #     Balwyn High School             6       19.2%      33        622
        #     Ashwood High School           18       10.1%      32        173
        #     Koonung Secondary College     28        8.8%      32        280
        #
        # ⚠️ **选哪个指标，比学校本身更能决定排序。** 中位分是 33/32/32 —— 三所
        # 几乎分不开，用它等于让这条准则失去区分度；40+ 占比却差了近一倍。
        # 下面用的是 40+ 占比，以 20% 为满分基准（Balwyn 19.2% → 0.96）。
        #
        # 这个选择是价值判断，不是事实：你若认为「都是公立前 30，差距没那么大」，
        # 就该换成按排名百分位打分，三个数会挤到 0.9 上下。**在 Preferences 里改** ——
        # 这张表是准则自带的数据，改它就是新版本，与改权重同一套语义。
        ZoneQualityCriterion(
            key="school",
            label="Secondary school zone quality",
            dataset="vic_school_zone_2026_secondary",
            zone_scores={
                "Balwyn High School": 0.96,
                "Ashwood High School": 0.51,
                "Koonung Secondary College": 0.44,
            },
            source_note="Better Education 2025 VCE public-school table, share of study scores 40+",
            # None = 表外学区判 UNKNOWN 而不是 0 分。评分表的覆盖范围只反映编表人的
            # 精力，不该拿它去淘汰房源。
            unlisted_score=None,
            weight=0.15,
            weight_source=WeightSource.MARKET_PRIOR,
            weight_rationale="placeholder pending the ranking and pairwise steps",
        ),
        ThresholdCriterion(
            key="beds",
            label="Bedrooms",
            field="beds",
            floor=3,
            ideal=5,
            weight=0.10,
            weight_source=WeightSource.MARKET_PRIOR,
            weight_rationale="placeholder pending the ranking and pairwise steps",
        ),
        SemanticCriterion(
            key="condition",
            label="Move-in ready",
            description="renovated or well maintained, no major work needed",
            weight=0.0,
            weight_rationale="model judgement not wired up yet; carries no weight",
        ),
    ],
)


async def main() -> None:
    total = sum(c.weight for c in CRITERIA.criteria)
    if abs(total - 1.0) > 1e-6:
        log.warning("权重合计 %.4f ≠ 1 —— 归一化会照常工作，但先验的意图可能没表达对", total)

    payload = [c.model_dump(mode="json") for c in CRITERIA.criteria]
    pool = await create_pool(os.environ["DATABASE_URL"])
    async with pool.acquire() as conn:
        version = await conn.fetchval(
            "INSERT INTO criterion_set (changed_at, payload) VALUES ($1, $2) RETURNING version",
            datetime.now(UTC),
            payload,
        )
    await pool.close()

    log.info("写入准则集 version=%s，%d 条准则：", version, len(CRITERIA.criteria))
    for c in CRITERIA.criteria:
        veto = " [veto]" if c.veto else ""
        log.info("  %-10s %-28s weight=%.2f  %s%s", c.key, c.label, c.weight, c.kind.value, veto)


if __name__ == "__main__":
    asyncio.run(main())
