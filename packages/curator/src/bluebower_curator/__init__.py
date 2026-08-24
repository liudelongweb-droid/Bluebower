"""筛选层 —— 挑剔的那部分。design.md §3。

divergence  A+B 阶段，确定性代码，零模型调用
triage      结构化分类调用（不是 agent）
induction   反馈理由 -> 主题。一次结构化调用，产物只是提案
research    真正的 agent —— 深度可变，终止条件归模型
valuation   C 阶段，强制 JSON schema，可回调 research
persist     唯一提交点
"""

from .constraints import accepted_breaches, breach_detail, check_constraints, report_text
from .divergence import compute_divergence, divergence_node, passes_hard_filter
from .evaluate import (
    MODEL_JUDGED_KINDS,
    DerivedFacts,
    evaluate_criterion,
    evaluate_deterministic,
    evaluate_proximity,
    evaluate_threshold,
    evaluate_within_zone,
    evaluate_zone_quality,
)
from .induction import induce_themes, insufficient_feedback, verified
from .persist import persist_node
from .quality import MIN_SAMPLE, ReviewInput, insufficient, metric_deltas, review_quality
from .research import research_node
from .tools import build_research_tools
from .triage import triage_node
from .valuation import valuation_node

__all__ = [
    "MIN_SAMPLE",
    "MODEL_JUDGED_KINDS",
    "DerivedFacts",
    "ReviewInput",
    "accepted_breaches",
    "breach_detail",
    "build_research_tools",
    "check_constraints",
    "compute_divergence",
    "divergence_node",
    "evaluate_criterion",
    "evaluate_deterministic",
    "evaluate_proximity",
    "evaluate_threshold",
    "evaluate_within_zone",
    "evaluate_zone_quality",
    "induce_themes",
    "insufficient",
    "insufficient_feedback",
    "metric_deltas",
    "passes_hard_filter",
    "persist_node",
    "report_text",
    "research_node",
    "review_quality",
    "triage_node",
    "valuation_node",
    "verified",
]
