"""Research Agent 的工具面。design.md §3.3。

工具描述要**规定何时调用**，不只说明它做什么 —— 近期 Opus 模型对工具的
触发更保守，把触发条件写进 description 对 should-call 率有可测的提升。
"""

from __future__ import annotations

from typing import Any

from anthropic import beta_async_tool
from bluebower_memory import Repo
from bluebower_telemetry import tool_span

# 服务端工具。⚠️ 用 _20260209 变体（自带 dynamic filtering，内部已在用
# code execution）——**不要再单独声明 code_execution**，两个执行环境会让模型混乱。
WEB_SEARCH_TOOL: dict[str, Any] = {
    "type": "web_search_20260209",
    "name": "web_search",
    "max_uses": 5,
    # 出站白名单在 K8s NetworkPolicy 层也有一份（§8.4）
    "allowed_domains": [
        "land.vic.gov.au",
        "discover.data.vic.gov.au",
        "data.melbourne.vic.gov.au",
        "planning.vic.gov.au",
        "vic.gov.au",
    ],
}

WEB_FETCH_TOOL: dict[str, Any] = {
    "type": "web_fetch_20260209",
    "name": "web_fetch",
    "max_uses": 5,
    "max_content_tokens": 20_000,
}


def build_client_tools(repo: Repo) -> list[Any]:
    """客户端工具 —— 读自己的 Postgres，不出网。

    闭包持有 repo 而非全局单例：eval 时可注入 fixture 库跑离线 trajectory eval。
    """

    @beta_async_tool
    async def get_suburb_medians(suburb: str, property_type: str) -> str:
        """Median sale price and four-quarter trend published by the Victorian
        government for a given suburb and property type.

        Call this whenever a claim depends on the local market baseline — for
        example to judge whether an asking price deviates, or whether the suburb
        is trending up or down. The data is quarterly aggregate, not individual
        sales.
        """
        with tool_span("get_suburb_medians"):
            from bluebower_contracts import PropertyType

            ctx = await repo.market_context(suburb, PropertyType(property_type))
            return (
                f"{suburb} / {property_type}: median AUD {ctx.vic_median_price:,}, "
                f"four-quarter trend {ctx.vic_median_trend_4q:+.1%}, "
                f"baseline published {ctx.baseline_published_at:%Y-%m-%d}"
            )

    @beta_async_tool
    async def get_school_zones(address: str) -> str:
        """The public school zones (primary / secondary) this address falls in.

        Call this when the asking price is above the suburb median and you need
        to judge whether the premium is explained by the school zone.
        """
        with tool_span("get_school_zones"):
            # TODO(data): Domain Schools Data 是独立 package；
            # 备选是维州教育部的 school zones 开放数据集。待 §14.1 确认后接入。
            return f"(school zone data source not yet connected) address={address}"

    @beta_async_tool
    async def get_planning_data(address: str) -> str:
        """Planning zone, overlays (heritage / development) and the road class of
        the street this address fronts.

        Call this when you need to judge red flags such as "fronts a main road",
        "planned development nearby" or "heritage restrictions".
        """
        with tool_span("get_planning_data"):
            # TODO(data): VicPlan / Vicmap Planning 开放数据。
            return f"(planning data source not yet connected) address={address}"

    @beta_async_tool
    async def get_transport_access(address: str) -> str:
        """Nearest train/tram stop with walking distance, plus an estimated
        commute time to the CBD.

        Call this when the preferences include a commute requirement, or when you
        need to explain a premium or a discount.
        """
        with tool_span("get_transport_access"):
            # TODO(data): PTV 开放数据 + earthdistance（§5.6 陷阱 2：
            # 距离是度量的，走真实距离而非 embedding）
            return f"(transport data source not yet connected) address={address}"

    return [get_suburb_medians, get_school_zones, get_planning_data, get_transport_access]


def build_research_tools(repo: Repo) -> list[Any]:
    return [*build_client_tools(repo), WEB_SEARCH_TOOL, WEB_FETCH_TOOL]
