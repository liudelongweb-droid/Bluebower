"""评估看板 —— **最关键的自建页面**。design.md §7 / §9。

轨迹树可视化交给 Langfuse（§6.4 双 sink），但评估看板必须自建：
它展示的是 SQL 聚合与指标设计能力，且是两个自动标签源的门面，
与 Langfuse 完全不重叠。

这里的每个查询都要 join 领域表 —— 这正是 §6.1 「span 主存储必须与领域表同库」
的具体理由。
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from ..deps import PoolDep

router = APIRouter(prefix="/evals", tags=["evals"])


class MetricPoint(BaseModel):
    run_id: int
    started_at: str
    rubric_version: str
    criterion_set_version: int | None
    """fit_score 由准则算出，所以 `rubric_version` 只解释得了 value_score。
    曲线上的跳变要分辨来源，这一列和上一列缺一不可。"""
    subset: str | None
    """smoke / full。**画曲线时必须分开** —— 十条与全量的 precision 分母不同、
    覆盖的房源不同，串在一起会让 PR 与 merge 的交替看起来像质量波动。"""
    variant: str | None
    name: str
    value: float


class AblationRow(BaseModel):
    """§7 消融实验 —— **简历上最有价值的数字**，也是「证明它是 agent」最强的证据。

    三组对照：
      · 有/无维州政府市场基线数据
      · 有/无检索式历史反馈上下文
      · Research Agent 固定深度 vs 冲突驱动深度  ← 最能说明 agent 属性
    """

    variant: str
    precision_at_10_fit: float | None
    precision_at_10_value: float | None
    spearman: float | None
    avg_cost_usd: float | None
    avg_research_calls: float | None


@router.get("/metrics", response_model=list[MetricPoint])
async def metric_series(pool: PoolDep, name: str | None = None) -> list[MetricPoint]:
    """precision@10 双轴时间序列。**按 rubric_version 分组**是必需的 ——
    否则曲线上的跳变分不清是模型变好了还是 rubric 换了。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT r.id AS run_id, r.started_at, r.rubric_version,
                   r.criterion_set_version, r.subset, r.variant,
                   m.name, m.value
            FROM eval_metric m
            JOIN eval_run r ON r.id = m.eval_run_id
            WHERE ($1::text IS NULL OR m.name = $1)
            ORDER BY r.started_at
            """,
            name,
        )
    return [
        MetricPoint(
            run_id=r["run_id"],
            started_at=r["started_at"].isoformat(),
            rubric_version=r["rubric_version"],
            criterion_set_version=r["criterion_set_version"],
            subset=r["subset"],
            variant=r["variant"],
            name=r["name"],
            value=r["value"],
        )
        for r in rows
    ]


@router.get("/ablations", response_model=list[AblationRow])
async def ablations(pool: PoolDep) -> list[AblationRow]:
    """把指标与**成本**并列 —— 消融实验的价值在于「质量降多少、成本降多少」。

    成本来自 trace 表（usage metering 角色），指标来自 eval 表，
    两者 join 得出 `precision@10 每一分值多少钱`。
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            WITH per_variant AS (
                SELECT r.variant,
                       max(CASE WHEN m.name = 'precision_at_10_fit'   THEN m.value END) AS p_fit,
                       max(CASE WHEN m.name = 'precision_at_10_value' THEN m.value END) AS p_val,
                       -- 写入方发的是 spearman_fit / spearman_value（两轴分开，
                       -- 与 precision 的命名对齐）。这里取 fit 轴 —— 它对应
                       -- 「多符合偏好」，是消融实验主要影响的那一轴。
                       max(CASE WHEN m.name = 'spearman_fit'          THEN m.value END) AS rho
                FROM eval_run r
                JOIN eval_metric m ON m.eval_run_id = r.id
                WHERE r.kind = 'ablation'
                GROUP BY r.variant
            ),
            cost AS (
                SELECT attributes->>'bluebower.reuse.reason' AS ignored,
                       avg((attributes->>'bluebower.cost.usd')::float8) AS avg_cost,
                       avg(CASE WHEN name = 'research' THEN 1 ELSE 0 END) AS research_rate
                FROM trace_span_cross_user
                WHERE name LIKE 'candidate(%'
                GROUP BY 1
            )
            SELECT v.variant, v.p_fit, v.p_val, v.rho,
                   (SELECT avg_cost FROM cost LIMIT 1)      AS avg_cost,
                   (SELECT research_rate FROM cost LIMIT 1) AS research_rate
            FROM per_variant v
            ORDER BY v.variant
            """
        )
    return [
        AblationRow(
            variant=r["variant"] or "baseline",
            precision_at_10_fit=r["p_fit"],
            precision_at_10_value=r["p_val"],
            spearman=r["rho"],
            avg_cost_usd=r["avg_cost"],
            avg_research_calls=r["research_rate"],
        )
        for r in rows
    ]


class CostSummary(BaseModel):
    run_id: str
    cost_usd: float
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_hit_ratio: float
    """§13 的降本杠杆监控：命中率过低说明缓存前缀被污染了。"""
    candidates: int


@router.get("/cost", response_model=list[CostSummary])
async def cost_per_run(pool: PoolDep, limit: int = 30) -> list[CostSummary]:
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT run_id,
                   sum((attributes->>'bluebower.cost.usd')::float8)              AS cost,
                   sum((attributes->>'gen_ai.usage.input_tokens')::bigint)       AS in_tok,
                   sum((attributes->>'gen_ai.usage.output_tokens')::bigint)      AS out_tok,
                   sum((attributes->>'bluebower.usage.cache_read_input_tokens')::bigint)
                                                                                AS cache_tok,
                   count(DISTINCT listing_id)                                    AS candidates
            FROM trace_span_cross_user
            WHERE run_id IS NOT NULL AND attributes ? 'bluebower.cost.usd'
            GROUP BY run_id
            ORDER BY min(started_at) DESC
            LIMIT $1
            """,
            limit,
        )
    out: list[CostSummary] = []
    for r in rows:
        in_tok = int(r["in_tok"] or 0)
        cache_tok = int(r["cache_tok"] or 0)
        total_in = in_tok + cache_tok
        out.append(
            CostSummary(
                run_id=r["run_id"],
                cost_usd=float(r["cost"] or 0),
                input_tokens=in_tok,
                output_tokens=int(r["out_tok"] or 0),
                cache_read_tokens=cache_tok,
                cache_hit_ratio=(cache_tok / total_in) if total_in else 0.0,
                candidates=int(r["candidates"] or 0),
            )
        )
    return out
