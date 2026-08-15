"""裸 Anthropic SDK 的 instrumented wrapper。design.md §6.3 / §12.5。

**为什么自己写而不用第三方 instrumentor**（OpenInference / OpenLLMetry）：
它们提取哪些字段由其自身决定，而 `cache_read_input_tokens`、`effort`、
adaptive thinking 配置是最新字段，且是 Cost Agent（§3.6）的核心输入。
这与 §12.5 拒绝 `ChatAnthropic` 是同一个理由 —— 为保证这几个字段一定拿得到，
自己写这一层。
"""

from __future__ import annotations

import json
import logging
from typing import Any, TypeVar

from anthropic import AsyncAnthropic
from anthropic.types import Message
from opentelemetry.trace import Status, StatusCode
from pydantic import BaseModel

from . import attributes as A
from .caching import min_cacheable_tokens
from .pricing import ModelRoute, compute_cost_usd, unit_price
from .setup import tracer

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

MAX_PAUSE_RESTARTS = 5
"""服务端工具（web_search）跑满 10 轮会返回 stop_reason="pause_turn"。"""


class StructuredOutputError(RuntimeError):
    """结构化输出为空。调用方据此把候选标 FAILED 或降级，而不是拿到 None。"""

    def __init__(self, stop_reason: str, model: str, max_tokens: int) -> None:
        hint = ""
        if stop_reason == "max_tokens":
            hint = f"（max_tokens={max_tokens} 可能不够 —— thinking 与正文共享此上限）"
        elif stop_reason == "refusal":
            hint = "（安全分类器拒绝，检查 stop_details.category）"
        super().__init__(f"{model} 返回了空的结构化输出，stop_reason={stop_reason}{hint}")
        self.stop_reason = stop_reason


class InstrumentedAnthropic:
    """所有模型调用的唯一入口。每次调用产生一个 `gen_ai.operation.name=chat` 的 span。"""

    def __init__(self, client: AsyncAnthropic) -> None:
        self._client = client

    # ------------------------------------------------------------ 结构化输出
    async def parse(
        self,
        *,
        route: ModelRoute,
        output_format: type[T],
        messages: list[dict[str, Any]],
        system: list[dict[str, Any]] | str | None = None,
        span_name: str = "llm.messages",
    ) -> T:
        """Triage / Valuation 用这个 —— 强制 JSON schema，禁止自由文本（§3.4）。

        `output_format` 直接吃 packages/contracts 的模型 —— 这是契约层最实用的价值：
        返回的是校验过的 Pydantic 实例。

        ⚠️ **必须走 `messages.stream()` 而不是 `messages.parse()`。** SDK 会用
        `max_tokens` 反推非流式请求的超时，超过 10 分钟就在**发出请求之前**抛
        `ValueError: Streaming is required for operations that may take longer than
        10 minutes`。valuation 路由是 Opus + `max_tokens=32_000`（thinking 与正文
        共享此上限，见 pricing.py 的注释），必然撞线 —— 实测 6/6 候选全在这里失败。
        流式还顺带解决了长请求的空闲连接被中断问题，`get_final_message()` 拿到的
        是同样的完整 Message，不需要处理逐事件。
        """
        kwargs = self._build_kwargs(route, messages, system)
        with tracer().start_as_current_span(span_name) as span:
            self._set_request_attrs(span, route, kwargs)
            span.set_attribute(A.PAYLOAD_INPUT, _truncate(json.dumps(messages, default=str)))
            try:
                async with self._client.messages.stream(
                    output_format=output_format, **kwargs
                ) as stream:
                    response = await stream.get_final_message()
            except Exception as exc:
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                span.record_exception(exc)
                raise
            self._set_usage_attrs(span, response, route)

            # pyright 抓到的真 bug：`parsed_output` 是 `T | None`。
            # 触发 None 的情形有两个都必须显式处理，不能静默返回 None：
            #   · stop_reason == "refusal" —— 安全分类器拒绝，content 为空或部分
            #   · stop_reason == "max_tokens" —— 输出被截断，JSON 不完整
            # Opus 5 的 thinking 默认开启且与正文共享 max_tokens，第二种尤其容易撞上。
            # 流式路径上 `parsed_output` 是否存在取决于 SDK 版本 —— 缺了就自己按
            # 契约模型校验文本，两条路都得到同一个类型，调用方无感。
            parsed: T | None = getattr(response, "parsed_output", None)
            if parsed is None and response.stop_reason not in ("refusal", "max_tokens"):
                text = "".join(
                    b.text for b in response.content if getattr(b, "type", None) == "text"
                )
                if text.strip():
                    parsed = output_format.model_validate_json(text)
            if parsed is None:
                reason = response.stop_reason or "unknown"
                span.set_status(Status(StatusCode.ERROR, f"no parsed output ({reason})"))
                raise StructuredOutputError(reason, route.model, route.max_tokens)

            span.set_attribute(A.PAYLOAD_OUTPUT, _truncate(parsed.model_dump_json()))
            return parsed

    # ------------------------------------------------------------ agentic loop
    async def run_tools(
        self,
        *,
        route: ModelRoute,
        tools: list[Any],
        messages: list[dict[str, Any]],
        system: list[dict[str, Any]] | str | None = None,
        span_name: str = "llm.tool_runner",
    ) -> Message:
        """Research Agent 用这个 —— 模型自主决定调什么工具、何时停（§3.3）。

        ⚠️ **Python 的 tool_runner 不会自动续跑 `pause_turn`**。服务端工具
        （本系统用 web_search）跑满迭代上限会以 `stop_reason="pause_turn"` 结束，
        而 runner 只在客户端工具产出结果后才继续 —— 于是暂停的一轮会被当成
        **最终结果静默返回**：没有报错、没有警告，只是一份被截断的调研。

        因此这里自己镜像 message 历史，检测到 pause_turn 后带着暂停的 assistant turn
        重启 runner，并给重启次数设上限（归入 §3.3 的护栏）。

        ⚠️ **必须 `stream=True`**，理由与 `parse()` 相同：research 路由是
        `max_tokens=32_000`，SDK 会据此反推非流式超时 >10 分钟并在发请求前抛
        `ValueError: Streaming is required...`。实测 4/4 候选全部死在这里 ——
        而且死在 triage 判定「需要调研」**之后**，也就是钱已经花了才失败。
        流式下每次迭代给的是一个 stream 而不是 Message，故下面兼容两种形状。
        """
        history = list(messages)
        restarts = 0

        with tracer().start_as_current_span(span_name) as span:
            self._set_request_attrs(span, route, self._build_kwargs(route, history, system))
            span.set_attribute(A.PAYLOAD_INPUT, _truncate(json.dumps(messages, default=str)))

            while True:
                kwargs = self._build_kwargs(route, history, system)
                runner = self._client.beta.messages.tool_runner(tools=tools, stream=True, **kwargs)

                last: Message | None = None
                async for item in runner:
                    # stream=True ⇒ item 是 stream，用 get_final_message() 取整轮结果；
                    # 兼容非流式形状，免得 SDK 版本差异让这里静默拿到错的东西。
                    message = (
                        await item.get_final_message()
                        if hasattr(item, "get_final_message")
                        else item
                    )
                    last = message
                    # runner 自己也维护一份历史但不暴露 —— 必须自己镜像才能重启
                    history.append({"role": "assistant", "content": message.content})
                    tool_response = runner.generate_tool_call_response()
                    if tool_response is not None:
                        history.append(tool_response)
                    self._accumulate_usage(span, message, route)

                if last is None or last.stop_reason != "pause_turn":
                    break

                restarts += 1
                if restarts > MAX_PAUSE_RESTARTS:
                    span.set_status(
                        Status(StatusCode.ERROR, "turn still paused after max restarts")
                    )
                    span.set_attribute("bluebower.pause_restarts_exhausted", True)
                    break
                span.add_event("pause_turn_restart", {"restart": restarts})

            if last is None:
                raise RuntimeError("tool_runner produced no message")
            span.set_attribute(A.GEN_AI_RESPONSE_FINISH_REASONS, [last.stop_reason or "unknown"])
            return last

    # ------------------------------------------------------------ 内部
    def _build_kwargs(
        self,
        route: ModelRoute,
        messages: list[dict[str, Any]],
        system: list[dict[str, Any]] | str | None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": route.model,
            "max_tokens": route.max_tokens,
            "messages": messages,
        }
        if system is not None:
            kwargs["system"] = system

        # ⚠️ Haiku 4.5 不支持 output_config.effort（传了会报错）→ route.effort 为 None。
        if route.effort is not None:
            kwargs["output_config"] = {"effort": route.effort}
            # adaptive thinking 只在支持的模型上设。Opus 5 默认就开着，
            # 显式设置等价；Haiku 4.5 用的是老一代 budget_tokens 形式，不设。
            kwargs["thinking"] = {"type": "adaptive"}
        return kwargs

    def _set_request_attrs(self, span: Any, route: ModelRoute, kwargs: dict[str, Any]) -> None:
        span.set_attribute(A.GEN_AI_SYSTEM, "anthropic")
        span.set_attribute(A.GEN_AI_OPERATION_NAME, A.Operation.CHAT)
        span.set_attribute(A.GEN_AI_REQUEST_MODEL, route.model)
        span.set_attribute(A.GEN_AI_REQUEST_MAX_TOKENS, route.max_tokens)
        if route.effort:
            span.set_attribute(A.EFFORT, route.effort)
        if "thinking" in kwargs:
            span.set_attribute(A.THINKING_MODE, kwargs["thinking"]["type"])

    def _set_usage_attrs(self, span: Any, response: Message, route: ModelRoute) -> None:
        usage = response.usage
        cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
        price = unit_price(route.model)
        cost = compute_cost_usd(
            price=price,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
        )

        span.set_attribute(A.GEN_AI_RESPONSE_MODEL, response.model)
        span.set_attribute(A.GEN_AI_USAGE_INPUT_TOKENS, usage.input_tokens)
        span.set_attribute(A.GEN_AI_USAGE_OUTPUT_TOKENS, usage.output_tokens)
        span.set_attribute(A.CACHE_READ_TOKENS, cache_read)
        span.set_attribute(A.CACHE_WRITE_TOKENS, cache_write)
        span.set_attribute(A.COST_USD, cost)
        # 单价快照 —— 促销价到期后曲线才不会出现与系统无关的台阶（§6.2）
        span.set_attribute(A.UNIT_PRICE_IN, price.input_per_mtok)
        span.set_attribute(A.UNIT_PRICE_OUT, price.output_per_mtok)
        if response.stop_reason:
            span.set_attribute(A.GEN_AI_RESPONSE_FINISH_REASONS, [response.stop_reason])

        # §13 的降本杠杆监控。三个条件缺一不可，否则告警会在正常路径上反复响：
        #
        #   cache_read == 0    读不到
        #   cache_write == 0   **也没在写** —— 每个新前缀的第一次调用必然是
        #                      「写入、无读取」，那是缓存正常工作的样子而非污染
        #   input > 该模型的最小可缓存长度
        #                      —— 阈值原本写死 1024，于是每次 Triage（Haiku 4.5，
        #                      前缀 1200–1600 token）都触发。但 Haiku 4.5 的最小值是
        #                      4096，那个前缀本来就缓存不了，报的是不存在的问题。
        #
        # 噪音告警比没有告警更糟：它会让真正的污染（datetime.now() / run_id 进了
        # system prompt）淹没在每轮十几条 WARNING 里。
        if (
            cache_read == 0
            and cache_write == 0
            and usage.input_tokens > min_cacheable_tokens(route.model)
        ):
            log.warning(
                "%s: no cache read or write with %d input tokens (min cacheable %d) — prefix polluted?",
                route.model,
                usage.input_tokens,
                min_cacheable_tokens(route.model),
            )

    def _accumulate_usage(self, span: Any, message: Message, route: ModelRoute) -> None:
        """tool_runner 每一轮都有独立 usage —— 累加而非覆盖。"""
        usage = message.usage
        price = unit_price(route.model)
        cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
        cost = compute_cost_usd(
            price=price,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
        )
        attrs = span.attributes or {}
        span.set_attribute(
            A.GEN_AI_USAGE_INPUT_TOKENS,
            attrs.get(A.GEN_AI_USAGE_INPUT_TOKENS, 0) + usage.input_tokens,
        )
        span.set_attribute(
            A.GEN_AI_USAGE_OUTPUT_TOKENS,
            attrs.get(A.GEN_AI_USAGE_OUTPUT_TOKENS, 0) + usage.output_tokens,
        )
        span.set_attribute(A.CACHE_READ_TOKENS, attrs.get(A.CACHE_READ_TOKENS, 0) + cache_read)
        span.set_attribute(A.CACHE_WRITE_TOKENS, attrs.get(A.CACHE_WRITE_TOKENS, 0) + cache_write)
        span.set_attribute(A.COST_USD, attrs.get(A.COST_USD, 0.0) + cost)
        span.set_attribute(A.UNIT_PRICE_IN, price.input_per_mtok)
        span.set_attribute(A.UNIT_PRICE_OUT, price.output_per_mtok)


def _truncate(text: str, limit: int = 100_000) -> str:
    """payload 进 JSONB 列，不进 attribute。仍设上限防单条 span 过大。"""
    return text if len(text) <= limit else text[:limit] + "…[truncated]"
