"""Agent 的强制输出 schema。全部经 `client.messages.parse()` 校验。

规则（design.md §4）：agent 之间只传类型化对象，绝不传自由文本。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .criteria import SemanticVerdict
from .rationale import rationale_complaint, score_rationale_complaint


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


class FixtureVerdict(BaseModel):
    """一个 golden fixture 上的验证结果。§3.2 的「跑 golden fixture 验证」。"""

    fixture: str
    passed: bool
    violations: list[str] = Field(default_factory=list)


class SchemaRepairProposal(BaseModel):
    """Acquisition Agent 的 schema 自愈产物。§3.2。

    **这是一个提案，不是一次修复。** 护栏里最重要的一条是「改代码只能开 PR」，
    所以这个契约刻意**不含**任何落地动作：它带着代码文本、验证结果和失败原因
    回到调用方，由人决定要不要把它变成一个 commit。

    `accepted` 为真的条件是全部 fixture 都过 —— 包括那些**本来就过**的旧文件。
    只修新格式而把旧格式改坏，在指标上看不出来（旧文件已经不会再解析一遍了），
    只有 golden 集能拦住，所以「通过」的定义必须是全过而不是「失败的那个过了」。
    """

    source: str
    """哪个数据源的解析逻辑，如 `vpsr`。"""
    accepted: bool
    strategy_code: str = ""
    """模型提交的替换实现。`accepted` 为假时可能是最后一次未通过的尝试，也可能为空。"""
    summary: str = ""
    """模型自述改了什么、为什么。给 PR 描述用，不参与判定。"""
    verification: list[FixtureVerdict] = Field(default_factory=list)
    tool_calls: int = 0
    """用掉的工具调用次数。护栏上限见 `bluebower_collector.repair.MAX_TOOL_CALLS`。"""
    failure: str | None = None
    """没拿到可用补丁的原因：模型没提交、验证不过、超时、工具预算耗尽。"""


class HistoricalComparison(BaseModel):
    """§5.3 个人可比。来自 pgvector 检索你的历史反馈，不是同批候选。"""

    listing_id: str
    address: str
    relation: Literal["similar_to_liked", "similar_to_skipped"]
    price_delta: int | None = None
    """「与你跳过的那套几乎相同，但便宜 $50k」—— 这半句是算术，不是相似度。"""
    similarity: float
    note: str


class ValuationJudgement(BaseModel):
    """Valuation 在**准则化打分**下的模型输出。§3.4 / §5。

    **刻意不含 `fit_score`。** 它由 `aggregate_fit` 从准则判定算出，模型不该
    输出一个会被丢弃的数字：字段留在 schema 里，模型就会花 token 去算它，
    而 prompt 里「你给分」与「分数由代码算」两套说法并存只会让判定漂移。

    `value_score` 仍归模型 —— 那是对「这个价格相对市场证据合不合理」的判断，
    没有准则可以分解，也没有确定性数据能算出来。两个分数的来源不同，
    正好对应它们本来就正交（§5.1）。
    """

    semantic_verdicts: list[SemanticVerdict] = Field(default_factory=list)
    """每条 `semantic` 准则一个判定。缺项由代码补成 `UNKNOWN` ——
    模型漏答不该让那条准则凭空消失（消失与判不了对归一化分母的影响不同）。"""

    fit_rationale: str
    """解释准则判定合起来意味着什么。**不要复述分数** —— 分数是算出来的。"""

    value_score: float = Field(ge=0, le=100)
    value_rationale: str
    red_flags: list[str] = Field(default_factory=list)

    needs_more_research: str | None = None
    confidence: Literal["high", "medium", "low"] = "high"

    @model_validator(mode="after")
    def _rationales_say_something(self) -> ValuationJudgement:
        """**这是唯一在管「格式对、内容废」的一层。** 见 `rationale` 模块。

        ⚠️ 不写成 `Field(min_length=...)`，理由有两条：

          · 判据本身表达不了 —— 占位词黑名单、以及「极端分要求更长的理由」
            都不是一个长度常量
          · 就算写了也**不会被强制执行**。SDK 的 `transform_schema` 把长度与
            数值约束降级成 description 里的一句提示（`{minLength: 40}`），
            实测过；API 的 grammar 不认它。真正拦下违规输出的仍然是本地这次
            校验，那不如让它给出一句能发回给模型的具体投诉。

        `InstrumentedAnthropic.parse` 捕获这里抛出的 `ValidationError`，把投诉
        连同违规原文发回去重试 —— 校验只有配上那个重试才是修复。

        两条理由用不同的门槛：`value_score` 有分数可以参照，极端分要求更具体的
        解释；`fit_rationale` 对应的分数是代码算的，模型手里没有它，只能按
        普通门槛查。
        """
        complaints = [
            rationale_complaint("fit_rationale", self.fit_rationale),
            score_rationale_complaint("value_rationale", self.value_rationale, self.value_score),
        ]
        failed = [c for c in complaints if c is not None]
        if failed:
            raise ValueError(" ".join(failed))
        return self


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
