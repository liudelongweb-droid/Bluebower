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


class FieldFill(BaseModel):
    """Acquisition 归一化补的一个字段。§3.2。

    **`quote` 不是装饰，是判据。** 调用方会检查这句话是否**逐字出现**在源文本里，
    对不上就整条丢掉（`apply_fills`）。没有这一条，一个「从描述里读出土地面积」的
    agent 与一个「猜一个合理的土地面积」的 agent 在输出上完全一样。
    """

    field: Literal["asking_price", "beds", "baths", "carspaces", "land_size_sqm"]
    """⚠️ **`property_type` 不在其中。** 它在契约里有默认值（house），也就是说它
    永远「已经有值」，而补空的第一条守卫就是不覆盖已有值 —— 放进来只会得到一个
    每次都被拒的选项，而模型会反复花 token 去填它。"""
    value: str
    """原文里的写法，如 `"492"` / `"$1,470,000"`。**类型转换与范围校验归代码** ——
    模型只负责指出「这个数字在文本的哪里」。"""
    quote: str
    """支撑这个取值的原文片段，逐字照抄。"""
    confidence: Literal["high", "medium", "low"]


class ListingGapFill(BaseModel):
    """结构化解析漏掉的字段，从自由文本里补齐。§3.2 的归一化部分。

    **只补空缺，不覆盖。** 结构化字段来自页面的 JSON，比散文可靠；让模型有权改写
    它们，等于用最不可靠的来源覆盖最可靠的来源。
    """

    fills: list[FieldFill] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)
    """文本里确实没有依据的字段。**留空比编一个数字有用得多** ——
    `land_size_sqm` 缺失会让 land 准则判 UNKNOWN 并退出加权分母（那是对的），
    而一个编出来的 500 会安静地进到分数里。"""


class ConstraintBreach(BaseModel):
    """调研查出的事实违反了用户写下的某一条硬约束。§3.1.2 / §5.1.2。

    **两个字段都会被代码核对，模型说了不算：**

      `constraint`  必须逐字是用户 `negative_constraints` 里的某一条 —— 模型不能
                    发明一条约束，再宣布它被违反了。
      `evidence`    必须逐字出现在调研报告里 —— 这是「查出来的」与「推测的」之间
                    唯一的区别，而两者的输出长得一模一样。
    """

    constraint: str
    evidence: str
    """调研报告里证明它被违反的那句话，逐字照抄。"""


class ConstraintCheck(BaseModel):
    """调研之后的复核：查出来的事实里，有没有踩到用户明说的红线。

    **空列表是最常见也最正常的结果。** 这一步存在的意义不是「找茬」，而是让
    「查出来不合格」有一条出路 —— 在此之前，一套被证实临主干道的房子照样会走完
    最贵的 Valuation，然后带着一个略低的分数出现在看板上。
    """

    breaches: list[ConstraintBreach] = Field(default_factory=list)
    note: str | None = None
    """没有违反、但读的人应当知道的事。不影响路由。"""


class MetricDelta(BaseModel):
    """两次 eval 之间某个指标的变化。**代码算，模型只解释**。"""

    name: str
    before: float
    after: float
    delta: float
    regressed: bool


class QualityReview(BaseModel):
    """Quality Agent 的诊断。§3.5。

    **护栏：只能提议，不能改 prompt。** 一个能自动改评分 prompt 的 agent，
    在指标因为 golden set 太小而抖动时，会把 prompt 改成拟合那几条噪音。
    """

    verdict: Literal["regression", "improvement", "noise", "insufficient_data"]
    diagnosis: str
    suspected_cause: Literal[
        "prompt",
        "criteria",
        "preference_drift",
        "data_source",
        "golden_set_too_small",
        "unknown",
    ]
    proposed_change: str | None = None
    """建议怎么改。**英文** —— 它会变成 PR 描述，而且多半是一段 prompt 文本。"""
    evidence: list[str] = Field(default_factory=list)
    """具体到哪套房源、哪条准则、哪个指标动了多少。"""
    confidence: Literal["high", "medium", "low"] = "medium"

    @model_validator(mode="after")
    def _no_fix_without_a_diagnosis(self) -> QualityReview:
        """数据不够时**不准提改法**。

        这是这个契约唯一强制的一条：样本不足时提出的「改法」是对噪音的拟合，
        而它读起来与一条真正的洞察一模一样 —— 到了 PR 描述里就再也分不出来了。
        """
        if self.verdict == "insufficient_data" and self.proposed_change:
            raise ValueError(
                "verdict=insufficient_data must not carry proposed_change — "
                "say what data would settle it instead"
            )
        if self.verdict == "regression" and not self.evidence:
            raise ValueError("a regression verdict needs evidence: which metric, which listings")
        return self


class CostFinding(BaseModel):
    """一处浪费。`node` 必须是调用方给出的 span 名之一 —— 由代码核对。"""

    node: str
    observation: str
    evidence: str
    """引用给它的那份聚合里的数字。**模型不做算术**（CLAUDE.md）。"""


class RoutingProposal(BaseModel):
    """一条降本建议。§3.6：可调杠杆是模型选择、effort、缓存命中、工具上限。"""

    node: str
    lever: Literal["model", "effort", "caching", "tool_limit", "prompt_size"]
    change: str
    expected_saving_pct: float = Field(ge=0, le=100)
    quality_risk: str
    """会掉什么。**不允许留空** —— 一条没有代价的降本建议要么是假的，
    要么说明它本来就该是默认值。"""
    verification: str
    """怎么验证质量没掉。§3.6 的例子形如「precision@10 从 0.71 → 0.69，成本降 40%」——
    没有这一半，「省 40%」只是一句广告。"""


class CostReview(BaseModel):
    """Cost Agent 的产出。§3.6。**只提议，不应用** —— 应用是路由表的一次 PR。"""

    findings: list[CostFinding] = Field(default_factory=list)
    proposals: list[RoutingProposal] = Field(default_factory=list)
    note: str | None = None
    """样本太少、或看不出可省之处时说清楚。空建议列表是合法结果。"""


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
