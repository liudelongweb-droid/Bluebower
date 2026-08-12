"""BlueBower 契约层 —— 一处定义，三处复用。

  agent 间契约  →  本包（纯 Pydantic）
  REST schema   →  本包（FastAPI response_model 直接吃）
  前端 TS 类型   →  openapi-typescript 从 FastAPI 的 OpenAPI schema 生成

**DB schema 刻意不在此列**（packages/memory 的 SQLAlchemy 模型另有一套 + 显式转换）。
理由：契约与存储的演进节奏不同 —— 给 ResearchReport 加个字段不该产生一次数据库迁移；
而历史快照拆表、索引、pgvector 列、CHECK 约束在 agent 契约里没有位置。
"""

from .agents import (
    Finding,
    HistoricalComparison,
    ResearchReport,
    TriageDecision,
    ValuationResult,
)
from .listing import (
    ListingChange,
    ListingStatus,
    MarketBaseline,
    MarketContext,
    NormalizedListing,
    PropertyType,
)
from .notification import Feedback, NotificationState, NotifyReason, WatchlistEntry
from .preferences import UserPreference, ValuationRubric
from .signals import (
    DivergenceSignal,
    Lane,
    ReusePlan,
    StaleCandidate,
    StaleReason,
    TerminalState,
    TrendDirection,
)
from .state import (
    CandidateInput,
    CandidateState,
    require,
    require_divergence,
    require_result,
    require_triage,
)

__all__ = [
    "CandidateInput",
    "CandidateState",
    "DivergenceSignal",
    "Feedback",
    "Finding",
    "HistoricalComparison",
    "Lane",
    "ListingChange",
    "ListingStatus",
    "MarketBaseline",
    "MarketContext",
    "NormalizedListing",
    "NotificationState",
    "NotifyReason",
    "PropertyType",
    "ResearchReport",
    "ReusePlan",
    "StaleCandidate",
    "StaleReason",
    "TerminalState",
    "TrendDirection",
    "TriageDecision",
    "UserPreference",
    "ValuationResult",
    "ValuationRubric",
    "WatchlistEntry",
    "require",
    "require_divergence",
    "require_result",
    "require_triage",
]
