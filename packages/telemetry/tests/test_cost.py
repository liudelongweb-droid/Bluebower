"""Cost Agent 的确定性那一半。design.md §3.6。

聚合是算术，所以它归代码 —— 而这份聚合是模型能看到的**全部**数字，算错一栏，
后面那段分析就是在解释一个不存在的现象。两处最容易静默出错：

  · 属性名拼错 ⇒ `.get()` 返回 0 ⇒ 整列是 0，而「这个节点没有缓存命中」
    看起来完全像一个真实发现
  · 节点名对不上 ⇒ 模型提出一条关于不存在节点的建议，既不可执行也不可证伪
"""

from __future__ import annotations

from typing import Any

import pytest
from bluebower_contracts import CostFinding, CostReview, RoutingProposal
from bluebower_telemetry import aggregate_spans, attributes, drop_unknown_nodes, waste_signals
from bluebower_telemetry.cost import NodeCost
from pydantic import ValidationError


def _span(name: str, **attrs: Any) -> dict[str, Any]:
    """一条 span 行。属性键全部走 `attributes` 常量 —— 测试里写死字符串的话，
    生产代码拼错时这个测试会跟着一起错，两边一致地错。"""
    payload = {
        attributes.COST_USD: attrs.pop("cost", 0.0),
        attributes.GEN_AI_USAGE_INPUT_TOKENS: attrs.pop("input", 0),
        attributes.GEN_AI_USAGE_OUTPUT_TOKENS: attrs.pop("output", 0),
        attributes.CACHE_READ_TOKENS: attrs.pop("cache_read", 0),
        attributes.CACHE_WRITE_TOKENS: attrs.pop("cache_write", 0),
    }
    if "attempts" in attrs:
        payload[attributes.PARSE_ATTEMPTS] = attrs.pop("attempts")
    return {
        "name": name,
        "status": attrs.pop("status", "OK"),
        "latency_ms": attrs.pop("latency_ms", 100.0),
        "attributes": payload,
    }


# ══════════════════════════════════════════ 聚合


def test_calls_are_summed_per_node_and_sorted_by_cost() -> None:
    nodes = aggregate_spans(
        [
            _span("llm.triage", cost=0.001, input=1200, output=200),
            _span("llm.triage", cost=0.001, input=1300, output=180),
            _span("llm.valuation", cost=0.08, input=9000, output=1500),
        ]
    )

    assert [n.node for n in nodes] == ["llm.valuation", "llm.triage"], "最贵的排最前"
    triage = nodes[1]
    assert triage.calls == 2
    assert triage.cost_usd == pytest.approx(0.002)
    assert triage.input_tokens == 2500
    assert triage.avg_cost_usd == pytest.approx(0.001)


def test_cache_hit_ratio_counts_uncached_input_in_the_denominator() -> None:
    """分母是「本可以被缓存的总量」。用 read/(read+write) 的话，一个从没读到过
    缓存、但每次都在写的前缀会显示成 0% —— 与「压根没有缓存」看起来一样。"""
    [node] = aggregate_spans([_span("llm.research", input=1000, cache_read=3000, cache_write=0)])
    assert node.cache_hit_ratio == pytest.approx(0.75)

    [cold] = aggregate_spans([_span("llm.research", input=1000, cache_read=0, cache_write=3000)])
    assert cold.cache_hit_ratio == 0.0


def test_errors_and_retries_are_counted_separately_from_calls() -> None:
    """两者都是「付了钱没拿到东西」，但在 span 计数里与干净调用一模一样。"""
    [node] = aggregate_spans(
        [
            _span("llm.valuation", cost=0.08, attempts=2),
            _span("llm.valuation", cost=0.08, status="ERROR"),
            _span("llm.valuation", cost=0.08),
        ]
    )
    assert node.calls == 3
    assert node.retries == 1
    assert node.errors == 1


def test_missing_attributes_do_not_crash_the_aggregate() -> None:
    """老 span、或没走 InstrumentedAnthropic 的 span 会缺属性 —— 那不该让
    整份成本报告变成一个异常。"""
    nodes = aggregate_spans([{"name": "llm.old", "attributes": None, "latency_ms": None}])
    assert nodes[0].calls == 1
    assert nodes[0].cost_usd == 0.0


# ══════════════════════════════════════════ 确定性的浪费信号


def _node(name: str, **kwargs: Any) -> NodeCost:
    base = dict(
        node=name,
        calls=10,
        cost_usd=0.10,
        input_tokens=10_000,
        output_tokens=1_000,
        cache_read_tokens=0,
        cache_write_tokens=0,
        errors=0,
        retries=0,
        avg_latency_ms=500.0,
    )
    base.update(kwargs)
    return NodeCost(**base)  # type: ignore[arg-type]


def test_a_dominant_node_is_flagged_with_its_share() -> None:
    signals = waste_signals(
        [_node("llm.research", cost_usd=0.9), _node("llm.triage", cost_usd=0.1)]
    )
    assert any("llm.research" in s and "90%" in s for s in signals)


def test_a_large_prefix_with_no_cache_activity_is_flagged() -> None:
    signals = waste_signals([_node("llm.valuation", input_tokens=200_000, calls=10)])
    assert any("no cache reads" in s for s in signals)


def test_a_small_prefix_with_no_cache_activity_is_not_flagged() -> None:
    """低于模型的最小可缓存长度时，「没有缓存」是正常的 —— 报出来是不存在的问题，
    而噪音告警会把真的那条淹掉。这与 anthropic_client 里同一处判断是同一条理由。"""
    signals = waste_signals([_node("llm.triage", input_tokens=12_000, calls=10)])
    assert not any("no cache reads" in s for s in signals)


# ══════════════════════════════════════════ 幻觉节点


def _proposal(node: str) -> RoutingProposal:
    return RoutingProposal(
        node=node,
        lever="model",
        change="route to Haiku",
        expected_saving_pct=40,
        quality_risk="weaker evidence gathering",
        verification="golden set: precision@10 and both rank correlations",
    )


def test_a_missing_llm_prefix_is_resolved_not_discarded() -> None:
    """**实测过的那一种**：第一次真实调用里模型把三条建议全写成了 `valuation` /
    `research`，而 span 名是 `llm.valuation` / `llm.research`。内容完全可用，
    只少了前缀 —— 全丢掉的话这个 agent 在正常工作时产出为空。"""
    review = CostReview(proposals=[_proposal("valuation")])

    cleaned, notes = drop_unknown_nodes(review, {"llm.valuation", "llm.research"})

    assert cleaned.proposals[0].node == "llm.valuation"
    assert "→ 'llm.valuation'" in notes[0]


def test_an_ambiguous_name_is_dropped_rather_than_guessed() -> None:
    """两个已知节点都能匹配时，猜一个等于把建议安到另一个节点头上 ——
    比丢掉它更糟，因为它看起来仍然可执行。"""
    review = CostReview(proposals=[_proposal("valuation")])

    cleaned, notes = drop_unknown_nodes(review, {"llm.valuation", "batch.valuation"})

    assert cleaned.proposals == []
    assert "unknown node" in notes[0]


def test_a_node_that_does_not_exist_at_all_is_dropped() -> None:
    """设计文档里的称呼（`research_agent`）对不到任何 span —— 这样一条建议
    无法执行、也无法证伪。"""
    review = CostReview(
        findings=[
            CostFinding(node="llm.research", observation="expensive", evidence="60% of spend")
        ],
        proposals=[_proposal("research_agent")],
    )

    cleaned, notes = drop_unknown_nodes(review, {"llm.research", "llm.triage"})

    assert len(cleaned.findings) == 1
    assert cleaned.proposals == []
    assert "research_agent" in notes[0]


def test_a_saving_proposal_must_state_its_risk_and_how_to_check_it() -> None:
    """§3.6 的例子形如「precision@10 从 0.71 → 0.69，成本降 40%」——
    没有后半句，「省 40%」只是一句广告。契约层要求两个字段都在。"""
    with pytest.raises(ValidationError):
        RoutingProposal(  # type: ignore[call-arg]
            node="llm.valuation",
            lever="model",
            change="use Haiku",
            expected_saving_pct=80,
        )
