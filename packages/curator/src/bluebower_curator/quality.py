"""Quality Agent。design.md §3.5。

**确定性部分算指标，agentic 部分诊断根因** —— 而这两半之间有一条这个仓库反复
强调的界线：指标怎么动是算术，为什么动才是判断。所以这里没有一次「让模型算一下
precision 掉了多少」的调用。

## 它最重要的行为是拒绝回答

golden set 只有 4 条时，`spearman_fit` 从 −0.95 变成 −0.40 不是「改进」，是噪音 ——
四个点上的秩相关本来就在 ±1 之间乱跳。让模型去解释那个变化，它一定能编出一段
听起来很有道理的话（「valuation prompt 对土地权重的表述可能偏强」），而那段话会
进 PR 描述、会被当成洞察、会引出一次针对四条噪音的 prompt 修改。

所以样本不足时**代码直接给出 `insufficient_data` 并且不调用模型**（`MIN_SAMPLE`）。
契约层还加了一条：`insufficient_data` 不许带 `proposed_change`。两道锁是刻意的 ——
这是这个 agent 最容易出错、且错了最难被发现的地方。

## 护栏：只能提议

§3.5 写的是「只能开 PR，绝不允许自动修改生产 prompt」。本模块不写任何文件、不改
任何 prompt，返回一个 `QualityReview` 给调用方（scripts/quality_review.py）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from bluebower_contracts import MetricDelta, QualityReview
from bluebower_telemetry import ROUTES, InstrumentedAnthropic

log = logging.getLogger(__name__)

MIN_SAMPLE = 10
"""golden set 至少这么多条，才值得让模型解释指标变化。

10 不是统计显著性的门槛（那要更多），而是「秩相关不再由单条房源主导」的下限：
n=4 时挪动一条房源的位置能把 Spearman 从 −0.95 翻到 +0.4。见 eval/README.md
里刻度那一节 —— 同一个理由的另一面。
"""

NOISE_BAND = 0.05
"""绝对变化小于这个值就当没动。指标本身有抖动（模型温度、检索顺序），
把每一次 0.01 都拿去诊断，等于教人忽略这个 agent 的输出。"""


@dataclass(frozen=True, slots=True)
class ReviewInput:
    """喂给模型的那份材料。**全部由代码算出**。"""

    deltas: list[MetricDelta]
    sample_size: int
    """本次 eval 覆盖的已标注房源数 —— 决定值不值得诊断。"""
    before_label: str
    after_label: str
    """两次运行的标识（run id + rubric/criteria 版本），归因要用。"""
    movers: list[str]
    """排名变化最大的几套房源，形如
    `24 Kawarren St: system 82.5 (rank 1) vs yours 4/10 (rank 4)`。"""
    changed_versions: list[str]
    """两次运行之间变过的东西：rubric、准则集版本、git sha。
    **这是根因诊断唯一的因果线索** —— 没有它，模型只能对着两列数字猜。"""


def metric_deltas(
    before: dict[str, float],
    after: dict[str, float],
    *,
    higher_is_better: set[str],
    noise_band: float = NOISE_BAND,
) -> list[MetricDelta]:
    """两次运行的指标差。`regressed` 由方向 + 噪音带决定，不问模型。

    只比**两次都有**的指标：新增指标没有可比对象，把它当成「从 0 涨上来」
    会在报告里造出一条假的改进。
    """
    out: list[MetricDelta] = []
    for name in sorted(set(before) & set(after)):
        delta = after[name] - before[name]
        moved = abs(delta) > noise_band
        worse = delta < 0 if name in higher_is_better else delta > 0
        out.append(
            MetricDelta(
                name=name,
                before=before[name],
                after=after[name],
                delta=delta,
                regressed=moved and worse,
            )
        )
    return out


def insufficient(sample_size: int, deltas: list[MetricDelta]) -> QualityReview | None:
    """要不要在调模型之前就停下来。停就返回结论，不停返回 None。

    两种停法，理由不同：
      · 样本太小   —— 解释的是噪音，模型给的会是编造的因果
      · 没有变化   —— 没有要诊断的东西，一次调用换一句「一切正常」
    """
    if sample_size < MIN_SAMPLE:
        return QualityReview(
            verdict="insufficient_data",
            diagnosis=(
                f"{sample_size} labelled listings is below the {MIN_SAMPLE} needed for a "
                "rank correlation to mean anything — a single listing changing places "
                "moves it more than any prompt edit would."
            ),
            suspected_cause="golden_set_too_small",
            evidence=[f"{d.name}: {d.before:.4f} → {d.after:.4f}" for d in deltas],
            confidence="high",
        )
    if not any(d.regressed for d in deltas) and all(abs(d.delta) <= NOISE_BAND for d in deltas):
        return QualityReview(
            verdict="noise",
            diagnosis=f"No metric moved by more than {NOISE_BAND} — nothing to diagnose.",
            suspected_cause="unknown",
            evidence=[f"{d.name}: {d.delta:+.4f}" for d in deltas],
            confidence="high",
        )
    return None


_SYSTEM = """You diagnose why an evaluation metric moved on a property-scoring system.

The numbers below were computed by deterministic code. Do not recompute them, and
do not quote a number that is not in the material you were given.

## What you are choosing between

    prompt               a prompt or rubric change moved the scores
    criteria             the criterion set changed — weights, a new criterion, a
                         re-ranking. fit_score is a weighted sum of criteria, so
                         this moves every listing at once
    preference_drift     the labels describe an earlier version of what the user
                         wanted; the system may be right and the labels stale
    data_source          an input changed underneath: quarterly medians landed,
                         a parser started returning different fields
    golden_set_too_small the movement is within what this sample size produces on
                         its own
    unknown              say so rather than picking the most plausible-sounding one

`preference_drift` and `golden_set_too_small` are the two people skip past. Both
mean the scores may be fine and the measurement is not — check them before
concluding the system got worse.

## Proposing a change

Only if you can name the mechanism: which prompt, what edit, and which metric it
should move. "Tighten the valuation prompt" is not a proposal. If the evidence
does not support a specific edit, leave `proposed_change` empty and say what
would settle it — a diagnosis with no fix is a useful result here.

Whatever you propose reaches production only as a pull request a human reads.
"""


def _user_prompt(material: ReviewInput) -> str:
    lines = "\n".join(
        f"  {d.name}: {d.before:.4f} → {d.after:.4f} ({d.delta:+.4f})"
        f"{'  ← regressed' if d.regressed else ''}"
        for d in material.deltas
    )
    movers = "\n".join(f"  {m}" for m in material.movers) or "  (not available)"
    changed = "\n".join(f"  {c}" for c in material.changed_versions) or "  (nothing recorded)"
    return f"""## Metrics: {material.before_label} → {material.after_label}
{lines}

Labelled listings in this evaluation: {material.sample_size}

## What changed between the two runs
{changed}

## Where system and human disagree most
{movers}
"""


async def review_quality(
    material: ReviewInput,
    *,
    client: InstrumentedAnthropic,
) -> QualityReview:
    """诊断一次指标变化。**样本不足时不花钱**，直接给结论（见 `insufficient`）。"""
    if (early := insufficient(material.sample_size, material.deltas)) is not None:
        log.info("quality review short-circuited: %s", early.verdict)
        return early

    return await client.parse(
        route=ROUTES["quality_agent"],
        output_format=QualityReview,
        system=_SYSTEM,
        messages=[{"role": "user", "content": _user_prompt(material)}],
        span_name="llm.quality_agent",
    )
