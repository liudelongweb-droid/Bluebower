"""Agent 的强制输出 schema。全部经 `client.messages.parse()` 校验。

规则（design.md §4）：agent 之间只传类型化对象，绝不传自由文本。
"""

from typing import Literal

from pydantic import BaseModel, Field


class TriageDecision(BaseModel):
    """Triage 分类器 → Orchestrator。§3.1.1。

    **这是一次结构化分类调用，不是 agent**：无工具、无循环、无模型自主控制流。
    模型 claude-haiku-4-5（不支持 effort 参数）。
    """

    needs_research: bool
    reason: str
    focus_areas: list[str] = Field(default_factory=list)

    # 以下两个字段是本次调用的副产品（它本来就在读描述原文），
    # 供 §5.6 embedding、前端标签展示、red flag 捕捉三处复用。边际成本≈0。
    feature_tags: list[str] = Field(default_factory=list)
    """中性特征标签，剥掉营销词。如 ["period features", "north facing", "main road frontage"]。"""
    neutral_summary: str = ""
    """一到两句中性描述。与 feature_tags 拼接后送去 embedding。"""


class Finding(BaseModel):
    claim: str
    source: str
    """URL 或工具名。trajectory eval 要能核对证据来源。"""
    confidence: Literal["high", "medium", "low"]


class ResearchReport(BaseModel):
    """Research → Valuation。§3.3。

    深度由信号冲突程度决定 —— 这是它区别于「固定 enrichment 步骤」的关键。
    终止条件是**真正的模型自主终止**：模型判断已能解释 divergence 时结束。
    """

    listing_id: str
    findings: list[Finding] = Field(default_factory=list)
    premium_attribution: list[str] = Field(default_factory=list)
    """溢价的可能解释。"""
    red_flags: list[str] = Field(default_factory=list)
    confidence: Literal["high", "medium", "low"]
    unresolved_questions: list[str] = Field(default_factory=list)

    degraded: bool = False
    """墙钟超时/工具上限触发降级 → 候选转 SCORED_DEGRADED（§3.1.2）。"""


class HistoricalComparison(BaseModel):
    """§5.3 个人可比。来自 pgvector 检索你的历史反馈，不是同批候选。"""

    listing_id: str
    address: str
    relation: Literal["similar_to_liked", "similar_to_skipped"]
    price_delta: int | None = None
    """「与你跳过的那套几乎相同，但便宜 $50k」—— 这半句是算术，不是相似度。"""
    similarity: float
    note: str


class ValuationResult(BaseModel):
    """Valuation → Orchestrator。§3.4。

    **两个分数正交，不能合并成一个 score**（§5.1）：一套房可以「很划算但户型一般」，
    也可以「完美符合但挂高了」。这是两种不同的通知。
    """

    listing_id: str
    fit_score: float = Field(ge=0, le=100)
    """多符合偏好（户型、区域、通勤、negative constraints）。"""
    value_score: float = Field(ge=0, le=100)
    """价格相对市场证据有多划算。"""
    fit_rationale: str
    value_rationale: str
    red_flags: list[str] = Field(default_factory=list)
    comparisons: list[HistoricalComparison] = Field(default_factory=list)

    needs_more_research: str | None = None
    """§3.4 回调 Research 的请求。**每个候选最多一轮** —— 否则
    「拿到调研仍不确定 → 再要一次」会成环。第二次仍不确定则以当前证据评分并标低置信度。"""
    confidence: Literal["high", "medium", "low"] = "high"
