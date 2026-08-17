"""Cost Agent。design.md §3.6。

**熔断是代码，优化是 agent。** 预算熔断（`Orchestrator.run_once` 里那段
`if spent >= cap`）必须是代码 —— 一个要靠模型判断「该不该停」的止损开关，
在模型出问题时正好也停不下来。这个模块管的是另一半：读 trace 找浪费模式、
提出路由变更，**且只能提出**。

## 分工

    确定性代码   把 span 聚合成每个节点的调用数、成本、token、缓存命中、延迟
                 —— 全是算术，模型碰不到（CLAUDE.md：模型解释数字，不计算数字）
    模型         看着这份聚合说「哪里在浪费、换什么杠杆、会掉什么」

## 两条守卫

1. **提案里的 `node` 必须是聚合里真实存在的 span 名**（`drop_unknown_nodes`）。
   模型很容易提出一条关于 `research_agent` 的建议，而这个仓库里那个 span 叫
   `llm.research` —— 一条指向不存在节点的建议无法被执行，也无法被证伪。
2. **每条提案必须带 `quality_risk` 与 `verification`**（契约层强制非空）。
   §3.6 的例子是「precision@10 从 0.71 → 0.69，成本降 40%」—— 没有后半句，
   「省 40%」只是一句广告。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from bluebower_contracts import CostReview

from . import attributes as A
from .anthropic_client import InstrumentedAnthropic
from .pricing import ROUTES

log = logging.getLogger(__name__)

MIN_CALLS_FOR_REVIEW = 20
"""少于这么多次模型调用就不值得让模型分析。

浪费模式是**统计现象**（「Research 的输入 token 二次增长」「某个前缀从不命中
缓存」），三五次调用上看到的差异是单次运行的偶然。这与 quality.py 的
`MIN_SAMPLE` 是同一条原则：宁可说数据不够，也不要生成一段读起来很像洞察的话。
"""

CACHE_MISS_ALERT_TOKENS = 4_096
"""前缀大于这个长度却完全没有缓存读写，才算「可能没打断点」。

阈值取最保守的那个模型的最小可缓存长度（Haiku 4.5 是 4096）—— 低于它的前缀
本来就缓存不了，报出来是不存在的问题。见 `anthropic_client` 里同一处判断。
"""


@dataclass(frozen=True, slots=True)
class NodeCost:
    """一个 span 名下的全部调用。**这就是模型能看到的全部数字**。"""

    node: str
    calls: int
    cost_usd: float
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    errors: int
    retries: int
    """结构化输出被打回、重试过的调用数（`bluebower.parse_attempts` > 1）。

    重试是**全价**的第二次调用（见 `parse()` 里那段累加 usage 的注释）。它不体现在
    调用数上 —— 一次「重试过的调用」和一次干净调用在 span 计数里一模一样，
    只有成本能看出差别，所以单列一栏。"""
    avg_latency_ms: float

    @property
    def avg_cost_usd(self) -> float:
        return self.cost_usd / self.calls if self.calls else 0.0

    @property
    def cache_hit_ratio(self) -> float:
        """命中率的分母是**可能被缓存的总量**（读 + 写 + 未缓存输入）。

        用 read/(read+write) 会让一个从没读到过缓存、但每次都在写的前缀
        显示成 0%，而一个只跑过一次的前缀显示成 0% —— 两者该被区分开。
        """
        total = self.input_tokens + self.cache_read_tokens + self.cache_write_tokens
        return self.cache_read_tokens / total if total else 0.0


def aggregate_spans(rows: list[dict[str, Any]]) -> list[NodeCost]:
    """`trace_span` 的行 → 每个节点一条。按成本降序 —— 读的人先看到最贵的。

    只认已经算好的属性（`bluebower.cost.usd` 等，由 `InstrumentedAnthropic` 写入），
    不在这里重算价格：单价是随 span 存下来的**快照**，事后按今天的价目表重算
    会把促销到期这类与系统无关的台阶算进降本效果里（§6.2）。
    """
    buckets: dict[str, dict[str, float]] = {}
    for row in rows:
        name = str(row.get("name") or "unknown")
        attrs: dict[str, Any] = dict(row.get("attributes") or {})
        acc = buckets.setdefault(
            name,
            {
                "calls": 0.0,
                "cost": 0.0,
                "input": 0.0,
                "output": 0.0,
                "cache_read": 0.0,
                "cache_write": 0.0,
                "errors": 0.0,
                "retries": 0.0,
                "latency": 0.0,
            },
        )
        # ⚠️ 属性名一律走 `attributes` 里的常量，不写字面量。写死字符串的代价是
        # 静默的零：拼错一个键 `.get()` 返回 0，聚合表照样出得来，只是那一列全是 0，
        # 而「这个节点没有缓存命中」看起来完全像一个真实发现。
        acc["calls"] += 1
        acc["cost"] += float(attrs.get(A.COST_USD, 0.0) or 0.0)
        acc["input"] += float(attrs.get(A.GEN_AI_USAGE_INPUT_TOKENS, 0) or 0)
        acc["output"] += float(attrs.get(A.GEN_AI_USAGE_OUTPUT_TOKENS, 0) or 0)
        acc["cache_read"] += float(attrs.get(A.CACHE_READ_TOKENS, 0) or 0)
        acc["cache_write"] += float(attrs.get(A.CACHE_WRITE_TOKENS, 0) or 0)
        acc["errors"] += 1.0 if str(row.get("status", "")).upper() == "ERROR" else 0.0
        acc["retries"] += 1.0 if float(attrs.get(A.PARSE_ATTEMPTS, 1) or 1) > 1 else 0.0
        acc["latency"] += float(row.get("latency_ms") or 0.0)

    nodes = [
        NodeCost(
            node=name,
            calls=int(acc["calls"]),
            cost_usd=acc["cost"],
            input_tokens=int(acc["input"]),
            output_tokens=int(acc["output"]),
            cache_read_tokens=int(acc["cache_read"]),
            cache_write_tokens=int(acc["cache_write"]),
            errors=int(acc["errors"]),
            retries=int(acc["retries"]),
            avg_latency_ms=acc["latency"] / acc["calls"] if acc["calls"] else 0.0,
        )
        for name, acc in buckets.items()
    ]
    return sorted(nodes, key=lambda n: n.cost_usd, reverse=True)


def waste_signals(nodes: list[NodeCost]) -> list[str]:
    """代码能自己看出来的浪费。**先算这个，再让模型看** ——
    能用算术判定的事不该花钱问模型，而把它们摆在模型面前也让它不必去猜。
    """
    total = sum(n.cost_usd for n in nodes)
    signals: list[str] = []
    for node in nodes:
        share = node.cost_usd / total if total else 0.0
        if share > 0.4:
            signals.append(
                f"{node.node} is {share:.0%} of spend "
                f"(${node.cost_usd:.4f} of ${total:.4f}) across {node.calls} calls"
            )
        avg_input = node.input_tokens / node.calls if node.calls else 0.0
        if (
            node.cache_read_tokens == 0
            and node.cache_write_tokens == 0
            and avg_input > CACHE_MISS_ALERT_TOKENS
        ):
            signals.append(
                f"{node.node} averages {avg_input:,.0f} input tokens with no cache reads "
                "or writes — the prefix may have no breakpoint, or it may be polluted"
            )
        if node.errors:
            signals.append(f"{node.node} had {node.errors} failed call(s) — paid for, discarded")
        if node.retries:
            signals.append(
                f"{node.node} had {node.retries} call(s) rejected by the contract layer and "
                "retried — each retry is a second full-price call"
            )
    return signals


def resolve_node(name: str, known: set[str]) -> str | None:
    """把模型写的节点名对到真实 span 名上。对不上返回 None。

    **先解析后丢弃，而不是直接丢。** 实测第一次真实调用里，模型把三条建议全写成了
    `valuation` / `research`，而 span 名是 `llm.valuation` / `llm.research` —— 内容
    完全可用，只是少了前缀。全丢掉的话，这个 agent 在正确工作的情况下产出为空。

    只做**无歧义**的解析：按最后一段点分名比对，恰好命中一个已知节点才算数。
    两个节点都能匹配时（`llm.valuation` 与 `batch.valuation`）返回 None ——
    猜一个等于把建议安到另一个节点头上，而那比丢掉它更糟：它看起来仍然可执行。
    """
    if name in known:
        return name
    tail = name.rsplit(".", 1)[-1]
    matches = {k for k in known if k.rsplit(".", 1)[-1] == tail}
    return matches.pop() if len(matches) == 1 else None


def drop_unknown_nodes(review: CostReview, known: set[str]) -> tuple[CostReview, list[str]]:
    """把条目的 `node` 对到真实 span 名上，对不上的丢掉。

    返回清理后的 review 与一份说明（改写了什么、丢了什么）。**留说明**：
    一次「模型给了三条、全被丢掉」与一次「模型什么都没提」在报告里长得一样，
    而前者说明 prompt 或解析这一层有问题。
    """
    notes: list[str] = []
    findings: list[Any] = []
    proposals: list[Any] = []

    for item, bucket, kind in (
        *[(f, findings, "finding") for f in review.findings],
        *[(p, proposals, "proposal") for p in review.proposals],
    ):
        resolved = resolve_node(item.node, known)
        if resolved is None:
            notes.append(f"dropped {kind} on unknown node {item.node!r}")
            continue
        if resolved != item.node:
            notes.append(f"{kind} node {item.node!r} → {resolved!r}")
        bucket.append(item.model_copy(update={"node": resolved}))

    return review.model_copy(update={"findings": findings, "proposals": proposals}), notes


_SYSTEM = """You look for waste in the trace of an LLM pipeline and propose routing
changes. You cannot apply anything — every proposal reaches production as a pull
request someone reads first.

All numbers were computed from the spans by deterministic code. Do not recompute
them and do not introduce a number that is not in the material below.

## Levers available

    model        route a node to a cheaper model
    effort       lower the reasoning effort on a node
    caching      add or move a cache breakpoint so a repeated prefix is not re-sent
    tool_limit   cap tool calls where the extra rounds are not buying evidence
    prompt_size  cut a prefix that is re-sent every round

## What makes a proposal usable

Name the node exactly as it appears in the table. Say what quality it puts at
risk, and how to check that risk — this system has a golden set and an ablation
harness, so "run the golden set and compare precision@10 and the two rank
correlations" is a real answer.

A saving with no stated risk is not a finding, it is a guess: if a change were
free, it would already be the default. Where the data does not support a
proposal, return none and say what you would need to see.
"""


def _user_prompt(nodes: list[NodeCost], signals: list[str]) -> str:
    total = sum(n.cost_usd for n in nodes)
    header = (
        f"{'node':28} {'calls':>6} {'cost $':>10} {'avg $':>9} "
        f"{'in tok':>9} {'out tok':>8} {'cache hit':>10} {'avg ms':>9}"
    )
    rows = "\n".join(
        f"{n.node:28} {n.calls:>6} {n.cost_usd:>10.5f} {n.avg_cost_usd:>9.5f} "
        f"{n.input_tokens:>9,} {n.output_tokens:>8,} {n.cache_hit_ratio:>9.1%} "
        f"{n.avg_latency_ms:>9.0f}"
        for n in nodes
    )
    routing = "\n".join(
        f"  {name:24} {route.model:20} effort={route.effort or '-':8} max_tokens={route.max_tokens:,}"
        for name, route in ROUTES.items()
    )
    detected = (
        "\n".join(f"  · {s}" for s in signals) or "  (none detected by the deterministic pass)"
    )

    return f"""## Spend by node — total ${total:.5f}
{header}
{rows}

## What the deterministic pass already found
{detected}

## Current routing table
{routing}
"""


async def review_cost(
    nodes: list[NodeCost],
    *,
    client: InstrumentedAnthropic,
) -> CostReview:
    """看一遍 trace 聚合，提出降本方案。**调用太少时不花钱问。**"""
    calls = sum(n.calls for n in nodes)
    if calls < MIN_CALLS_FOR_REVIEW:
        return CostReview(
            note=(
                f"{calls} model calls recorded — below the {MIN_CALLS_FOR_REVIEW} at which "
                "waste patterns can be told apart from single-run variance. Nothing proposed."
            )
        )

    signals = waste_signals(nodes)
    review = await client.parse(
        route=ROUTES["cost_agent"],
        output_format=CostReview,
        system=_SYSTEM,
        messages=[{"role": "user", "content": _user_prompt(nodes, signals)}],
        span_name="llm.cost_agent",
    )
    cleaned, dropped = drop_unknown_nodes(review, {n.node for n in nodes})
    for note in dropped:
        log.warning("cost review: dropped %s", note)
    return cleaned
