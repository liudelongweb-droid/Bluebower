"""Vicmap Property —— 坐标 → 地块 → 土地面积。design.md §2。

**为什么值得单独接一个数据源**：REA 的 `propertySizes.land` 经常是 null（实测 6 条
主房源里缺 1 条），而土地面积是 `land` 准则的输入，权重仅次于通勤。缺了它，该房源
在这条准则上只能记「无法确定」。

**为什么是查表而不是让 agent 去搜**：地块面积是登记事实，不是需要推理的结论。
实测拿同一个地址去搜索引擎，返回的是同一条街上**另一个门牌号**的面积 —— 数量级
对、格式对、不会报错，正是最难发现的那种错。确定性数据就该走确定性通道
（CLAUDE.md：Numeric work stays in code）。

数据源：Vicmap Property，Victorian Government，**CC BY 4.0**，
`https://opendata.maps.vic.gov.au/geoserver/wfs`，匿名可访问、无需 API key。
同一个 WFS 上还有 `plan_overlay`（heritage / flood / bushfire 叠加层），
将来可以用**完全相同的点查**拿到 —— 那些才是真正可核查的 red flag。

⚠️ 学区边界**不在**这个 WFS 上，是 education.vic.gov.au 的 ZIP（EPSG:3111），
需要另一条路径。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx
from pyproj import Transformer

log = logging.getLogger(__name__)

WFS_URL = "https://opendata.maps.vic.gov.au/geoserver/wfs"
PARCEL_LAYER = "open-data-platform:v_parcel_mp"

_TO_MGA55 = Transformer.from_crs("EPSG:4326", "EPSG:28355", always_xy=True)
"""GDA94 → MGA zone 55（墨尔本）。

`always_xy=True` 强制两端都用 (x, y) = (经度, 纬度) 顺序 —— pyproj 默认会遵循
EPSG 官方轴序，对 4326 就是纬度在前。这个开关和下面 CQL 的轴序陷阱是同一类问题，
只是这里能一次性关掉。
"""


@dataclass(slots=True, frozen=True)
class Parcel:
    """一个地块。`area_sqm` 由多边形反算 —— Vicmap 的属性里**没有**面积字段。"""

    spi: str
    """Standard Parcel Identifier，如 `1\\PS724341`。地块的稳定标识。"""
    area_sqm: int
    lga_code: str | None
    """地方政府区代码。57 Relowe → 372 = Whitehorse。"""


def _ring_area(ring: list[list[float]]) -> float:
    """投影平面上的鞋带公式。GeoJSON 环首尾点重合，取模索引天然处理。"""
    pts = [_TO_MGA55.transform(lon, lat) for lon, lat in ring]
    total = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2


def polygon_area_sqm(geom: dict[str, Any]) -> float:
    """外环减内环。地块偶有洞（被内部道路或他人地块贯穿）。"""
    raw = geom["coordinates"]
    polys = raw if geom["type"] == "MultiPolygon" else [raw]
    return sum(_ring_area(p[0]) - sum(_ring_area(h) for h in p[1:]) for p in polys)


async def fetch_parcel(
    client: httpx.AsyncClient, latitude: float, longitude: float
) -> Parcel | None:
    """点在多边形内的判定交给服务端。

    ⚠️ **CQL 过滤器里是 `POINT(纬度 经度)`，与返回的 GeoJSON 相反。**

    WFS 2.0 按 EPSG:4326 的官方轴序（纬度在前）解释过滤器，而 GeoJSON 规范强制
    经度在前 —— 同一次请求里两种顺序并存。写反了**不抛异常、不返回错误码**，
    只是返回空 FeatureCollection，与「这个坐标确实没有地块」完全无法区分。
    实测就是这样：六条房源全部静默返回空，看起来像数据源没有覆盖。

    `find_parcels` 里的哨兵检查是针对这个失败模式的第二道防线。

    用点查而不是 bbox：bbox 会带回一圈邻居地块，再由本地挑一个 —— 那等于把
    「哪个才是这套房子的地块」这个判断从服务端搬到本地，还得自己实现点在多边形内。
    """
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeName": PARCEL_LAYER,
        "outputFormat": "application/json",
        "CQL_FILTER": f"INTERSECTS(geom, POINT({latitude} {longitude}))",
    }
    response = await client.get(WFS_URL, params=params, timeout=60.0)
    response.raise_for_status()
    # 显式标注：`.json()` 返回 Any，不标的话下面 sort 的 lambda 参数类型未知，
    # strict 模式会把它记成 error 而非 warning（reportUnknownLambdaType）。
    features: list[dict[str, Any]] = response.json().get("features") or []
    if not features:
        return None

    if len(features) > 1:
        # 一个点落进多个地块通常意味着重叠的历史地块（细分前后并存）。
        # 取面积最小的：细分后的现势地块才是这套房子实际占有的那块。
        features.sort(key=lambda f: polygon_area_sqm(f["geometry"]))
        log.debug("坐标 (%s, %s) 命中 %d 个地块，取最小者", latitude, longitude, len(features))

    feature = features[0]
    props = feature["properties"]
    return Parcel(
        spi=str(props.get("parcel_spi") or ""),
        area_sqm=round(polygon_area_sqm(feature["geometry"])),
        lga_code=props.get("parcel_lga_code"),
    )


async def find_parcels(
    client: httpx.AsyncClient, points: dict[str, tuple[float, float]]
) -> dict[str, Parcel]:
    """批量查询。key 是调用方的房源标识，只对有坐标的房源调用。

    **哨兵**：全部落空几乎不可能是真相 —— 维州所有已登记土地都有地块，而房源坐标
    来自 REA 自己的 geocode。真出现全空，压倒性的可能是轴序写反或图层改名，
    此时静默返回空字典会让上游把「查询坏了」误当成「这批房源都没有地块数据」。
    这与 `vic_sales` 里那个 suburb 行数区间检查是同一个思路：对**结果的形状**
    做合理性判断，而不只是对单条记录做校验。
    """
    found: dict[str, Parcel] = {}
    for key, (latitude, longitude) in points.items():
        try:
            if parcel := await fetch_parcel(client, latitude, longitude):
                found[key] = parcel
        except httpx.HTTPError:
            log.warning("%s: Vicmap 查询失败", key, exc_info=True)

    if points and not found:
        raise RuntimeError(
            f"Vicmap 对 {len(points)} 个坐标全部返回空 —— 几乎必然是 CQL 轴序写反或"
            f"图层 {PARCEL_LAYER} 已改名，而不是这些地址真的没有地块。"
        )
    return found
