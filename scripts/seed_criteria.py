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
    WithinZoneCriterion,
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
        WithinZoneCriterion(
            key="school",
            label="Balwyn High School zone",
            dataset="vic_school_zone_2026_secondary",
            zone_names=["Balwyn High School"],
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
