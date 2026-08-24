"""通知去重状态与关注列表。design.md §5.1 / §5.4。"""

from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

NotifyReason = Literal[
    "high_fit",
    "good_value",
    "price_drop",
    "surfaced_by_pref_change",
    "urgent_auction",
]


class NotificationState(BaseModel):
    """每房源一条，去重依据。

    §5.1：去重按「值得告知的程度」变化，而非按房源变化。
    满足任一则重新通知：从未通知过且达阈值 / 任一分数较上次实质提高（默认 +10）/
    上次通知后降价超阈值 / 触发了新的理由类别。
    """

    listing_id: str
    last_notified_at: datetime | None = None
    last_notified_fit: float | None = None
    last_notified_value: float | None = None
    last_notified_reason: NotifyReason | None = None
    last_notified_rubric_version: str | None = None
    """⚠️ 跨 rubric 版本比较分数是无意义的（§5.1 触发条件 4）。
    rubric 变更后「提高 +10」的判断必须以同版本为前提。"""
    last_notified_criterion_set_version: int | None = None
    """同上，但管的是 `fit_score`。

    `rubric_version` 只解释得了 `value_score` —— fit 现在由用户准则算出
    （PR 9/13），改一条准则或重排一次优先级会让**所有** fit 整体平移。
    少了这一列，一次准则重排会被读成「几十套房子同时变好了 +12 分」，
    然后发出一封关于 rubric 而不是关于房子的邮件。
    """


class WatchlistEntry(BaseModel):
    """显式关注，区别于隐式的喜欢/跳过。§5.4。"""

    listing_id: str
    watched_at: datetime
    note: str | None = None
    auction_date: date | None = None
    next_inspection_at: datetime | None = None

    outcome: Literal["sold", "withdrawn", "still_listed"] | None = None
    sold_price: int | None = None
    """成交后回填，检验 value_score 的真实标签。

    ⚠️ 已核实：维州政府季度数据只公布 **suburb 中位价**，不是逐笔成交价，
    所以此字段无法从政府数据自动回填。三个替代（待 Domain portal 确认后选）：
      a) Domain `Properties and Locations` 的 auction results 若含成交价 → 保住自动
      b) 手动填写 → 仍是标签源但不自动
      c) 换用「挂牌下架速度」作为弱自动标签
    design.md §7 「两个自动标签源」这句需相应修正。
    """


class FeedbackVerdict(StrEnum):
    """一条反馈的方向。**闭集，所以是枚举**（CLAUDE.md 的约定）。

    此前它是 `Literal["liked", "skipped"]`，够用是因为只有一个消费方。主题归纳
    带来了第二、第三个：按方向分组的 SQL、按方向分卡的前端、以及提案里「这是
    一条负向主题还是正向主题」。手写的 `IN ('liked','skipped')` 会与契约悄悄
    分家 —— 那正是这条约定要防的事。

    ⚠️ **两个方向不是彼此的否定。** 跳过说的是「这一条让我出局」，通常直接指得出
    一条准则；喜欢说的是「这一条把我拉过来」，而它更常暴露的是**准则集里缺了一维** ——
    见 `bluebower_contracts.induction` 的模块 docstring。
    """

    LIKED = "liked"
    SKIPPED = "skipped"


class Feedback(BaseModel):
    """§5.5 自然语言反馈闭环。也是 §5.6 方案 C 的 embedding 输入。"""

    listing_id: str
    verdict: FeedbackVerdict
    reason: str | None = None
    """「太远了，而且我讨厌开放式厨房」→ 解析 → 更新偏好配置 → 下轮生效。"""
    created_at: datetime
