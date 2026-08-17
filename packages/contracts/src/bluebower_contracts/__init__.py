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
    FixtureVerdict,
    HistoricalComparison,
    ResearchReport,
    SchemaRepairProposal,
    TriageDecision,
    ValuationJudgement,
    ValuationResult,
)
from .criteria import (
    JUDGE_BY_KIND,
    NEEDS_COORDINATES,
    NEEDS_ZONE_LOOKUP,
    Criterion,
    CriterionAssessment,
    CriterionKind,
    CriterionProposal,
    CriterionSet,
    FitScore,
    Judge,
    ProximityCriterion,
    SemanticCriterion,
    SemanticVerdict,
    ThresholdCriterion,
    TravelMode,
    Verdict,
    WeightSource,
    WithinZoneCriterion,
    ZoneQualityCriterion,
    aggregate_fit,
)
from .evaluation import (
    FIT_MAX,
    FIT_MIN,
    FIT_RELEVANT,
    LabelState,
    ListingLabel,
    ValueState,
    value_state,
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
from .rationale import (
    EXTREME_RATIONALE_CHARS,
    MIN_EVIDENCE_CHARS,
    MIN_RATIONALE_CHARS,
    rationale_complaint,
    score_rationale_complaint,
)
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
from .weights import rank_order_centroid, rank_rationale, weights_from_ranking

__all__ = [
    "EXTREME_RATIONALE_CHARS",
    "FIT_MAX",
    "FIT_MIN",
    "FIT_RELEVANT",
    "JUDGE_BY_KIND",
    "MIN_EVIDENCE_CHARS",
    "MIN_RATIONALE_CHARS",
    "NEEDS_COORDINATES",
    "NEEDS_ZONE_LOOKUP",
    "CandidateInput",
    "CandidateState",
    "Criterion",
    "CriterionAssessment",
    "CriterionKind",
    "CriterionProposal",
    "CriterionSet",
    "DivergenceSignal",
    "Feedback",
    "Finding",
    "FitScore",
    "FixtureVerdict",
    "HistoricalComparison",
    "Judge",
    "LabelState",
    "Lane",
    "ListingChange",
    "ListingLabel",
    "ListingStatus",
    "MarketBaseline",
    "MarketContext",
    "NormalizedListing",
    "NotificationState",
    "NotifyReason",
    "PropertyType",
    "ProximityCriterion",
    "ResearchReport",
    "ReusePlan",
    "SchemaRepairProposal",
    "SemanticCriterion",
    "SemanticVerdict",
    "StaleCandidate",
    "StaleReason",
    "TerminalState",
    "ThresholdCriterion",
    "TravelMode",
    "TrendDirection",
    "TriageDecision",
    "UserPreference",
    "ValuationJudgement",
    "ValuationResult",
    "ValuationRubric",
    "ValueState",
    "Verdict",
    "WatchlistEntry",
    "WeightSource",
    "WithinZoneCriterion",
    "ZoneQualityCriterion",
    "aggregate_fit",
    "rank_order_centroid",
    "rank_rationale",
    "rationale_complaint",
    "require",
    "require_divergence",
    "require_result",
    "require_triage",
    "score_rationale_complaint",
    "value_state",
    "weights_from_ranking",
]
