"""采集层。design.md §2 / §3.2。

确定性部分（Domain API 调用、分页、限流、重试）有稳定契约，不需要 agent。
Agentic 部分只有一处：**维州政府季度数据的 schema 自愈**。
"""

from .routing import TravelQuote, fetch_travel_matrix, next_departure
from .school_zones import DATASET_URL_2026, YEAR7_LAYER, Zone, ZoneIndex, download_dataset
from .vic_sales import ParseResult, parse_vpsr
from .vicmap import Parcel, fetch_parcel, find_parcels

__all__ = [
    "DATASET_URL_2026",
    "YEAR7_LAYER",
    "Parcel",
    "ParseResult",
    "TravelQuote",
    "Zone",
    "ZoneIndex",
    "download_dataset",
    "fetch_parcel",
    "fetch_travel_matrix",
    "find_parcels",
    "next_departure",
    "parse_vpsr",
]
