"""把 golden set 与库里的分数对上，算指标，落 `eval_run` / `eval_metric`。§7。

## 这一层不跑流水线

评测**读的是已经存在的分数**，不负责产生它们。产生分数是 orchestrator 的事：

    uv run bluebower-worker --once   # 评分（`--once` 是「跑完就退出」，默认那个是常驻的）
    uv run python -m eval.run        # 度量

分开的理由是它们的失败模式完全不同。评分会因为预算熔断、模型超时、候选进
FAILED 而少算几套；度量则永远应该能跑完并如实报告「这次只有 4/6 有分数」。
把两者合成一个命令，那个「少了 2 套」就会被一次异常吞掉 —— 而覆盖率下降
正是指标突然变好最常见的原因（见 `labels.coverage`）。

## 每套房源取哪一行分数

`listing_valuation` 是 append-only 的，同一套房源在不同 preference_version /
不同 run 下都有行。这里取**最新一行**（`scored_at DESC`）。

⚠️ 不按 `rubric_version` 过滤：那样会在换 rubric 的当天把整个 golden set 变成
空集，指标图上出现一个断点，而断点看起来和「跑挂了」一样。改成如实取最新，
并把当时的 rubric / criteria 版本记在 `eval_run` 上 —— 分辨是靠归因字段，
不是靠过滤。
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from bluebower_contracts import resolved_sold_price

from .labels import GoldenSet, coverage
from .metrics import Metric, precision_at_k, spearman

log = logging.getLogger(__name__)

PRECISION_K = 10
"""design.md §7 写的是 precision@10。样本不足时 `precision_at_k` 会把它标成
退化并说明原因，而不是悄悄换一个更小的 k —— 换 k 会让不同批次的数字不可比。"""


@dataclass(frozen=True, slots=True)
class ScoredListing:
    listing_id: str
    fit_score: float
    value_score: float
    asking_price: int | None
    """value 轴要拿它与成交价作差。区间房源存的是**中值**（collector 压出来的），
    所以这里的溢价率也是相对中值 —— 与看板画区间用的是同一个约定。"""
    observed_sold_price: int | None = None
    """已售页面上采集到的成交价。**优先于人工标注**，规则在
    `bluebower_contracts.resolved_sold_price`。"""


async def fetch_scores(conn: Any, listing_ids: list[str]) -> list[ScoredListing]:
    """每个 listing_id 的最新一行评分。没有评分过的不出现在结果里。"""
    if not listing_ids:
        return []
    rows = await conn.fetch(
        """
        SELECT DISTINCT ON (v.listing_id)
               v.listing_id, v.fit_score, v.value_score, s.asking_price,
               l.sold_price AS observed_sold_price
        FROM listing_valuation v
        JOIN listing_snapshot s ON s.id = v.listing_snapshot_id
        JOIN listing l ON l.id = v.listing_id
        WHERE v.listing_id = ANY($1::text[])
        ORDER BY v.listing_id, v.scored_at DESC
        """,
        listing_ids,
    )
    return [
        ScoredListing(
            r["listing_id"],
            float(r["fit_score"]),
            float(r["value_score"]),
            r["asking_price"],
            r["observed_sold_price"],
        )
        for r in rows
    ]


def realised_premium(sold_price: int, asking_price: int) -> float:
    """成交价相对挂牌价的溢价率。**value 轴的地面真相。**

        premium = (sold − asking) / asking

    ## 为什么这个数能检验 `value_score`

    `value_score` 回答的是「这个挂牌价相对市场证据合不合理」。一套确实被低估的
    房子，市场会用竞价把它推上去 —— 成交显著高于指示价；挂高了的要么流拍、
    要么以指示价下缘成交。所以高 `value_score` 应当对应高溢价率。

    ⚠️ 这是对 §7「预测 vs 真实成交价的偏差分布」的**改写**，因为 `value_score`
    并不预测价格 —— 它是 0–100 的好坏分，与溢价率之间是秩的关系而不是等式。
    也因此这个指标只在同一批候选内可比：热市里所有房子都溢价，它测的是排序
    而不是绝对校准。
    """
    return (sold_price - asking_price) / asking_price


def compute_metrics(golden: GoldenSet, scored: list[ScoredListing]) -> list[Metric]:
    """标签 × 分数 → 指标。**纯函数** —— 不碰数据库，可以直接喂假数据测。

    两轴分别算、**分别报覆盖率**：fit 轴的分母是「标了 fit 的」，value 轴的分母
    是「录了成交价的」，后者通常小得多（房子得先卖掉）。合成一个覆盖率会让
    value 轴的样本不足被 fit 轴的充足掩盖过去。
    """
    by_id = golden.by_id()
    metrics: list[Metric] = []

    # ── fit 轴：人工 1–10 评分
    fit_labels = golden.with_fit()
    fit_ids = {label.listing_id for label in fit_labels}
    fit_paired = [s for s in scored if s.listing_id in fit_ids]
    have, total = coverage(fit_labels, [s.listing_id for s in scored])
    metrics.append(
        Metric(
            name="coverage_fit",
            value=(have / total) if total else None,
            detail={"scored": have, "labelled": total},
            # 覆盖率下降**必须**卡门禁：它是「指标变好了」最常见的假象来源。
            gated=True,
        )
    )

    ranked = [s.listing_id for s in sorted(fit_paired, key=lambda s: s.fit_score, reverse=True)]
    at_k = precision_at_k(ranked, golden.fit_relevant_ids(), PRECISION_K)
    metrics.append(
        Metric(
            name=f"precision_at_{PRECISION_K}_fit",
            value=at_k.value,
            detail=at_k.as_detail(),
            # 退化的指标不设门禁 —— 对一个不看排序的数字设阈值拦不住任何回归，
            # 只会在样本变动时随机地红。
            gated=not at_k.degenerate,
        )
    )
    if at_k.degenerate:
        log.warning("precision@%d (fit) 不可用：%s", PRECISION_K, at_k.reason)

    rho_fit = spearman(
        [s.fit_score for s in fit_paired],
        [float(by_id[s.listing_id].fit or 0) for s in fit_paired],
    )
    metrics.append(
        Metric("spearman_fit", rho_fit, {"n": len(fit_paired)}, gated=rho_fit is not None)
    )
    if rho_fit is None:
        log.warning("spearman (fit) 算不出来：n=%d，或某一侧方差为零", len(fit_paired))

    # ── value 轴：成交价，不是评分
    #
    # **采集到的优先于人工标注**（`resolved_sold_price`）：页面上那个数是成交价本身，
    # 人手填的来自记忆或转述，记错一位不会有任何东西发现，而它会直接变成
    # `realised_premium` 的分子。人工那一档接的是采集够不到的情况 —— 价格从不公布。
    labelled = {
        label.listing_id: label.sold_price
        for label in golden.with_sold_price()
        if label.sold_price is not None
    }
    observed = {s.listing_id: s.observed_sold_price for s in scored}
    sold = {
        listing_id: price
        for listing_id in set(labelled) | {k for k, v in observed.items() if v is not None}
        if (price := resolved_sold_price(observed.get(listing_id), labelled.get(listing_id)))
        is not None
    }
    # 缺挂牌价的算不了溢价率。**丢掉而不是当 0** —— 当 0 会让「没有挂牌价」变成
    # 「成交价等于挂牌价」，凭空造出一个中性观测。
    value_paired = [
        s for s in scored if s.listing_id in sold and s.asking_price and s.asking_price > 0
    ]
    metrics.append(
        Metric(
            name="coverage_value",
            value=(len(value_paired) / len(sold)) if sold else None,
            detail={"scored_and_sold": len(value_paired), "sold": len(sold)},
            gated=bool(sold),
        )
    )

    if not value_paired:
        # 一套都还没卖 —— 这是当下的真实状态，不是失败。两个指标为 None，
        # `write_run` 因此不落行，曲线上不会出现一个假的起点。
        log.info("value 轴还没有成交价 —— 它的指标这次算不出来（房子得先卖掉）")
        metrics.append(Metric(f"precision_at_{PRECISION_K}_value", None, {"n": 0}))
        metrics.append(Metric("spearman_value", None, {"n": 0}))
        return metrics

    premiums = {
        s.listing_id: realised_premium(sold[s.listing_id], s.asking_price or 1)
        for s in value_paired
    }
    ranked_value = [
        s.listing_id for s in sorted(value_paired, key=lambda s: s.value_score, reverse=True)
    ]
    # 「相关」= 成交价不低于挂牌价。用 0 作阈值而不是分位数：分位数在小样本上
    # 会让「相关」的定义随样本变化，两次运行因此不可比。
    relevant = {lid for lid, premium in premiums.items() if premium >= 0}
    at_k_value = precision_at_k(ranked_value, relevant, PRECISION_K)
    metrics.append(
        Metric(
            name=f"precision_at_{PRECISION_K}_value",
            value=at_k_value.value,
            detail=at_k_value.as_detail() | {"relevance": "sold at or above asking"},
            gated=not at_k_value.degenerate,
        )
    )
    if at_k_value.degenerate:
        log.warning("precision@%d (value) 不可用：%s", PRECISION_K, at_k_value.reason)

    rho_value = spearman(
        [s.value_score for s in value_paired],
        [premiums[s.listing_id] for s in value_paired],
    )
    metrics.append(
        Metric(
            "spearman_value",
            rho_value,
            {"n": len(value_paired), "against": "realised premium over asking"},
            gated=rho_value is not None,
        )
    )
    if rho_value is None:
        log.warning("spearman (value) 算不出来：n=%d，或某一侧方差为零", len(value_paired))

    return metrics


def git_sha() -> str | None:
    """当前 commit。指标点没有它就无法回答「这个跳变是哪次改动造成的」。"""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = out.stdout.strip()
    return sha or None


async def write_run(
    conn: Any,
    metrics: list[Metric],
    *,
    kind: str,
    subset: str | None,
    rubric_version: str,
    criterion_set_version: int | None,
    variant: str | None,
) -> int:
    """落一次 eval_run 及其指标，返回 run id。

    ⚠️ **`value is None` 的指标不写行。** 写 NULL 会让 `/evals/metrics` 的曲线
    出现一个点，而「算不出来」在图上应当是**没有点**，不是一个位置暧昧的点。

    `subset` 必须落库：smoke（十来条）与 full（全量）的 precision 不可比，
    混在一条曲线上会让每次 PR 与 merge 的交替看起来像剧烈的质量波动。
    """
    run_id = await conn.fetchval(
        """
        INSERT INTO eval_run
            (started_at, kind, subset, rubric_version, criterion_set_version, git_sha, variant)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        RETURNING id
        """,
        datetime.now(UTC),
        kind,
        subset,
        rubric_version,
        criterion_set_version,
        git_sha(),
        variant,
    )
    for metric in metrics:
        if metric.value is None:
            log.info("跳过 %s —— 算不出来，不写库", metric.name)
            continue
        await conn.execute(
            "INSERT INTO eval_metric (eval_run_id, name, value, detail) VALUES ($1,$2,$3,$4)",
            run_id,
            metric.name,
            metric.value,
            {**metric.detail, "gated": metric.gated},
        )
    return int(run_id)
