"""用户偏好（版本化）与评分 rubric。design.md §5 / §5.1.1。"""

from datetime import datetime

from pydantic import BaseModel, Field

from .listing import PropertyType


class UserPreference(BaseModel):
    """版本化。`changed_at` 是 §5.1.1 失效检测的输入源时间戳之一。"""

    version: int
    changed_at: datetime

    # ---- 硬性条件（§3.4 A 阶段，确定性过滤，零模型成本）----
    budget_max: int
    budget_min: int | None = None
    min_beds: int
    min_baths: float = 1
    property_types: list[PropertyType]
    target_suburbs: list[str]
    min_land_size_sqm: int | None = None
    blacklist_keywords: list[str] = Field(default_factory=list)

    # ---- 软性权重（进 Valuation 的 rubric 前缀）----
    weights: dict[str, float] = Field(default_factory=dict)
    negative_constraints: list[str] = Field(default_factory=list)
    """如 ["fronts a main road", "open-plan kitchen", "no natural light"]。

    ⚠️ 这些字符串会被插进 Valuation 的 system 前缀，**是 prompt 文本，必须写英文**
    （CLAUDE.md 语言规则）。"""

    # ---- 通知阈值（§5.1 两个正交的轴）----
    notify_fit_threshold: float = 80
    notify_value_threshold: float = 80
    notify_score_delta: float = 10
    """「实质提高」的定义。"""
    notify_cooldown_days: int = 7
    """兜底：同一房源 N 天内最多通知一次，按**房源**计而非按理由类别计。"""

    # ---- §5.5 显著降价的定义（不能含糊，是终态机与通知规则的共同输入）----
    price_drop_pct: float = 0.05
    price_drop_abs_aud: int = 25_000
    """降幅 ≥ 5% 或 ≥ AUD 25,000，取先达到者。定太松会把中介微调标价当事件反复推送。"""


class ValuationRubric(BaseModel):
    """§13：进稳定缓存前缀。`version_hash` 是内容 hash。

    **评分必须是绝对的，不是批内相对的**（§13）：
      - §5.1 去重依赖「分数较上次通知提高 +10」跨轮可比
      - §5.1 的 TTL 与存量重评让十几个批次的分数并存于同一张表并被一起排序
    所以 rubric 要带具体锚点。
    """

    version_hash: str
    changed_at: datetime
    prompt: str
    anchors: dict[str, str] = Field(default_factory=dict)
    """如 {"90": "meets every hard requirement, commute <30min, no negative constraint hit",
           "60": "meets the hard requirements but with one clear drawback"}。

    ⚠️ `prompt` 与 `anchors` 都直接进 Valuation 的 system 前缀，
    **是 prompt 文本，必须写英文**（CLAUDE.md 语言规则）。"""
