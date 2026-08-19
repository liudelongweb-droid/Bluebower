"""span 属性名 —— 集中在此一个模块。

⚠️ **为什么集中**：OpenTelemetry GenAI semantic conventions 仍是 experimental。
2026-06 的 semconv v1.42.0 把全部 `gen_ai.*` 属性与 span 移出主 semconv 仓库到
独立的 GenAI conventions 仓库，且**没有 1.0 release，名字仍可能在版本间变化**。

把名字集中在这里，semconv 变更时只改一个文件，不用在 40 处埋点里找。
运行时另需 `OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental` 才走最新格式。
"""

from typing import Final

# ---------------------------------------------------------------- GenAI semconv
# 以下名字来自 OTel GenAI conventions（experimental）。改动时同步更新本段注释的版本。
SEMCONV_VERSION: Final = "genai-experimental@2026-06"

GEN_AI_SYSTEM: Final = "gen_ai.system"
GEN_AI_OPERATION_NAME: Final = "gen_ai.operation.name"
GEN_AI_REQUEST_MODEL: Final = "gen_ai.request.model"
GEN_AI_REQUEST_MAX_TOKENS: Final = "gen_ai.request.max_tokens"
GEN_AI_RESPONSE_MODEL: Final = "gen_ai.response.model"
GEN_AI_RESPONSE_FINISH_REASONS: Final = "gen_ai.response.finish_reasons"
GEN_AI_USAGE_INPUT_TOKENS: Final = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS: Final = "gen_ai.usage.output_tokens"
GEN_AI_TOOL_NAME: Final = "gen_ai.tool.name"

# semconv 尚未覆盖的字段，用 bluebower.* 前缀明确标记为自有扩展。
# 这四个是 Cost Agent（§3.6）的核心输入 —— 也正是不用第三方 instrumentor 的理由：
# 它们提取哪些字段由其自身决定，而这些是最新字段，有滞后风险。
CACHE_READ_TOKENS: Final = "bluebower.usage.cache_read_input_tokens"
CACHE_WRITE_TOKENS: Final = "bluebower.usage.cache_creation_input_tokens"
EFFORT: Final = "bluebower.request.effort"
THINKING_MODE: Final = "bluebower.request.thinking"

PARSE_ATTEMPTS: Final = "bluebower.parse_attempts"
"""结构化输出被合理性校验拒绝后重试了几次。**只在 >1 时设置**，
所以「这个属性存在」本身就是一次可查询的告警：某条路由上它频繁出现，
说明 prompt 在诱导模型写空话，而不是模型偶尔犯懒。"""

# ---------------------------------------------------------------- 成本
COST_USD: Final = "bluebower.cost.usd"
UNIT_PRICE_IN: Final = "bluebower.cost.unit_price_input_per_mtok"
UNIT_PRICE_OUT: Final = "bluebower.cost.unit_price_output_per_mtok"
"""§6.2：单价随 span 存快照，不能只存 cost_usd。

Sonnet 5 的 $2/$10 促销价在 2026-08-31 结束 —— 否则 Cost Agent 的历史成本曲线
会出现一个与系统行为无关的台阶。
"""

# ---------------------------------------------------------------- 业务维度
RUN_ID: Final = "bluebower.run_id"
LISTING_ID: Final = "bluebower.listing_id"
USER_ID: Final = "bluebower.user_id"
LANE: Final = "bluebower.lane"
REUSE_REASON: Final = "bluebower.reuse.reason"
"""§3.1.4：打在 candidate span 上，让存量重评的 trace 一眼可辨
（research/triage 子 span 的缺失本身也是可见的）。"""
TERMINAL_STATE: Final = "bluebower.terminal_state"
NEEDS_RESEARCH: Final = "bluebower.triage.needs_research"
DIVERGENCE_SCORE: Final = "bluebower.divergence_score"
RESEARCH_ROUNDS: Final = "bluebower.research_rounds"

# ---------------------------------------------------------------- 大 payload
# OTel 的 attribute 只能放标量，工具调用的大段 JSON 输入输出塞不进去。
# SpanProcessor 会把这两个键挑出来写进 span 表的专门列（JSONB），不作为 attribute。
PAYLOAD_INPUT: Final = "bluebower.payload.input"
PAYLOAD_OUTPUT: Final = "bluebower.payload.output"
PAYLOAD_KEYS: Final = frozenset({PAYLOAD_INPUT, PAYLOAD_OUTPUT})


class Operation:
    """`gen_ai.operation.name` 的取值。对齐 semconv 的 span 名约定。"""

    CHAT: Final = "chat"
    EXECUTE_TOOL: Final = "execute_tool"
    INVOKE_AGENT: Final = "invoke_agent"
