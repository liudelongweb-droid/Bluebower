"""旅行时间 —— proximity 准则的输入。design.md §2。

**为什么必须是真实路由而不是直线距离** —— 同一批候选、同一个目的地的实测对照：

    直线距离   CV  4.1%   全距 1.42 km
    驾车时间   CV 17.7%   全距 9.50 min      ← 离散度是前者的 4.3 倍

直线距离说这批房源「到目的地几乎一样远」，按候选集内方差缩放会把 proximity 判成
无区分度而降权到 0。实际它们差 9.5 分钟。

**而且两者的排序几乎是反的**：8 Jolie Vue 直线最近（10.03 km）却要开 19.2 分钟；
12 Abbotsford 直线更远（11.25 km）只要 14.9 分钟 —— Malvern East 走 Monash 出去
比 Balwyn North 快。绕行系数（路网里程 / 直线距离）在 1.36–1.49 之间，最高的
57 Relowe 恰好也是最慢的那条。用直线距离得到的不只是不精确的数，是错误的次序。

也**不做经验系数估算**（直线距离 × 1.3 之类）。宁可返回 `UNKNOWN` 让准则退出归一化
分母，也不要往 fit_score 里注入一个编造的数字 —— 后者永远不会被发现是错的。

## 用 Routes API，不是 Distance Matrix

⚠️ **Distance Matrix API 已于 2026-02-25 弃用**，移除目标 2026 年 5 月，之后调用直接
返回错误。这里用的是 `Routes API` 的 `computeRouteMatrix`：POST + JSON body +
**必需的 field mask**（`X-Goog-FieldMask` 决定返回哪些字段，也直接决定计费档位）。

单请求元素上限（origins × destinations）：一般 625，TRANSIT 与
TRAFFIC_AWARE_OPTIMAL 为 100。本模块一次只查一个目的地，所以上限就是房源数。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from bluebower_contracts import ProximityCriterion, TravelMode

log = logging.getLogger(__name__)

ROUTES_URL = "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix"
API_KEY_ENV = "GOOGLE_ROUTES_API_KEY"
MELBOURNE = ZoneInfo("Australia/Melbourne")

_MODE = {
    TravelMode.DRIVING: "DRIVE",
    TravelMode.TRANSIT: "TRANSIT",
    TravelMode.WALKING: "WALK",
    TravelMode.CYCLING: "BICYCLE",
}

_FIELD_MASK = "originIndex,destinationIndex,duration,distanceMeters,condition"
"""只取需要的字段。field mask 越窄计费越低，且这里确实不需要路径几何。"""


@dataclass(slots=True, frozen=True)
class TravelQuote:
    minutes: float
    distance_km: float


def next_departure(weekday: bool, depart_at: str, now: datetime | None = None) -> datetime:
    """把「工作日 20:00」解析成**下一个**符合条件的墨尔本本地时刻。

    两个不能省的理由：

    · `departureTime` 必须是未来时间 —— 带交通模型的查询对过去时刻会被拒。
    · 时区必须是墨尔本而不是 UTC。墨尔本有夏令时，同一个 "20:00" 在 AEDT 与 AEST
      下对应不同的 UTC 时刻，而晚高峰是否已经散去正取决于本地时钟。
    """
    hour, _, minute = depart_at.partition(":")
    local = (now or datetime.now(UTC)).astimezone(MELBOURNE)
    candidate = local.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
    if candidate <= local:
        candidate += timedelta(days=1)
    # 周一=0 … 周日=6
    while (candidate.weekday() < 5) is not weekday:
        candidate += timedelta(days=1)
    return candidate


def _waypoint(latitude: float, longitude: float) -> dict[str, Any]:
    return {"waypoint": {"location": {"latLng": {"latitude": latitude, "longitude": longitude}}}}


async def fetch_travel_matrix(
    client: httpx.AsyncClient,
    origins: dict[str, tuple[float, float]],
    criterion: ProximityCriterion,
    api_key: str | None = None,
    now: datetime | None = None,
) -> dict[str, TravelQuote]:
    """一次请求查全部房源到一个目的地的旅行时间。

    **批量是重点**：矩阵接口按元素计费，6 个房源查 1 个目的地是 1 次请求 6 个元素，
    而不是 6 次请求 —— 逐个查的费用和延迟都是数倍。

    `criterion.from_destination` 为真时把房源放在 destinations 一侧：晚 8 点是
    「从公司回家」，而带交通的驾车路线两个方向并不对称。

    没有 API key 时返回空字典，由判定器落到 `UNKNOWN`。这不是失败路径 ——
    未配置路由就是「这条准则暂时判不了」，与「判定为不满足」必须区分开。
    """
    key = api_key or os.environ.get(API_KEY_ENV)
    if not key:
        log.info("%s 未配置 —— proximity 准则 %r 将保持 UNKNOWN", API_KEY_ENV, criterion.key)
        return {}
    if not origins:
        return {}

    keys = list(origins)
    listing_points = [_waypoint(*origins[k]) for k in keys]
    destination = [_waypoint(criterion.destination_lat, criterion.destination_lon)]

    body: dict[str, Any] = {
        "origins": destination if criterion.from_destination else listing_points,
        "destinations": listing_points if criterion.from_destination else destination,
        "travelMode": _MODE[criterion.mode],
        "departureTime": next_departure(criterion.weekday, criterion.depart_at, now)
        .astimezone(UTC)
        .strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if criterion.mode is TravelMode.DRIVING:
        # TRANSIT / WALK / BICYCLE 不接受 routingPreference，传了会 400。
        body["routingPreference"] = "TRAFFIC_AWARE"

    response = await client.post(
        ROUTES_URL,
        json=body,
        headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": _FIELD_MASK},
        timeout=60.0,
    )
    response.raise_for_status()
    elements: list[dict[str, Any]] = response.json()

    quotes: dict[str, TravelQuote] = {}
    for element in elements:
        # ⚠️ Google 的 REST JSON **省略取默认值的字段**：`originIndex` / `destinationIndex`
        # 为 0 时根本不会出现在响应里。写成 `element["originIndex"]` 会 KeyError，
        # 而写成 `.get(...)` 不给默认值则会把第一行错配到别处 —— 后者不报错，只是算错。
        listing_index = int(
            element.get("destinationIndex", 0)
            if criterion.from_destination
            else element.get("originIndex", 0)
        )
        condition = str(element.get("condition", ""))
        if condition != "ROUTE_EXISTS":
            log.warning("%s: 无可用路线（%s）", keys[listing_index], condition)
            continue
        seconds = float(str(element.get("duration", "0s")).rstrip("s"))
        quotes[keys[listing_index]] = TravelQuote(
            minutes=round(seconds / 60, 1),
            distance_km=round(float(element.get("distanceMeters", 0)) / 1000, 2),
        )
    return quotes
