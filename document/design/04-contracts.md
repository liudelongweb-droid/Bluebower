## 4. Agent 间契约

**规则：agent 之间只传类型化对象，绝不传自由文本。**

```python
class NormalizedListing(BaseModel):  # Acquisition → Orchestrator
    source: Literal["domain_api"]
    source_id: str
    address: str
    suburb: str
    asking_price: int | None  # 部分挂牌无明确标价
    price_guide_text: str | None  # "$800k-$880k" 这类区间
    beds: int
    baths: float
    carspaces: int
    property_type: Literal["house", "unit", "townhouse", "land"]
    land_size_sqm: int | None
    listed_at: datetime


class MarketContext(BaseModel):  # Acquisition → Valuation
    suburb: str
    domain_avm_estimate: int | None
    vic_median_price: int  # 政府数据，按 property_type
    vic_median_trend_4q: float  # 近四季度变化率
    comparable_listings: list[str]


class DivergenceSignal(BaseModel):  # 确定性代码计算，非 LLM
    asking_vs_avm_pct: float | None
    asking_vs_median_pct: float
    trend_direction: Literal["rising", "flat", "falling"]
    days_on_market_vs_median: float
    divergence_score: float  # 触发 Research 的阈值依据


class ReusePlan(BaseModel):  # 外层失效查询算出 → 决定图的入口节点
    reuse_divergence: bool  # baseline/listing 未变则可复用
    reuse_research: bool  # 房子的物理事实未变则可复用
    reason: Literal[
        "new",
        "listing_changed",
        "preference_change",
        "quarterly_baseline",
        "rubric_change",
        "ttl_expired",
    ]
    stale_for_hours: float | None  # 陈旧时长，存量 lane 的排序键


class TriageDecision(BaseModel):  # Triage 分类器 → Orchestrator
    needs_research: bool
    reason: str
    focus_areas: list[str]
    feature_tags: list[str]  # 中性特征标签，剥掉营销词（供 §5.6 embedding）
    neutral_summary: str  # 一到两句中性描述（供 §5.6 embedding）


class ResearchReport(BaseModel):  # Research → Valuation
    listing_id: str
    findings: list[Finding]
    premium_attribution: list[str]  # 溢价的可能解释
    confidence: Literal["high", "medium", "low"]
    unresolved_questions: list[str]


class ValuationResult(BaseModel):  # Valuation → Orchestrator
    listing_id: str
    fit_score: float  # 0-100 多符合偏好
    value_score: float  # 0-100 相对市场有多划算
    fit_rationale: str
    value_rationale: str
    red_flags: list[str]
    comparisons: list[HistoricalComparison]
    needs_more_research: str | None


class NotificationState(BaseModel):  # 每房源一条，去重依据
    listing_id: str
    last_notified_at: datetime | None
    last_notified_fit: float | None
    last_notified_value: float | None
    last_notified_reason: (
        Literal["high_fit", "good_value", "price_drop", "surfaced_by_pref_change", "urgent_auction"]
        | None
    )


class WatchlistEntry(BaseModel):  # 显式关注，区别于隐式的喜欢/跳过
    listing_id: str
    watched_at: datetime
    note: str | None  # "喜欢采光，担心临路噪音"
    auction_date: date | None  # 来自 Domain API，驱动紧迫度
    next_inspection_at: datetime | None
    outcome: Literal["sold", "withdrawn", "still_listed"] | None
    sold_price: int | None  # ← 成交后回填，检验 value_score 的真实标签
```

同一份 Pydantic 模型同时充当：agent 契约 → DB schema（SQLModel）→ REST schema → 前端 TS 类型（openapi-typescript 生成）。**一处定义，四处复用。**

---
