"""数据集里有哪些区域可选。design.md §5.1.1 的配套。

## 为什么需要这个 endpoint

`within_zone` 与 `zone_quality` 的区域名必须与数据集里的 `School_Name`
**逐字一致**，否则查不到 —— 而查不到的表现是判 `UNKNOWN`，和「这所学校没有
数据」长得一模一样。手打一个不存在的名字不会报错，只会让那条准则悄悄失效。

比拼错更根本的问题是：让人手打，等于要求他事先知道有哪些合法值。这个 endpoint
就是那份名单，前端据此做选择而不是听写。

## 为什么不复用 collector 的 ZoneIndex

`ZoneIndex` 在 `bluebower-collector` 里，而那个包依赖 polars、pyproj、
fastexcel —— 为了一个字符串列表把它们拖进 API 镜像不划算。这里要的也不是几何
查询，只是名字，`zipfile` + `json` 就够。

⚠️ 代价是 layer 文件名与字段名在两处各存了一份。改动数据集版本时两边都要动；
真正的判定仍然只走 collector 那一份实现，这里错了只会让候选名单变空，
不会影响任何一条判定的正确性。
"""

from __future__ import annotations

import json
import logging
import zipfile
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..deps import SettingsDep

log = logging.getLogger(__name__)

router = APIRouter(prefix="/zones", tags=["zones"])

LAYERS: dict[str, str] = {
    "vic_school_zone_2026_secondary": "Secondary_Integrated_Year7_2026.geojson",
    "vic_school_zone_2026_primary": "Primary_Integrated_2026.geojson",
}
"""`dataset` → zip 内的 layer 文件名。

与 `bluebower_collector.school_zones.YEAR7_LAYER` 同源（见模块 docstring 的
取舍说明）。准则里的 `dataset` 字段用的就是这里的键。
"""


class ZoneCatalog(BaseModel):
    dataset: str
    boundary_year: str | None
    names: list[str]
    """按字母序，去重。前端拿它做候选，不做校验 —— 校验在判定时天然发生。"""


@lru_cache(maxsize=4)
def _names(archive: str, layer: str) -> tuple[tuple[str, ...], str | None]:
    """解析一次就缓存。zip 是随部署固定的静态资源，不会在进程生命周期内变。"""
    with zipfile.ZipFile(archive) as bundle, bundle.open(layer) as handle:
        data = json.load(handle)

    names: set[str] = set()
    year: str | None = None
    for feature in data.get("features", []):
        props = feature.get("properties") or {}
        name = props.get("School_Name")
        if isinstance(name, str) and name.strip():
            names.add(name.strip())
        year = year or (props.get("Boundary_Year") or None)
    return tuple(sorted(names)), year


@router.get("", response_model=ZoneCatalog)
def list_zones(dataset: str, settings: SettingsDep) -> ZoneCatalog:
    """某个数据集里的全部区域名。

    数据集缺席时返回 404 而不是空列表：空列表会被前端渲染成「这个数据集没有区域」，
    而真实情况是「这份数据没部署到 API 这边」—— 那是运维问题，不是数据事实。

    ⚠️ **刻意是 `def` 而不是 `async def`。** 这里干的是解压 + 解析 GeoJSON，
    是实打实的阻塞活；写成 `async def` 会让它在事件循环里跑，第一次请求
    （lru_cache 未命中）期间整个 API 都卡住。FastAPI 把同步 endpoint 放进线程池，
    正好是这类工作该待的地方。ruff 的 ASYNC240 就是冲这个来的。
    """
    layer = LAYERS.get(dataset)
    if layer is None:
        raise HTTPException(404, f"unknown dataset {dataset!r}; known: {sorted(LAYERS)}")

    archive = Path(settings.school_zones_zip)
    if not archive.exists():
        raise HTTPException(
            503, f"zone dataset is not available on the API host (looked in {archive})"
        )

    try:
        names, year = _names(str(archive), layer)
    except (KeyError, zipfile.BadZipFile, json.JSONDecodeError) as exc:
        # 名单空掉是静默的失败模式，所以这里宁可 500 也不返回空列表
        log.exception("failed to read zone layer %s from %s", layer, archive)
        raise HTTPException(500, f"could not read {layer} from the zone archive") from exc

    return ZoneCatalog(dataset=dataset, boundary_year=year, names=list(names))
