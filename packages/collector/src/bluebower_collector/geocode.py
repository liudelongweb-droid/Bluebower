"""地址 → 坐标。design.md §3.2。

## 为什么这不是 agent 的活

搜索结果页的 payload 里**没有坐标**（实测 24/24 全无），而详情页有。缺坐标时
`proximity` 与 `within_zone` 两类准则判 UNKNOWN —— 按当前权重那是 0.5 的分母。

补它的诱惑是让模型猜一个，但 `normalize.py` 那三条守卫里最要紧的一条正好否掉这条
路：**引文必须逐字出现在原文里**。坐标不在文案里，没有引文可对。放宽守卫去让模型
"给一个合理的经纬度"，产出与真值长得一模一样却无法分辨。

⚠️ 而且**假坐标比没坐标危险得多**。没有坐标时准则老实地判 UNKNOWN；有假坐标时它
自信地判 PASS —— `within_zone` 是拿这个点去测学区多边形的内外，**差一百米就静默
翻面**。

坐标是查表，不是推断。

## 两条守卫

**只收 `ROOFTOP`。** Google 的 `location_type` 有四档，只有它表示"定位到了那栋
建筑"。`RANGE_INTERPOLATED` 是按门牌号在街段上插值，`GEOMETRIC_CENTER` /
`APPROXIMATE` 更粗 —— 那正是"差一百米"的来源。宁可留空。

**只取 `geometry.location`，绝不动 suburb / postcode。** 实测 `42 Baker Parade,
Glen Iris 3146` 被 Google 匹配成 `Ashburton VIC 3147` —— 边界地址上两边的行政归属
本就不一致。我们要的是那个点，不是它的标签；拿 Google 的 suburb 覆盖 REA 的，会让
market_baseline 去查一个错误的 suburb。
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

log = logging.getLogger(__name__)

GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"

REQUEST_TIMEOUT = 10.0
"""不做成参数：ruff 的 ASYNC109 提醒得对 —— 一个叫 timeout 的形参会被读成
"这个函数自己实现了超时"，而超时是 httpx 的事。"""

ACCEPTED_PRECISION = "ROOFTOP"
"""见模块 docstring。这个常量刻意不做成可配置项 —— 放宽它的后果是静默的。"""


async def geocode_one(
    client: httpx.AsyncClient, address: str, *, api_key: str
) -> tuple[float, float] | None:
    """一个地址 → `(latitude, longitude)`，定位不到那栋建筑就返回 None。

    `region=au` 是必需的：没有它，`Glen Iris` 这类地名在别的国家也有同名，
    Google 会按调用方 IP 猜，而结果看不出是猜的。
    """
    try:
        response = await client.get(
            GEOCODE_URL, params={"address": address, "key": api_key, "region": "au"}
        )
    except httpx.HTTPError as exc:
        # 网络问题不该让整轮跑不起来 —— 缺坐标是受支持的降级状态。
        log.warning("geocode 请求失败 %s: %s", address, exc)
        return None

    body: dict[str, Any] = response.json()
    status = body.get("status")
    if status == "ZERO_RESULTS":
        log.info("geocode 查无此址: %s", address)
        return None
    if status != "OK":
        # OVER_QUERY_LIMIT / REQUEST_DENIED 之类。带上 error_message —— 配额与
        # API 未启用是最常见的两种，而它们的表现都是"坐标全空"。
        log.warning("geocode %s: %s %s", address, status, body.get("error_message", ""))
        return None

    result = body["results"][0]
    geometry = result.get("geometry") or {}
    if geometry.get("location_type") != ACCEPTED_PRECISION:
        log.info(
            "geocode 精度不足，丢弃: %s (%s → %s)",
            address,
            geometry.get("location_type"),
            result.get("formatted_address"),
        )
        return None

    location = geometry.get("location") or {}
    latitude, longitude = location.get("lat"), location.get("lng")
    if not isinstance(latitude, float) or not isinstance(longitude, float):
        return None
    return latitude, longitude


async def geocode_addresses(
    addresses: dict[str, str], *, api_key: str
) -> dict[str, tuple[float, float]]:
    """`{listing_id: 地址}` → `{listing_id: (lat, lon)}`，查不到的**不出现在结果里**。

    调用方只传缺坐标的那些 —— 已经有坐标的房源不该再查一次：那是白花钱，而且
    Google 的结果未必比 REA 自己的 geocode 更准（REA 的来自房源登记，不是地址匹配）。

    逐个串行请求。地址数是个位数到几十，且 Google 的地理编码没有批量接口；
    并发在这个量级上省不下什么，却会更容易撞配额限制。
    """
    if not api_key or not addresses:
        return {}

    found: dict[str, tuple[float, float]] = {}
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        for listing_id, address in addresses.items():
            point = await geocode_one(client, address, api_key=api_key)
            if point is not None:
                found[listing_id] = point

    log.info("geocode: %d 个地址补到 %d 个坐标", len(addresses), len(found))
    return found
