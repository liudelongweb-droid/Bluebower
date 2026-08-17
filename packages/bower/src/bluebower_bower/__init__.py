"""呈现层 —— digest 组装与投递。design.md §5.2。

digest 结构（分区顺序即优先级，**每套房源只落一个区**）：

  【即时/紧急】          拍卖临近且高分，尚未查看
  【新上架 · 高分】       完整展示：双分数、理由、red flags、三源价格对比
  【降价】               已跟踪房源的价格变动
  【关注列表动态】        §5.4
  【因偏好变更浮现】      ← **上限 top 10 按 fit_score**
  【仍在市场的高分房源】   一行一个 —— 长尾兜底

最后一区是关键：挂 60 天、未降价、但 fit 92 分的房子以一行摘要持续留在视野中，
既不丢失也不重复推销。它同时是**存量重评洪水的兜底** —— 偏好放宽后可能有
数百套首次越过阈值，「因偏好变更浮现」区不设上限整封邮件就不可用。

## 三层，边界是「纯不纯」

    rules.py    要不要通知、凭什么      纯函数，可单测
    digest.py   分区、上限、长尾        纯函数，可单测
    render.py   HTML                    纯函数（Jinja2），可单测

**都不查库。** 拼齐输入是调用方的事（见 `scripts/preview_digest.py`）——
这一层错一点的后果是「每天一封重复邮件」或「漏掉真正的变化」，两种都只有靠
把判定完整测过才能防住，而能测的前提是它不碰数据库。

⚠️ **投递还没做。** ACS 邮件是 roadmap 阶段 4 的收尾动作，需要开资源、配域名、
处理投递率；而分区逻辑、紧迫度分级、7 天去重、top-10 闸门才是设计里有意思的
部分，且它们不依赖邮件通道。先把能验证的那半做扎实。
"""

from .digest import (
    SECTION_ORDER,
    SECTION_TITLE,
    Digest,
    Entry,
    Section,
    assign,
    build,
    states_after,
)
from .render import render_html, render_text
from .rules import (
    Candidate,
    DigestConfig,
    NotifyDecision,
    decide,
    is_urgent,
    price_drop_pct,
    scores_comparable,
)

SURFACED_BY_PREF_CHANGE_LIMIT = DigestConfig().surfaced_limit
"""§5.2 兜底：与「同房源 7 天内最多通知一次」构成两道闸。

保留这个名字是为了兼容 —— 真正的来源是 `DigestConfig.surfaced_limit`，
所有可调的数字都集中在那里。
"""

__all__ = [
    "SECTION_ORDER",
    "SECTION_TITLE",
    "SURFACED_BY_PREF_CHANGE_LIMIT",
    "Candidate",
    "Digest",
    "DigestConfig",
    "Entry",
    "NotifyDecision",
    "Section",
    "assign",
    "build",
    "decide",
    "is_urgent",
    "price_drop_pct",
    "render_html",
    "render_text",
    "scores_comparable",
    "states_after",
]
