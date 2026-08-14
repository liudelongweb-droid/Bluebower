"""采集层。design.md §2 / §3.2。

确定性部分（Domain API 调用、分页、限流、重试）有稳定契约，不需要 agent。
Agentic 部分只有一处：**维州政府季度数据的 schema 自愈**。
"""

from .vic_sales import ParseResult, parse_vpsr
from .vicmap import Parcel, fetch_parcel, find_parcels

__all__ = ["Parcel", "ParseResult", "fetch_parcel", "find_parcels", "parse_vpsr"]
