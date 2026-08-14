"""维州公立学校学区 —— 坐标 → 学区。design.md §2。

数据源：Victorian Government School Zones，Department of Education，**CC BY 4.0**。
一个 ZIP 里含小学与中学各年级的图层，`data.vic.gov.au` 上按年度发布。

⚠️ **发布方明确声明这些学区是为家长的入学决策设计，不适用于房产购买等用途。**
CC BY 4.0 在法律上不限制用途，但这条限制有实际道理：边界逐年重划，而买房是十年
尺度的决定，用某一学年的边界推断未来的入学资格并不可靠。所以 `Zone.boundary_year`
必须一路带到 evidence 与 UI 上，不能在中途被抹掉。

## 两个与文档不符、但实测为准的事实

**GeoJSON 是 CRS84（经纬度），不是 EPSG:3111。** 数据集页面写的 GDA94 VicGrid
是 shapefile / TAB 那几种格式的坐标系；GeoJSON 导出已经转成了经纬度
（`urn:ogc:def:crs:OGC:1.3:CRS84`）。照文档去做投影转换会把坐标搬到南极洲附近，
而点在多边形内的判定只会安静地全部返回「不在任何学区内」。

**ZIP 里同时有 GeoJSON 与 MapInfo（.dat/.map/.tab）。** 只解 GeoJSON 就够，
省掉 shapefile 读取库这一整条依赖。
"""

from __future__ import annotations

import json
import logging
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)

DATASET_URL_2026 = (
    "https://www.education.vic.gov.au/Documents/about/research/datavic/"
    "dv418_DataVic_School_Zones_2026_MAR26.zip"
)
"""URL 里带着发布月份，年度更新时会变 —— 所以它是参数而不是硬编码常量。"""

YEAR7_LAYER = "Secondary_Integrated_Year7_2026.geojson"
"""中学入学年级。买房时关心的是「孩子能进哪所中学」，那由 Year 7 的边界决定。"""


@dataclass(slots=True, frozen=True)
class Zone:
    school_name: str
    year_level: str
    boundary_year: str
    """⚠️ 必须一路带到 evidence —— 见模块 docstring 的免责声明。"""


def download_dataset(destination: Path, url: str = DATASET_URL_2026) -> Path:
    """下载 ZIP 到本地缓存。**已存在就不重下** —— 年度数据没有增量更新的概念。

    另存的 REA 页面不能进 git，这份也不该：11MB 的第三方数据放进版本库既拖慢
    clone 又毫无收益，它随时可以从官方地址重新取得。
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        return destination
    log.info("下载学区数据 %s", url)
    with httpx.stream("GET", url, follow_redirects=True, timeout=180.0) as response:
        response.raise_for_status()
        with destination.open("wb") as handle:
            for chunk in response.iter_bytes():
                handle.write(chunk)
    return destination


def _bbox(coordinates: Any) -> tuple[float, float, float, float]:
    """多边形的经纬度包围盒。**这是性能的关键**：全州 326 个中学学区，逐个跑射线法
    要遍历数十万个顶点；先比四个数能挡掉 99% 的候选。"""
    xs: list[float] = []
    ys: list[float] = []
    stack: list[Any] = [coordinates]
    while stack:
        node = stack.pop()
        if node and isinstance(node[0], (int, float)):
            xs.append(float(node[0]))
            ys.append(float(node[1]))
        else:
            stack.extend(node)
    return min(xs), min(ys), max(xs), max(ys)


def _point_in_ring(lon: float, lat: float, ring: list[list[float]]) -> bool:
    """射线法。GeoJSON 的环是闭合的（末点 == 首点），所以只需遍历到 n-1。"""
    inside = False
    for index in range(len(ring) - 1):
        x1, y1 = ring[index][0], ring[index][1]
        x2, y2 = ring[index + 1][0], ring[index + 1][1]
        if (y1 > lat) != (y2 > lat):
            crossing = (x2 - x1) * (lat - y1) / (y2 - y1) + x1
            if lon < crossing:
                inside = not inside
    return inside


def _point_in_geometry(lon: float, lat: float, geometry: dict[str, Any]) -> bool:
    """外环命中且不落在任何内环（洞）里。学区被另一个学区整块挖空是真实存在的形状。"""
    raw = geometry["coordinates"]
    polygons = raw if geometry["type"] == "MultiPolygon" else [raw]
    for polygon in polygons:
        if _point_in_ring(lon, lat, polygon[0]) and not any(
            _point_in_ring(lon, lat, hole) for hole in polygon[1:]
        ):
            return True
    return False


class ZoneIndex:
    """一个学区图层的点查索引。

    整层读进内存 —— Year 7 图层解压后约 2.3MB / 326 个多边形，相对于避免引入
    PostGIS 或空间数据库而言，这个代价可以忽略。
    """

    def __init__(self, features: list[dict[str, Any]]) -> None:
        self._entries = [
            (_bbox(f["geometry"]["coordinates"]), f["geometry"], f["properties"]) for f in features
        ]

    @classmethod
    def from_zip(cls, archive: Path, layer: str = YEAR7_LAYER) -> ZoneIndex:
        with zipfile.ZipFile(archive) as bundle:
            with bundle.open(layer) as handle:
                data = json.load(handle)
        return cls(data["features"])

    def __len__(self) -> int:
        return len(self._entries)

    def lookup(self, latitude: float, longitude: float) -> list[Zone]:
        """落在哪些学区里。

        返回列表而非单值：边界在极少数位置重叠，而**静默取第一个**会让「这个地址
        同时属于两个学区」这件事永远不被发现。调用方按需处理。
        """
        found: list[Zone] = []
        for (min_x, min_y, max_x, max_y), geometry, properties in self._entries:
            if not (min_x <= longitude <= max_x and min_y <= latitude <= max_y):
                continue
            if _point_in_geometry(longitude, latitude, geometry):
                found.append(
                    Zone(
                        school_name=str(properties.get("School_Name") or ""),
                        year_level=str(properties.get("Year_Level") or ""),
                        boundary_year=str(properties.get("Boundary_Year") or ""),
                    )
                )
        return found
