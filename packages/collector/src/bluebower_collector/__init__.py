"""采集层。design.md §2 / §3.2。

确定性部分（Domain API 调用、分页、限流、重试）有稳定契约，不需要 agent。
Agentic 部分只有一处：**维州政府季度数据的 schema 自愈**（repair.py）。
"""

from .geocode import geocode_addresses, geocode_one
from .golden import DRIFT_SAMPLE_NAME, GOLDEN_NAMES, GoldenGrid, golden_set, load_golden
from .normalize import (
    PLAUSIBLE,
    FillOutcome,
    apply_fills,
    fill_gaps,
    missing_fields,
    source_text_of,
)
from .rea_payload import (
    ParsedPage,
    PayloadError,
    description_from,
    extract_blob,
    listing_from_node,
    parse_page,
    parse_payload,
    parse_search_results,
    unwrap,
)
from .repair import (
    MAX_TOOL_CALLS,
    DriftSample,
    all_passed,
    drift_sample,
    repair_vpsr,
    sample_from_file,
    sample_from_grid,
    verify_candidate,
)
from .routing import TravelQuote, fetch_travel_matrix, next_departure
from .sandbox import CandidateRun, StrategyOutcome, run_candidate
from .school_zones import DATASET_URL_2026, YEAR7_LAYER, Zone, ZoneIndex, download_dataset
from .vic_sales import (
    DEFAULT_STRATEGY,
    Grid,
    ParseResult,
    ParseStrategy,
    parse_grid,
    parse_vpsr,
    read_grid,
)
from .vicmap import (
    NearbyStation,
    Parcel,
    PlanningRecord,
    fetch_nearby_stations,
    fetch_parcel,
    fetch_planning,
    find_parcels,
)

__all__ = [
    "DATASET_URL_2026",
    "DEFAULT_STRATEGY",
    "DRIFT_SAMPLE_NAME",
    "GOLDEN_NAMES",
    "MAX_TOOL_CALLS",
    "PLAUSIBLE",
    "YEAR7_LAYER",
    "CandidateRun",
    "DriftSample",
    "FillOutcome",
    "GoldenGrid",
    "Grid",
    "NearbyStation",
    "Parcel",
    "ParseResult",
    "ParseStrategy",
    "ParsedPage",
    "PayloadError",
    "PlanningRecord",
    "StrategyOutcome",
    "TravelQuote",
    "Zone",
    "ZoneIndex",
    "all_passed",
    "apply_fills",
    "description_from",
    "download_dataset",
    "drift_sample",
    "extract_blob",
    "fetch_nearby_stations",
    "fetch_parcel",
    "fetch_planning",
    "fetch_travel_matrix",
    "fill_gaps",
    "find_parcels",
    "geocode_addresses",
    "geocode_one",
    "golden_set",
    "listing_from_node",
    "load_golden",
    "missing_fields",
    "next_departure",
    "parse_grid",
    "parse_page",
    "parse_payload",
    "parse_search_results",
    "parse_vpsr",
    "read_grid",
    "repair_vpsr",
    "run_candidate",
    "sample_from_file",
    "sample_from_grid",
    "source_text_of",
    "unwrap",
    "verify_candidate",
]
