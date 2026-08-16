"""`InstrumentedAnthropic.parse` 的重试环。见 anthropic_client.py。

契约层的合理性校验（`ValuationJudgement._rationales_say_something`）只有在
**有得重试**的时候才是一个修复；否则它把「一条废理由落库」换成「整个候选
FAILED」，那不见得更好。这个文件锁的就是那条重试路径。

用假 client 而不是录制回放：测的是 wrapper 的控制流（重试几次、投诉发回去了没有、
花费累加了没有），不是模型行为。真调用在这里既慢又贵，而且第一次返回什么完全
不受控 —— 那正是要构造出来的东西。
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from anthropic.types import TextBlock
from bluebower_contracts import ValuationJudgement
from bluebower_telemetry import (
    ROUTES,
    InstrumentedAnthropic,
    OutputRejectedError,
    StructuredOutputError,
)
from bluebower_telemetry import attributes as A
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

GOOD_FIT = (
    "Land clears its threshold and the commute is inside the ideal band; the "
    "school zone is what holds this one back."
)
GOOD_VALUE = (
    "Asking sits 11% under the suburb median with a flat four-quarter trend and "
    "nothing in the research explaining the discount."
)


def _payload(**overrides: object) -> str:
    body: dict[str, Any] = {
        "semantic_verdicts": [],
        "fit_rationale": GOOD_FIT,
        "value_score": 71.0,
        "value_rationale": GOOD_VALUE,
        "red_flags": [],
        "confidence": "high",
    }
    body.update(overrides)
    return json.dumps(body)


# ══════════════════════════════════════════ 假 SDK
#
# 只实现 wrapper 真正用到的那几个属性。多实现一点就等于在测试里重述 SDK 的形状，
# 而 SDK 换形状时我们要的是**真实调用失败**，不是假货陪着一起对。


def _block(text: str) -> TextBlock:
    """必须是**真的** `TextBlock`。

    wrapper 用 `isinstance(block, TextBlock)` 挑正文（`content` 是十几种块的
    联合，只有这一种有 `.text`）。鸭子类型的假块会让正文被当成空字符串，
    于是所有测试都以 StructuredOutputError 收场 —— 而那是假货的问题，
    不是被测代码的问题。
    """
    return TextBlock(type="text", text=text, citations=None)


class _Usage:
    input_tokens = 1_000
    output_tokens = 200
    cache_read_input_tokens = 0
    cache_creation_input_tokens = 0


class _Response:
    def __init__(self, text: str, stop_reason: str = "end_turn") -> None:
        self.content = [_block(text)]
        self.stop_reason = stop_reason
        self.model = "claude-opus-5"
        self.usage = _Usage()


class _Stream:
    def __init__(self, response: _Response) -> None:
        self._response = response

    async def __aenter__(self) -> _Stream:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def get_final_message(self) -> _Response:
        return self._response


class _Messages:
    def __init__(self, responses: list[_Response]) -> None:
        self._responses = list(responses)
        self.calls: list[list[dict[str, Any]]] = []

    def stream(self, **kwargs: Any) -> _Stream:
        # 记下每次实际发出去的 messages —— 重试有没有把投诉带上就看这个
        self.calls.append(list(kwargs["messages"]))
        return _Stream(self._responses.pop(0))


class _Client:
    def __init__(self, responses: list[_Response]) -> None:
        self.messages = _Messages(responses)


def _wrapper(*responses: _Response) -> tuple[InstrumentedAnthropic, _Messages]:
    client = _Client(list(responses))
    return InstrumentedAnthropic(client), client.messages  # type: ignore[arg-type]


async def _parse(client: InstrumentedAnthropic, **kwargs: Any) -> ValuationJudgement:
    return await client.parse(
        route=ROUTES["valuation"],
        output_format=ValuationJudgement,
        messages=[{"role": "user", "content": "score this listing"}],
        **kwargs,
    )


# ══════════════════════════════════════════ 测试


async def test_a_good_first_response_is_not_retried() -> None:
    """默认路径不该因为加了重试而多花一次钱。"""
    client, messages = _wrapper(_Response(_payload()))
    judgement = await _parse(client)
    assert judgement.value_score == 71.0
    assert len(messages.calls) == 1


async def test_a_useless_rationale_is_retried_and_the_retry_accepted() -> None:
    """这是整个改动的核心路径：模型第一次写了 "placeholder"，
    第二次带着投诉改对，候选正常评完 —— 既没落库废话，也没白丢一个候选。"""
    client, messages = _wrapper(
        _Response(_payload(value_score=0.0, value_rationale="placeholder")),
        _Response(_payload()),
    )
    judgement = await _parse(client)
    assert judgement.value_rationale == GOOD_VALUE
    assert len(messages.calls) == 2


async def test_the_retry_carries_the_rejected_text_and_the_complaint() -> None:
    """**不是重发一遍原请求。** 模型看不到自己错在哪就没有理由改对，
    而重发原请求还会让它以为这是一次全新的评估。"""
    client, messages = _wrapper(
        _Response(_payload(value_score=0.0, value_rationale="placeholder")),
        _Response(_payload()),
    )
    await _parse(client)

    retry = messages.calls[1]
    assert len(retry) == 3  # 原 user + 违规的 assistant + 投诉
    assert retry[0]["role"] == "user"
    assert retry[1]["role"] == "assistant"
    assert "placeholder" in retry[1]["content"]

    correction = retry[2]["content"]
    assert retry[2]["role"] == "user"
    assert "value_rationale" in correction
    # 只让它重写措辞，不让它改判定 —— 否则重试会变成「换一个能自圆其说的分数」
    assert "Do not revise your verdicts or your score" in correction


async def test_two_useless_responses_raise_rather_than_pass_through() -> None:
    """一个 FAILED 候选在 RunReport 里看得见；一个写着 "placeholder" 的 0 分
    候选在看板上排第一却看不出有问题。所以这里选择抛。"""
    client, messages = _wrapper(
        _Response(_payload(value_score=0.0, value_rationale="placeholder")),
        _Response(_payload(value_score=0.0, value_rationale="n/a")),
    )
    with pytest.raises(OutputRejectedError) as caught:
        await _parse(client)
    assert caught.value.attempts == 2
    assert "value_rationale" in caught.value.complaint
    assert len(messages.calls) == 2


async def test_every_complaint_goes_back_not_just_the_first() -> None:
    """一次说完，否则第二次会把第一条改对、第二条原样重犯。

    只发第一条投诉时，两处出错的响应必然走到 `OutputRejectedError` —— 两次
    Opus 调用换来一个失败的候选，而它们本来一次就能修好。

    这里用两条空洞的 `evidence` 触发两个嵌套错误：字段级校验失败时 pydantic
    不会再跑模型级的 `model_validator`，所以「多条投诉」在实践中长这样。
    """
    bad_verdicts = [
        {"criterion_key": "renovated", "verdict": "satisfied", "evidence": "yes"},
        {"criterion_key": "north_facing", "verdict": "satisfied", "evidence": "-"},
    ]
    client, messages = _wrapper(
        _Response(_payload(semantic_verdicts=bad_verdicts)),
        _Response(_payload()),
    )
    await _parse(client)

    correction = messages.calls[1][2]["content"]
    assert "renovated" in correction
    assert "north_facing" in correction
    # loc 路径要在里面，模型才知道是哪一条判定的证据不行
    assert "semantic_verdicts.0" in correction
    assert "semantic_verdicts.1" in correction


async def test_truncation_is_not_retried() -> None:
    """`max_tokens` 没变，第二次一样会断 —— 重试只是重复付钱。

    这条与上一条一起，锁的是「两种失败走两条策略」这个区分。合成一个
    `except Exception` 就会把截断也拖进重试。
    """
    client, messages = _wrapper(_Response("", stop_reason="max_tokens"))
    with pytest.raises(StructuredOutputError):
        await _parse(client)
    assert len(messages.calls) == 1


async def test_refusal_is_not_retried() -> None:
    client, messages = _wrapper(_Response("", stop_reason="refusal"))
    with pytest.raises(StructuredOutputError):
        await _parse(client)
    assert len(messages.calls) == 1


async def test_the_retry_call_is_also_billed(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_set_usage_attrs` 是覆盖写。第二次调用若也走它，第一次的花费会被抹掉，
    而预算熔断（§3.6）读的正是这些 span —— 重试就成了免费的。

    断言落在**真实导出的 span 属性**上，而不是去 patch wrapper 的内部方法：
    要验的就是预算熔断最终会读到的那个数。

    `setup.tracer()` 走的是 `opentelemetry.trace.get_tracer`，所以在那一层
    换成带内存 exporter 的 provider 就够了 —— 不必调 `init_tracing`
    （它会连 Postgres）。
    """
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(otel_trace, "get_tracer", provider.get_tracer)

    client, _ = _wrapper(
        _Response(_payload(value_score=0.0, value_rationale="placeholder")),
        _Response(_payload()),
    )
    await _parse(client)

    spans = [s for s in exporter.get_finished_spans() if s.name == "llm.messages"]
    assert len(spans) == 1
    attrs = spans[0].attributes or {}
    # 两次调用各 1000 input / 200 output —— 累加而不是覆盖
    assert attrs[A.GEN_AI_USAGE_INPUT_TOKENS] == 2_000
    assert attrs[A.GEN_AI_USAGE_OUTPUT_TOKENS] == 400
    assert attrs[A.PARSE_ATTEMPTS] == 2
