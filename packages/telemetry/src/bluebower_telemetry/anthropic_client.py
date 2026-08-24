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
from collections.abc import Sequence
from typing import Any, TypeVar, cast

from anthropic import AsyncAnthropic
from anthropic.lib._parse._transform import transform_schema
from anthropic.types import JSONOutputFormatParam, Message, TextBlock
from opentelemetry.trace import Status, StatusCode
from pydantic import BaseModel, ValidationError

from . import attributes as A
from .caching import CACHE_TTL_1H, CACHE_TTL_5M, min_cacheable_tokens
from .pricing import ModelRoute, compute_cost_usd, unit_price
from .setup import tracer

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

MAX_PAUSE_RESTARTS = 5
"""服务端工具（web_search）跑满 10 轮会返回 stop_reason="pause_turn"。"""

MAX_PARSE_ATTEMPTS = 2
"""合理性校验失败后总共尝试几次。

**2 而不是 3**：第二次带着具体投诉几乎总能改对，改不对说明问题不在措辞
（prompt 有歧义、rubric 与准则打架），再要一次只是重复付 Opus 的钱。
第三次仍失败时想知道的是「为什么」，那要看 span，不是再试一次。
"""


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


class OutputRejectedError(RuntimeError):
    """结构合法、内容不可用，且重试后仍不可用。

    与 `StructuredOutputError` 的区别正是这一层存在的理由：那个管的是「没有
    输出」（空、被截断、被拒绝），这个管的是「输出了，但是废话」——
    `value_rationale="placeholder"` 是一个合法的非空 str，此前没有任何一层拦它。

    **抛出而不是降级放行**：一个 FAILED 候选在 `RunReport` 里看得见，
    一个写着 "placeholder" 的 0 分候选在看板上排第一却看不出有问题。
    """

    def __init__(self, model: str, attempts: int, complaint: str) -> None:
        super().__init__(
            f"{model} 的结构化输出连续 {attempts} 次未通过契约层的合理性校验：{complaint}"
        )
        self.attempts = attempts
        self.complaint = complaint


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
        attempts: int = MAX_PARSE_ATTEMPTS,
        omit_fields: Sequence[str] = (),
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

        ## `omit_fields`：不要问模型那些代码本来就会覆盖的字段

        **这个参数存在是因为一次 400。** `CriterionProposal` 里的 `Criterion` 是
        五路判别联合，而强制结构化输出要把它编译成语法：

            The compiled grammar is too large, which would cause performance
            issues. Simplify your tool schemas or reduce the number of strict tools.

        逐个试出来的结论不是「schema 太长」—— 带着全部 description 的 12.5 KB 版本
        编译得动，而去掉 description 的 4.9 KB 版本编译不动。真正贵的是
        `weight` / `weight_source` / `weight_rationale` 这三个字段乘以五路分支：
        一个带上下界的 number、一个枚举、一个可空字符串，每一路都来一遍。

        而这三个字段**本来就不该问**：权重由 `weights_from_ranking` 从优先级顺序
        推导（ROC），`PUT /criteria` 保存时会把模型填的任何值覆盖掉。prompt 里
        写着「weight: always 0 … anything you put there is overwritten on save」——
        既然如此，让模型去填它就是纯浪费，只是此前那份浪费不要钱而已。

        所以这个参数的语义是**「这些字段由代码定，别问」**，编译得动只是顺带的
        结果。传进来的名字会从 schema 的每一层对象里摘掉（含 `required`），
        而**校验仍然走契约模型本身** —— 摘掉的字段由它的默认值补齐。

        ⚠️ 只能摘有默认值的字段。摘一个必填字段，模型不会返回它，接着每一次
        `model_validate_json` 都会失败，重试三次之后抛 `OutputRejectedError`。

        ## 校验失败要重试，不是直接失败（§3.4）

        契约模型上的 validator（`ValuationJudgement._rationales_say_something`）
        会拒掉「格式对、内容废」的输出。那种拒绝**值得再要一次**：模型看到具体的
        投诉后通常一次就能改对，而这是唯一能把 `value_rationale="placeholder"`
        挡在数据库外面的时机 —— 落库之后没有任何一层会再看它。

        重试把违规的原文与投诉一起发回去。不重发原始 user 消息，因为它还在
        `history` 里；重发会打断缓存前缀之后的连续性且毫无必要。
        """
        history = list(messages)

        with tracer().start_as_current_span(span_name) as span:
            self._set_request_attrs(span, route, self._build_kwargs(route, history, system))
            span.set_attribute(A.PAYLOAD_INPUT, _truncate(json.dumps(messages, default=str)))

            # 发给 SDK 的可能是一份摘过字段的 schema，但**校验用的永远是契约模型
            # 本身**（`_extract` 拿的是 `output_format`）—— 摘掉的字段由默认值补齐，
            # 其余约束一条都没松。
            wire_format: type[T] | JSONOutputFormatParam = output_format
            if omit_fields:
                wire_format = JSONOutputFormatParam(
                    type="json_schema", schema=_schema_without(output_format, omit_fields)
                )

            for attempt in range(1, attempts + 1):
                kwargs = self._build_kwargs(route, history, system)
                try:
                    async with self._client.messages.stream(
                        output_format=wire_format, **kwargs
                    ) as stream:
                        response = await stream.get_final_message()
                except Exception as exc:
                    span.set_status(Status(StatusCode.ERROR, str(exc)))
                    span.record_exception(exc)
                    raise

                # ⚠️ 重试的那次调用也要计费。`_set_usage_attrs` 是覆盖写，第二次
                # 调用会把第一次的花费抹掉 —— 而预算熔断（§3.6）读的正是这些
                # span。所以第一次设、其后累加，否则重试等于免费。
                if attempt == 1:
                    self._set_usage_attrs(span, response, route)
                else:
                    self._accumulate_usage(span, response, route)

                text = _text_of(response)
                try:
                    parsed = _extract(response, output_format, text)
                except ValidationError as exc:
                    # ⚠️ 这一条与 StructuredOutputError 是**两件事**，混在一起会
                    # 让重试策略也混在一起：截断与空输出重试没有意义（max_tokens
                    # 没变，第二次一样会断），而「JSON 完整、字段齐全、内容是
                    # placeholder」正好相反 —— 把具体投诉发回去通常一次就改对。
                    complaint = _complaint_of(exc)
                    span.add_event("output_rejected", {"attempt": attempt, "complaint": complaint})
                    log.warning(
                        "%s: 结构化输出未通过合理性校验（第 %d/%d 次）：%s",
                        route.model,
                        attempt,
                        attempts,
                        complaint,
                    )
                    if attempt < attempts:
                        history = [
                            *history,
                            {"role": "assistant", "content": text},
                            {"role": "user", "content": _correction(complaint)},
                        ]
                        continue
                    span.set_attribute(A.PARSE_ATTEMPTS, attempt)
                    span.set_status(Status(StatusCode.ERROR, f"output rejected: {complaint}"))
                    raise OutputRejectedError(route.model, attempts, complaint) from exc

                if parsed is None:
                    reason = response.stop_reason or "unknown"
                    span.set_status(Status(StatusCode.ERROR, f"no parsed output ({reason})"))
                    raise StructuredOutputError(reason, route.model, route.max_tokens)

                span.set_attribute(A.PAYLOAD_OUTPUT, _truncate(parsed.model_dump_json()))
                if attempt > 1:
                    span.set_attribute(A.PARSE_ATTEMPTS, attempt)
                return parsed

            raise AssertionError(
                "unreachable: the loop either returns or raises"
            )  # pragma: no cover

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

        ## 缓存（§13）

        这个循环是**全系统最贵的一段**，而且贵在一个隐蔽的地方：工具循环的输入是
        二次增长的。第 N 轮要重发前 N-1 轮的全部内容，其中包括 web_search 返回的
        整页搜索结果 —— 五轮下来，同一份搜索结果被全价重发了四次。实测 Research
        吃掉近一半成本（265K input token，**零命中**）。

        `parse()` 那条路径的前缀由 `caching.build_valuation_system` 打好断点送进来，
        工具循环这条路径此前**一个断点都没有**。这里补两个，各管一个复用维度：

          · system 前缀（tools + system）—— 20 个候选之间完全相同，跨房源复用，1h TTL
          · tool_result 滚动断点 —— 单房源内跨轮次复用，5m TTL

        为什么滚动而不是每轮各打一个：`cache_control` 每请求上限 4 个，跑到第五轮
        就会 400。滚动断点始终只保留最新的那一个，而它覆盖的前缀恰好包含此前所有轮次。
        """
        history = list(messages)
        restarts = 0
        system = _cache_system_prefix(system)
        # 上一轮打了断点的 block，下一轮把它摘掉再打新的（见下方 _roll_breakpoint）
        breakpoint_block: dict[str, Any] | None = None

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
                    #
                    # 这个 `cast` 是本文件唯一诚实的选择：runner 的迭代项在 SDK 里
                    # 是 `ParsedBetaMessage | BetaAsyncMessageStream` 的联合，而
                    # `stream=True` 时实际只会是后者 —— 这一点类型系统表达不了
                    # （`stream` 是运行时参数，不是重载维度）。两种形状的最终产物
                    # 都是 `Message`，下游只用 `.content` / `.usage` / `.stop_reason`。
                    raw: Any = item
                    message = cast(
                        "Message",
                        await raw.get_final_message() if hasattr(raw, "get_final_message") else raw,
                    )
                    last = message
                    # runner 自己也维护一份历史但不暴露 —— 必须自己镜像才能重启
                    history.append({"role": "assistant", "content": message.content})
                    # ⚠️ 异步 runner 的这个方法是 `async def` —— 漏掉 await 不会报错，
                    # 只会把一个**从未被 await 的 coroutine** 塞进 history：
                    # `is not None` 恒真，pause_turn 重启时那个 coroutine 会被当成
                    # 一条消息发出去。pause_turn 本就少见，所以这个 bug 一直没浮出来。
                    # 结果在 runner 内部有缓存，await 它不会让工具重跑一遍。
                    tool_response = await runner.generate_tool_call_response()
                    if tool_response is not None:
                        breakpoint_block = _roll_breakpoint(tool_response, breakpoint_block)
                        # cast 而不是 dict(...)：镜像的历史要和 runner 指向**同一个**
                        # 对象，滚动断点才是在改真正发出去的那份请求。
                        history.append(cast("dict[str, Any]", tool_response))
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
        # ⚠️ `.attributes` 只有 SDK 的 ReadableSpan 有。没装 TracerProvider 时
        # `start_as_current_span` 给的是 `NonRecordingSpan`，它连这个属性都没有 ——
        # 于是「累加 usage」这条路径会 AttributeError，而它同时服务于工具循环
        # 和 parse 的重试。两处都只在少见分支上跑，正好是最不该额外挂一次的地方。
        attrs: dict[str, Any] = getattr(span, "attributes", None) or {}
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


def _cache_system_prefix(
    system: list[dict[str, Any]] | str | None,
) -> list[dict[str, Any]] | str | None:
    """把 system 提升为块列表，并在最后一块上打 `cache_control`。

    渲染顺序是 tools → system → messages，所以打在最后一个 system 块上的断点
    **把工具定义一起缓存了** —— 而工具定义在一批候选里逐字相同，是唯一跨房源
    可复用的部分。

    调用方已经自己打过断点（`build_valuation_system` 那条路）就不动，
    否则会把同一个前缀切成两段，白占一个断点名额。

    ⚠️ 断点低于模型的最小可缓存长度会**静默失效** —— 不报错，
    `cache_creation_input_tokens` 就是 0。Research 走 Sonnet 5，阈值 1024 token。
    实测（`count_tokens`）：system 332 + 四个客户端工具 = **1374 token**，
    尚未计入 web_search / web_fetch 的定义（服务端工具，count_tokens 不收）。
    过线，所以这个断点是真的在缓存，不是摆设。

    这个数字会随工具面变化。若日后砍掉客户端工具导致前缀跌破 1024，兜底的是
    下面那个滚动断点：它覆盖的前缀包含 tools + system，量级远超阈值。
    """
    if system is None:
        return None
    blocks: list[dict[str, Any]] = (
        [{"type": "text", "text": system}]
        if isinstance(system, str)
        else [dict(block) for block in system]
    )
    if not blocks or any("cache_control" in block for block in blocks):
        return system
    blocks[-1]["cache_control"] = CACHE_TTL_1H
    return blocks


def _roll_breakpoint(
    tool_response: Any,
    previous: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """把滚动断点移到本轮 tool_result 的最后一块上，并摘掉上一轮的。

    **为什么改这个对象就能生效**：`generate_tool_call_response()` 的结果在 runner
    内部是缓存的（`_cached_tool_call_response`），紧接着 runner 会把**同一个对象**
    `append_messages()` 进它自己的消息历史。也就是说这里拿到的不是副本，改它就是
    在改 runner 下一轮要发出去的请求体。SDK 把它作为 result modification 钩子明确
    支持，`cache_control` 正是文档举的例子。

    只要不调 `append_messages()` / `set_messages_params()`，runner 的
    `_messages_modified` 保持 False，它仍会照常把这条消息接进历史 —— 单纯改字段
    不会打断它自己的流程。

    **为什么打在 tool_result 而不是 assistant turn**：一来 assistant 的 content 是
    pydantic 块、不好塞字段；二来 tool_result 排在 assistant turn **之后**，同一个
    断点顺带把这一轮的模型输出（含 web_search 整页结果）一起圈进了缓存前缀。

    形状不认识就原样返回上一轮的断点 —— 缓存是优化，SDK 换了形状也只该少省点钱，
    不该让整条 Research 挂掉。
    """
    content = tool_response.get("content") if isinstance(tool_response, dict) else None
    if not isinstance(content, list) or not content:
        return previous
    last = content[-1]
    if not isinstance(last, dict):
        return previous
    if previous is not None:
        # 每请求最多 4 个 cache_control，累加到第五轮就会 400
        previous.pop("cache_control", None)
    last["cache_control"] = CACHE_TTL_5M
    return last


def _text_of(response: Message) -> str:
    """拼出响应里的正文。**必须用 `isinstance(TextBlock)` 而不是 `b.type == "text"`**：
    `content` 是十几种块的联合（thinking、tool_use、web_search 结果……），只有
    `TextBlock` 有 `.text`，字符串比较不构成类型收窄，pyright 会对其余每一种块各报
    一次 `Cannot access attribute "text"`。运行时行为相同，但类型检查看得懂。
    """
    return "".join(block.text for block in response.content if isinstance(block, TextBlock))


def _schema_without(output_format: type[BaseModel], omit: Sequence[str]) -> dict[str, Any]:
    """契约模型 → 摘掉指定字段的严格 schema。见 `parse` 的 `omit_fields`。

    转换本身借 SDK 的 `transform_schema`：严格模式对 schema 有一串要求（每个
    object 都要显式 `additionalProperties: false`、字符串的 format 要在白名单里），
    自己拼一份的话，每升一次 SDK 就要重新对一遍。这里只在它的产物上做一件事 ——
    把该摘的字段从每一层对象里删掉。

    **每一层都要删，不能只删顶层。** 判别联合的各个分支住在 `$defs` 里，而要摘的
    正是它们共有的那几个字段 —— 只删顶层等于什么都没做。
    """
    dropped = set(omit)

    def strip(node: Any) -> Any:
        if isinstance(node, dict):
            typed = cast("dict[str, Any]", node)
            properties = typed.get("properties")
            if isinstance(properties, dict):
                for name in dropped:
                    cast("dict[str, Any]", properties).pop(name, None)
            required = typed.get("required")
            if isinstance(required, list):
                typed["required"] = [r for r in cast("list[Any]", required) if r not in dropped]
            for value in typed.values():
                strip(value)
        elif isinstance(node, list):
            for value in cast("list[Any]", node):
                strip(value)
        return node

    return cast("dict[str, Any]", strip(transform_schema(output_format)))


def _extract[M: BaseModel](response: Message, output_format: type[M], text: str) -> M | None:
    """把一轮响应变成契约实例。`None` = 没有可解析的输出（空 / 截断 / 被拒）。

    pyright 抓到的真 bug：`parsed_output` 是 `M | None`。触发 None 的两种情形
    都必须显式处理，不能静默返回 None：

      · stop_reason == "refusal"     安全分类器拒绝，content 为空或部分
      · stop_reason == "max_tokens"  输出被截断，JSON 不完整

    Opus 5 的 thinking 默认开启且与正文共享 max_tokens，第二种尤其容易撞上。

    流式路径上 `parsed_output` 是否存在取决于 SDK 版本（0.121 就没有）——
    缺了就自己按契约模型校验文本，两条路得到同一个类型，调用方无感。

    **`ValidationError` 原样抛出去**，由调用方决定是重试还是放弃 ——
    这个函数不知道还剩几次机会。
    """
    parsed: M | None = getattr(response, "parsed_output", None)
    if parsed is not None:
        return parsed
    if response.stop_reason in ("refusal", "max_tokens") or not text.strip():
        return None
    return output_format.model_validate_json(text)


def _complaint_of(exc: ValidationError) -> str:
    """从 `ValidationError` 里取出发回给模型的投诉。

    **全部错误都要带上，不只第一条。** 只发第一条时，一个既写错了
    `value_rationale` 又给了一条空洞 `evidence` 的响应，第二次会把第一条改对、
    第二条原样重犯 —— 两次调用换来一个 `OutputRejectedError`，而两条本来可以
    一次说完。

    每条错误上的 `loc` 指出是哪个字段（嵌套模型上是 `semantic_verdicts.0.evidence`
    这样的路径），模型据此知道要改哪里；`"Value error, "` 是 pydantic 包在外面的
    前缀，对模型是噪音，剥掉。
    """
    lines: list[str] = []
    for error in exc.errors():
        message = str(error.get("msg", "")).removeprefix("Value error, ")
        if not message:
            continue
        location = ".".join(str(part) for part in error.get("loc", ()))
        lines.append(f"{location}: {message}" if location else message)
    return " ".join(lines) or str(exc)


def _correction(complaint: str) -> str:
    """重试请求里那条 user 消息。**英文** —— 它是 prompt 文本（CLAUDE.md 语言规则）。

    只说哪里不对、要什么，**不重述任务**：原始 user 消息还在历史里，重述它
    会让模型以为这是一次新的评估而重新给分，那正是我们不想要的 —— 我们要的是
    同一份判断配一段说得出口的理由。
    """
    return (
        f"That response was rejected before it could be stored: {complaint}\n\n"
        "Return the same JSON object again with that field written properly. "
        "Do not revise your verdicts or your score to fit a new rationale — the "
        "judgement was accepted, only the wording was not. State the specific "
        "evidence behind the judgement you already made."
    )


def _truncate(text: str, limit: int = 100_000) -> str:
    """payload 进 JSONB 列，不进 attribute。仍设上限防单条 span 过大。"""
    return text if len(text) <= limit else text[:limit] + "…[truncated]"
