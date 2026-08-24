"""用户自定义准则 —— fit 打分的可审计地基。design.md §5 / §5.1.1。

**为什么把偏好从「一组固定字段 + 一句自由文本」改成一组准则**：

`UserPreference.weights` 现在是 `{"commute": 0.3, "land": 0.25, ...}` 这样一组
凭空写下的数字，而 `negative_constraints` 是一串自由文本，全部丢给模型解释。
两者都无法回答「这个 0.3 是怎么来的」和「这条到底判没判」。

准则化之后，每条准则都带三样东西：**谁来判**（代码 / 模型 / 判不了）、
**判出什么**（三值，见 `Verdict`）、**权重从哪来**（`WeightSource`）。
fit_score 于是从「模型给的一个数」变成「一组可复算的判定的加权和」，
这与 CLAUDE.md 的「Numeric work stays in code; models explain the numbers,
they do not compute them」是同一条线。

---

## 语言

⚠️ **`label`、`evidence`、`SemanticCriterion.description`、`rejection_reason`
全部是英文。** 它们会被插进 Valuation 的 prompt，或出现在模型生成的
`fit_rationale` 里 —— 按 CLAUDE.md 的语言规则，这些是 prompt 文本而非源码注释。
用户在自由输入框里写中文是允许的，解构时由模型翻译成英文再落进 `label`。

## 本模块只定义契约，不改 `UserPreference`

准则要真正接管打分，得动 `passes_hard_filter`、Valuation 的 prompt 拼装、
以及 §13 的稳定缓存前缀（准则内容进前缀，一改就全量失效）。那是独立的一步。
先把形状定死，避免后面每接一处就返工。
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from ._schema import SERIALIZED_DEFAULTS_REQUIRED
from .rationale import MIN_EVIDENCE_CHARS, rationale_complaint


class CriterionKind(StrEnum):
    """准则类型 —— **它同时决定了谁来判和前端出什么控件**。

    这是类型系统最实际的回报：用户不需要理解「类型」这个概念，他只是在填一个
    长得合理的表单（地图选点、时长滑杆、数值框），而后端据此知道该走代码还是模型。
    """

    THRESHOLD = "threshold"
    """数值阈值。代码判。前端：字段下拉 + 数值框。"""
    PROXIMITY = "proximity"
    """到某个地点的旅行时间。代码判（路由 API）。前端：地图选点 + 交通方式 + 时刻。"""
    WITHIN_ZONE = "within_zone"
    """点是否落在某个多边形内（学区、规划叠加层）。代码判。前端：数据集 + 区域搜索。"""
    ZONE_QUALITY = "zone_quality"
    """点落在哪个多边形内，**以及那个多边形有多好**。代码判。前端：数据集 + 评分表。"""
    SEMANTIC = "semantic"
    """只能从非结构化文本读出来的性质。**模型判**。前端：自由文本框 + 低可靠度标记。"""


class Judge(StrEnum):
    """判定由谁执行。派生自 `CriterionKind`，独立成枚举是为了让统计一目了然 ——
    「这次评分里有几条是模型判的」是评估里要反复问的问题。"""

    CODE = "code"
    MODEL = "model"


class Verdict(StrEnum):
    """三值，**`UNKNOWN` 不是第三档分数，是「这条判不了」**。

    ⚠️ 把 `UNKNOWN` 当 0 分处理是这套设计里最容易犯且最难发现的错：
    文案写得简略的房源会在多条 semantic 准则上判不出来，于是被系统性低估 ——
    而文案长短只反映中介的写作习惯，与房子好坏无关。分数看起来完全正常。

    正确做法见 `aggregate_fit`：把判不了的准则的权重**从归一化分母里剔除**，
    等价于用其余准则的加权平均替代它。
    """

    SATISFIED = "satisfied"
    UNSATISFIED = "unsatisfied"
    UNKNOWN = "unknown"


class WeightSource(StrEnum):
    """权重的来源 —— 每个数字都要能回答「你凭什么是这个值」。"""

    MARKET_PRIOR = "market_prior"
    """文献里的市场权重 × 候选集内方差。

    两个因子缺一不可：市场权重来自跨 suburb 的 hedonic 研究，而一个特征若在**你的
    候选集里**近乎常数（例如候选全在同一 suburb 时的 CBD 距离），权重给得再高也
    产生不了任何区分度，那份权重是纯浪费。
    """
    USER_RANKING = "user_ranking"
    """用户把准则拖成优先级顺序后的 Rank-Order Centroid 权重。

    `w_i = (1/n) · Σ(j=i..n) 1/j`。它是「所有与该排序相容的权重向量的形心」，
    有决策分析的依据 —— 比让用户直接写数字可靠，因为排序比赋值稳定得多。
    """
    PAIRWISE = "pairwise"
    """成对比较解出。每次比较给一条约束 `w·(f_A − f_B) > 0`，在单纯形约束下
    以先验为正则项求解。**数字由代码解，模型只负责把特征差讲成人话、并在残差
    压不下去时追问。**
    """


# ══════════════════════════════════════════════ 各类型的参数


class _Base(BaseModel):
    """所有准则共有的部分。"""

    model_config = SERIALIZED_DEFAULTS_REQUIRED

    key: str
    """稳定标识，跨版本不变。权重、判定、成对比较全都按它关联。"""
    label: str
    """UI 与 prompt 里显示的名字。**英文**（见模块 docstring 的语言段）。"""

    weight: float = Field(ge=0.0, le=1.0, default=0.0)
    """归一化前的权重。否决项恒为 0 —— 见 `Criterion` 的校验。"""
    weight_source: WeightSource = WeightSource.MARKET_PRIOR
    weight_rationale: str | None = None
    """这个权重是怎么来的（哪次排序、哪几次比较）。**英文**，会出现在 UI 上。"""

    veto: bool = False
    """否决项：不参与加权，直接进 `passes_hard_filter`。

    线性加权隐含「准则之间可互相补偿」（地够大能弥补通勤远）。有些准则不是这样 ——
    不在学区就是不行，土地再大也没用。这类准则留在权重系统里会被稀释成「扣几分」，
    与用户的真实意图不符。所以它们走硬过滤，而硬过滤本来就是零模型成本的 A 阶段。
    """


class ThresholdCriterion(_Base):
    """数值阈值。**软的** —— 门槛之上仍然越好越加分。

    `floor` / `ceiling` 划出可接受区间，`ideal` 是满分点。三者的相对位置自然
    表达了方向：土地 `floor=380, ideal=700`（越大越好），通勤
    `ceiling=40, ideal=25`（越小越好）。`ideal` 留空则退化为二值判定。
    """

    kind: Literal[CriterionKind.THRESHOLD] = CriterionKind.THRESHOLD
    field: str
    """`NormalizedListing` 上的字段名，如 `land_size_sqm`。"""
    floor: float | None = None
    ceiling: float | None = None
    ideal: float | None = None

    @model_validator(mode="after")
    def _bounds_present(self) -> ThresholdCriterion:
        if self.floor is None and self.ceiling is None:
            raise ValueError(f"threshold criterion {self.key!r} needs floor or ceiling")
        return self


class TravelMode(StrEnum):
    DRIVING = "driving"
    TRANSIT = "transit"
    WALKING = "walking"
    CYCLING = "cycling"


class ProximityCriterion(_Base):
    """到某个地点的**旅行时间**，不是直线距离。

    ⚠️ 直线距离不能代替路由。实测候选集里 Balwyn North 与 Malvern East 到同一
    目的地的直线距离几乎相同（全距 1.42km，CV 4.1%）—— 它们落在以目的地为圆心的
    同一个等距圆环上。但两地路网完全不同（Eastern Fwy vs Monash/Toorak Rd），
    实际驾车时间的差异远大于直线距离所暗示的。用直线距离会把这条准则误判成
    「无区分度」而降权到 0。

    多个目的地（公司 + 父母家）是**多条独立准则、各有权重**，不是一条准则塞两个点。
    """

    kind: Literal[CriterionKind.PROXIMITY] = CriterionKind.PROXIMITY
    destination_label: str
    """**英文**，会进 prompt。"""
    destination_lat: float
    destination_lon: float
    mode: TravelMode = TravelMode.DRIVING

    weekday: bool = True
    depart_at: str = "08:00"
    """出发时刻 `HH:MM`。**必填且不能省** —— 从 Balwyn North 到 CBD，工作日八点与
    周日中午能差出一倍以上，公交更甚。不指定出发时间的通勤时间是没有意义的数字。"""
    from_destination: bool = False
    """`True` 表示算「目的地 → 房源」（下班回家）。驾车在有车流时两个方向并不对称，
    所以方向要显式记录，不能默认「房源 → 目的地」。"""

    max_minutes: float
    ideal_minutes: float | None = None

    @model_validator(mode="after")
    def _time_format(self) -> ProximityCriterion:
        hh, _, mm = self.depart_at.partition(":")
        if not (hh.isdigit() and mm.isdigit() and int(hh) < 24 and int(mm) < 60):
            raise ValueError(f"depart_at must be HH:MM, got {self.depart_at!r}")
        return self


class WithinZoneCriterion(_Base):
    """房源坐标是否落在指定多边形内。学区、规划叠加层都走这里。

    `dataset` 带年份不是冗余：学区边界逐年重划，而 `eval_run.rubric_version` 要能
    分辨「模型变好了」和「边界变了」。数据发布方也明确说明学区是为入学决策设计、
    不适用于房产购买 —— 这条限制应当出现在 UI 与 `evidence` 里，而不是被悄悄抹掉。
    """

    kind: Literal[CriterionKind.WITHIN_ZONE] = CriterionKind.WITHIN_ZONE
    dataset: str
    """如 `vic_school_zone_2026_secondary`、`vicmap_plan_overlay`。"""
    zone_names: list[str] = Field(min_length=1)
    """命中其中任意一个即算满足。**英文**（数据源本身就是英文）。"""


class ZoneQualityCriterion(_Base):
    """房源落在哪个学区，**以及那个学校有多好**。

    ## 与 `within_zone` 的区别是问题本身，不是参数

    `within_zone` 问「在不在我给的这个集合里」—— 它要求用户**事先就知道哪些学校
    好**，而那恰恰是他想让系统回答的事。后果是二值：Balwyn High 满分，隔壁
    Koonung 零分，而两者的真实差距根本不是 1 和 0。

    这条问「你落在的学区，学校排到什么位置」。用户只需要说「越好越好」，
    好坏由 `zone_scores` 回答。

    ⚠️ `within_zone` 没有被取代 —— 「必须在某个特定学区」「不能落在洪泛叠加层里」
    仍然是二值问题，那种时候用它是对的。

    ## 评分表为什么是准则自带的数据，而不是代码里的常量

    维州教育部**不发布官方排名**（政策立场就是反对排名），能拿到的都是第三方按
    VCE 成绩自行编制的榜单：方法各异、逐年变动、ToS 各不相同。把某一家某一年的
    排名写进代码，等于把一个有争议、会过期、且可能不可再分发的判断固化成程序逻辑。

    放进准则则一切都对上了：它随准则集版本化（改评分表 = 新版本 = 全量重评，
    与改权重同一套语义），用户能改，`source_note` 说明它从哪来，
    而代码只做查表和打分 —— 数值在代码里算，判断在数据里。
    """

    kind: Literal[CriterionKind.ZONE_QUALITY] = CriterionKind.ZONE_QUALITY
    dataset: str
    """如 `vic_school_zone_2026_secondary`。与 `within_zone` 同一份多边形数据。"""

    zone_scores: dict[str, float] = Field(min_length=1)
    """区域名 → `[0, 1]` 的质量分。键必须与数据集里的名字**逐字一致**
    （`School_Name` 字段），否则查不到 —— 前端应当从数据集里选，而不是让人手打。"""

    source_note: str
    """这张表的来源与年份，**英文**，会进 evidence 与 prompt。

    必填不是形式主义：一个 0.95 与一个 0.6 的差值会直接改变房源排序，而读到
    「Balwyn 0.95」的人有权知道这是谁在哪一年按什么口径给的。
    """

    unlisted_score: float | None = Field(default=None, ge=0.0, le=1.0)
    """落在表外区域时给什么分。**默认 `None` = 判为 `UNKNOWN`。**

    这是刻意的默认值。表外意味着「我没有这所学校的数据」，不是「这所学校差」——
    给 0 分会让评分表覆盖不到的区域被系统性淘汰，而覆盖范围只反映编表人的精力。
    确实想表达「表外一律算差」时再显式设 0.0。
    """

    @model_validator(mode="after")
    def _scores_in_range(self) -> ZoneQualityCriterion:
        bad = {name: value for name, value in self.zone_scores.items() if not 0.0 <= value <= 1.0}
        if bad:
            raise ValueError(f"zone_scores must be within [0, 1], got {bad}")
        return self


class SemanticCriterion(_Base):
    """只能从非结构化文本读出来的性质。**唯一由模型判定的类型。**

    要求模型输出三值而非分数：它判「这套房子的描述是否支持这条陈述」，
    不判「这值几分」。分数由 `aggregate_fit` 用权重算 —— 模型解释数字，不计算数字。
    """

    kind: Literal[CriterionKind.SEMANTIC] = CriterionKind.SEMANTIC
    description: str
    """判定标准，**英文**，直接进 prompt。如 `"renovated, no major work needed"`。"""


Criterion = Annotated[
    ThresholdCriterion
    | ProximityCriterion
    | WithinZoneCriterion
    | ZoneQualityCriterion
    | SemanticCriterion,
    Field(discriminator="kind"),
]


JUDGE_BY_KIND: dict[CriterionKind, Judge] = {
    CriterionKind.THRESHOLD: Judge.CODE,
    CriterionKind.PROXIMITY: Judge.CODE,
    CriterionKind.WITHIN_ZONE: Judge.CODE,
    CriterionKind.ZONE_QUALITY: Judge.CODE,
    CriterionKind.SEMANTIC: Judge.MODEL,
}
"""**大多数准则不需要模型。** 这张表是那句话的具体形式，也是成本模型的输入。"""


NEEDS_ZONE_LOOKUP: frozenset[CriterionKind] = frozenset(
    {CriterionKind.WITHIN_ZONE, CriterionKind.ZONE_QUALITY}
)
"""需要「这个坐标落在哪些多边形里」的准则类型。

⚠️ **这个集合必须住在契约里，不能由消费方各自硬编码。** 加 `ZONE_QUALITY` 时
`derive.py` 里那两处 `CriterionKind.WITHIN_ZONE in kinds` 就漏掉了 —— 后果是
学区压根不被查询，`school_zones` 保持 `None`，整条准则判 `UNKNOWN` 后退出
归一化分母。分数看起来完全正常，只是那 0.15 的权重悄悄消失了。

`assert_never` 守得住 `match` 分派，守不住集合运算：`kinds & {...}` 里少一个
成员，类型检查一句话都不会说。所以把「哪些类型属于这一类」这个知识收在定义
类型的地方，消费方引用它。
"""

NEEDS_COORDINATES: frozenset[CriterionKind] = frozenset(
    {CriterionKind.PROXIMITY} | NEEDS_ZONE_LOOKUP
)
"""需要房源经纬度才能判的准则类型。缺坐标时它们记 `UNKNOWN` 而非从列表消失。"""


# ══════════════════════════════════════════════ 自由输入的解构


class CriterionProposal(BaseModel):
    """模型对一句自由输入的解构结果。

    自由输入框是**入口，不是终点**：模型的第一职责是尝试把它提升成结构化准则
    （「想离我爸妈家近一点」→ `proximity`，反问地址与可接受时长），只有确实无法
    结构化、但房源文本里有依据的，才落成 `semantic`。

    ⚠️ **`criterion` 为空、只给 `rejection_reason` 是一等公民路径，不是异常。**
    模型必须能说「这条我判不了」。种子数据里那条「高压线 200m 内」就是教训：
    没有能对齐到房源坐标的公开高压线走廊数据，中介也绝不会写进描述，模型对它
    只能幻觉 —— 而它会照样输出一个看起来合理的判定。
    """

    # ⚠️ 只改序列化方向的 schema，模型那条路走的是**校验**方向的 schema
    # （`output_format=CriterionProposal`），完全不受影响。
    model_config = SERIALIZED_DEFAULTS_REQUIRED

    original_text: str
    """用户原话。**允许中文** —— 它不进 prompt，只用于向用户回显「你写的是这句」。"""
    criterion: Criterion | None = None
    rejection_reason: str | None = None
    """判不了的理由，**英文**，会展示给用户。"""

    @model_validator(mode="after")
    def _exactly_one(self) -> CriterionProposal:
        if (self.criterion is None) == (self.rejection_reason is None):
            raise ValueError("proposal needs exactly one of criterion / rejection_reason")
        return self


# ══════════════════════════════════════════════ 判定结果与聚合


class CriterionAssessment(BaseModel):
    """单条准则对单个房源的判定。"""

    criterion_key: str
    verdict: Verdict
    score: float | None = Field(default=None, ge=0.0, le=1.0)
    """连续满足度。`UNKNOWN` 时**必须**为 None —— 见 `_score_matches_verdict`。"""
    evidence: str
    """为什么是这个判定。**英文**，会进 `fit_rationale` 并展示在看板上。"""

    @model_validator(mode="after")
    def _score_matches_verdict(self) -> CriterionAssessment:
        if self.verdict is Verdict.UNKNOWN and self.score is not None:
            raise ValueError(f"{self.criterion_key}: UNKNOWN must not carry a score")
        if self.verdict is not Verdict.UNKNOWN and self.score is None:
            raise ValueError(f"{self.criterion_key}: {self.verdict} needs a score")
        return self


class SemanticVerdict(BaseModel):
    """模型对一条 `semantic` 准则的判定。**只给 verdict，不给分数。**

    模型判「这套房子的描述是否支持这条陈述」，代码用权重把它变成分数 ——
    CLAUDE.md 的「models explain the numbers, they do not compute them」在这里
    是具体的接口约束，不是口号。

    `UNKNOWN` 必须是模型可选的输出：描述里没提，就该说没提。逼它在
    satisfied / unsatisfied 之间二选一，等于要求它编造。
    """

    criterion_key: str
    verdict: Verdict
    evidence: str
    """**英文**，引用描述里的原话最佳 —— 它会进 `fit_rationale` 与看板。"""

    @model_validator(mode="after")
    def _evidence_says_something(self) -> SemanticVerdict:
        """挡占位文本。门槛（`MIN_EVIDENCE_CHARS`）比理由低得多 ——
        `UNKNOWN` 的正确证据本来就是 "not mentioned" 这么短。

        `CriterionAssessment` 上刻意**没有**这条：那个模型既由代码构造、也从
        数据库读回来，给它加校验会让历史坏行在 API 上抛异常。这里只校验
        纯模型输出的这一层。
        """
        complaint = rationale_complaint(
            f"evidence for {self.criterion_key}", self.evidence, minimum=MIN_EVIDENCE_CHARS
        )
        if complaint is not None:
            raise ValueError(complaint)
        return self


class FitScore(BaseModel):
    """聚合结果。**`value` 可以是 None** —— 一条准则都判不出来时没有分数可言，
    给 0 是在编造信息。"""

    value: float | None = Field(default=None, ge=0.0, le=100.0)
    covered_weight: float = Field(ge=0.0, le=1.0)
    """判得出来的准则占总权重的比例。

    这是分数的**置信度**，必须与分数一起展示：覆盖 0.95 的 82 分与覆盖 0.4 的
    82 分是完全不同的两件事，而只看数字分不出来。
    """
    unknown_keys: list[str] = Field(default_factory=list)


def aggregate_fit(assessments: list[CriterionAssessment], weights: dict[str, float]) -> FitScore:
    """加权聚合，**判不了的准则从分母里剔除**。

        fit = Σ(w_i · s_i) / Σ(w_i)      两个 Σ 都只遍历 verdict != UNKNOWN 的准则

    否决项不该出现在 `weights` 里（它们走硬过滤），因此这里不必特殊处理。

    `weights` 缺失的 key 记 0 权重而不是报错：准则可以被用户删除，而历史评估里
    仍留着它的判定 —— 那些判定应当被忽略，不该让整次聚合失败。
    """
    total = 0.0
    weighted = 0.0
    unknown: list[str] = []

    for item in assessments:
        weight = weights.get(item.criterion_key, 0.0)
        if item.verdict is Verdict.UNKNOWN:
            if weight > 0:
                unknown.append(item.criterion_key)
            continue
        total += weight
        weighted += weight * (item.score or 0.0)

    all_weight = sum(weights.values())
    covered = total / all_weight if all_weight > 0 else 0.0
    return FitScore(
        value=round(weighted / total * 100, 1) if total > 0 else None,
        covered_weight=round(covered, 4),
        unknown_keys=unknown,
    )


class CriterionSet(BaseModel):
    """一个用户在某一时刻的全部准则。版本化 —— 心情变了就改准则、bump 版本，
    历史 eval 曲线原样保留（`eval_run.rubric_version` 正是为此存在）。"""

    model_config = SERIALIZED_DEFAULTS_REQUIRED

    version: int
    changed_at: datetime
    criteria: list[Criterion] = Field(default_factory=list[Criterion])

    @model_validator(mode="after")
    def _keys_unique_and_veto_unweighted(self) -> CriterionSet:
        seen: set[str] = set()
        for item in self.criteria:
            if item.key in seen:
                raise ValueError(f"duplicate criterion key {item.key!r}")
            seen.add(item.key)
            if item.veto and item.weight != 0:
                raise ValueError(
                    f"{item.key!r} is a veto criterion and must not carry weight "
                    f"(got {item.weight}) — veto criteria go through the hard filter"
                )
        return self

    def scoring_weights(self) -> dict[str, float]:
        """非否决准则的权重表，喂给 `aggregate_fit`。"""
        return {c.key: c.weight for c in self.criteria if not c.veto}

    def veto_criteria(self) -> list[Criterion]:
        """否决准则，喂给硬过滤。"""
        return [c for c in self.criteria if c.veto]


DERIVED_WEIGHT_FIELDS: tuple[str, ...] = ("weight", "weight_source", "weight_rationale")
"""**代码定的字段，不要向模型索取。** 传给 `InstrumentedAnthropic.parse` 的
`omit_fields`。

三个字段全部由 `weights_from_ranking` 从优先级顺序推导（Rank-Order Centroid），
`PUT /criteria` 在保存时无条件覆盖请求里带的值 —— 见 `update_criteria` 的
「权重由列表顺序推导」那一段。所以在解构一条准则时问模型要它们，拿到的东西
一定会被丢掉。

⚠️ 这不只是浪费。带上下界的 number + 枚举 + 可空字符串，乘以 `Criterion` 五路
判别联合，会让强制结构化输出**编译不出语法**（400 `compiled grammar is too
large`）。收在契约层是因为「哪些字段由代码定」是准则本身的性质，不是某一个
调用点的偏好。
"""
