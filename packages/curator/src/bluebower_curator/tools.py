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
        """维州政府发布的某 suburb 某户型的中位成交价与四季度趋势。

        当任何论断依赖本地市场基线时调用 —— 例如判断要价是否偏离、
        或判断区域走势是上升还是下跌。数据为季度聚合，非逐笔成交。
        """
        with tool_span("get_suburb_medians"):
            from bluebower_contracts import PropertyType

            ctx = await repo.market_context(suburb, PropertyType(property_type))
            return (
                f"{suburb} / {property_type}：中位价 AUD {ctx.vic_median_price:,}，"
                f"四季度趋势 {ctx.vic_median_trend_4q:+.1%}，"
                f"基线发布于 {ctx.baseline_published_at:%Y-%m-%d}"
            )

    @beta_async_tool
    async def get_school_zones(address: str) -> str:
        """该地址所属的公立学校校区（primary / secondary）。

        当要价高于区域中位价且需要判断溢价是否由学区解释时调用。
        """
        with tool_span("get_school_zones"):
            # TODO(data): Domain Schools Data 是独立 package；
            # 备选是维州教育部的 school zones 开放数据集。待 §14.1 确认后接入。
            return f"（学区数据源待接入）address={address}"

    @beta_async_tool
    async def get_planning_data(address: str) -> str:
        """该地址的规划分区、覆盖层（heritage / development overlay）与临街道路等级。

        当需要判断「临主干道」「规划中的开发」「遗产限制」这类 red flag 时调用。
        """
        with tool_span("get_planning_data"):
            # TODO(data): VicPlan / Vicmap Planning 开放数据。
            return f"（规划数据源待接入）address={address}"

    @beta_async_tool
    async def get_transport_access(address: str) -> str:
        """最近的火车站/电车站与步行距离，以及到 CBD 的通勤时间估计。

        当偏好里包含通勤要求、或需要解释溢价/折价时调用。
        """
        with tool_span("get_transport_access"):
            # TODO(data): PTV 开放数据 + earthdistance（§5.6 陷阱 2：
            # 距离是度量的，走真实距离而非 embedding）
            return f"（交通数据源待接入）address={address}"

    return [get_suburb_medians, get_school_zones, get_planning_data, get_transport_access]


def build_research_tools(repo: Repo) -> list[Any]:
    return [*build_client_tools(repo), WEB_SEARCH_TOOL, WEB_FETCH_TOOL]
