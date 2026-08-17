"""digest 组装 —— 分区、上限、长尾兜底。design.md §5.2。

分区顺序即优先级，**每套房源只落一个区**：

    URGENT        拍卖临近且高分，尚未查看
    NEW           新上架 · 高分。完整展示：双分数、理由、red flags、价格对比
    PRICE_DROP    已跟踪房源的价格变动
    WATCHLIST     关注列表动态（§5.4）
    SURFACED      因偏好变更浮现 ← **上限 top 10 按 fit_score**
    STILL_HERE    仍在市场的高分房源 —— 一行一个

## 最后一区是这套设计的关键

挂 60 天、未降价、但 fit 92 分的房子以一行摘要持续留在视野中 —— 既不丢失，
也不重复推销。它同时是**存量重评洪水的兜底**：偏好放宽后可能有数百套首次越过
阈值，「因偏好变更浮现」区不设上限，整封邮件就会变成几百行而不可用。设上限之后
长尾自动落进一行摘要区，不丢信息也不淹没注意力。

## 为什么上限落在这一区而不是全局

全局限制条数会让「今天有什么新东西」被一堆存量挤掉 —— 而新上架恰恰是最有
时效性的一区。上限只加在**由偏好变更引发**的那一区，因为只有它会一次涌进几百套。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from bluebower_contracts import NotificationState

from .rules import Candidate, DigestConfig, NotifyDecision, is_urgent


class Section(StrEnum):
    """分区。**顺序即优先级** —— `assign` 取第一个匹配的，每套房源只出现一次。

    重复出现比漏掉更糟：同一套房子在「新上架」和「仍在市场」各占一行，读的人
    会以为是两套，而这封邮件的全部价值在于「这几套值得看」。
    """

    URGENT = "urgent"
    NEW = "new"
    PRICE_DROP = "price_drop"
    WATCHLIST = "watchlist"
    SURFACED = "surfaced"
    STILL_HERE = "still_here"


SECTION_TITLE: dict[Section, str] = {
    Section.URGENT: "Act now",
    Section.NEW: "New and worth a look",
    Section.PRICE_DROP: "Price dropped",
    Section.WATCHLIST: "On your watchlist",
    Section.SURFACED: "Surfaced by your preference change",
    Section.STILL_HERE: "Still on the market",
}
"""**英文** —— 它们出现在邮件里（CLAUDE.md 语言规则）。"""

SECTION_ORDER: tuple[Section, ...] = tuple(Section)
"""渲染顺序。写成显式常量而不是依赖 `Section` 的声明顺序 —— 后者是一个
实现细节，而这里表达的是产品决定（紧迫的排最前，长尾排最后）。"""


@dataclass(frozen=True, slots=True)
class Entry:
    """digest 里的一条。`full` 决定它是完整卡片还是一行摘要。"""

    candidate: Candidate
    section: Section
    decision: NotifyDecision

    @property
    def full(self) -> bool:
        """长尾区一行一个，其余完整展示。

        这不是排版偏好 —— 一行摘要是长尾区**存在的方式**：60 天没动静的房子
        每天占十行，读的人两周后就不看这封邮件了。
        """
        return self.section is not Section.STILL_HERE


@dataclass(slots=True)
class Digest:
    """一封 digest。分区有序，且每区可能为空。

    空区**保留在结构里但不渲染** —— 调用方要能回答「今天有没有降价的」，
    而「没有降价区」和「降价区是空的」在数据上应当是同一件事。
    """

    generated_at: datetime
    sections: dict[Section, list[Entry]] = field(default_factory=dict[Section, list[Entry]])
    overflow: int = 0
    """被上限挤出 `SURFACED` 区、落进长尾的条数。

    渲染出来（「+37 more」）是刻意的：上限是一个**产品决定**，不该让用户以为
    系统只找到了 10 套。
    """
    suppressed: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    """`(listing_id, 为什么没通知)`。不进邮件，进日志。

    「今天为什么没提这套」是调 digest 时问得最多的问题，而没有这份记录，
    答案只能靠重跑一遍判定去猜。
    """

    def entries(self) -> list[Entry]:
        return [e for section in SECTION_ORDER for e in self.sections.get(section, [])]

    def total(self) -> int:
        return len(self.entries())

    def is_empty(self) -> bool:
        """空 digest **不该被发出去**。一封「今天没有」的邮件每天来一封，
        比不来更快地训练收件人去忽略它。"""
        return self.total() == 0


def assign(
    candidate: Candidate,
    decision: NotifyDecision,
    now: datetime,
    config: DigestConfig,
    *,
    watched: bool = False,
    first_seen: bool = False,
) -> Section:
    """房源落哪个区。**顺序即优先级，第一个匹配的赢。**

    `watched` 与 `first_seen` 由调用方从关注列表与房源年龄给出 —— 它们是查询
    结果，不是判定，所以不进 `Candidate`。
    """
    if decision.reason == "urgent_auction" or is_urgent(candidate, now, config):
        return Section.URGENT
    if decision.reason == "price_drop":
        return Section.PRICE_DROP
    if watched:
        # 关注列表排在「新上架」之前：你显式关注过的东西，比系统觉得新鲜的东西
        # 更该先看到。
        return Section.WATCHLIST
    if candidate.surfaced_by_pref_change:
        return Section.SURFACED
    if first_seen:
        return Section.NEW
    return Section.STILL_HERE


def build(
    decided: list[tuple[Candidate, NotifyDecision]],
    now: datetime,
    config: DigestConfig | None = None,
    *,
    watched: set[str] | None = None,
    first_seen: set[str] | None = None,
) -> Digest:
    """把判定结果组装成一封 digest。**纯函数** —— 不查库。

    `decided` 里既有要通知的也有不通知的：后者不进分区，但它们「为什么没进」
    会被记进 `suppressed`。把两者一起传进来，是为了让「今天处理了多少套」
    与「其中提了多少套」在同一个地方可查。
    """
    config = config or DigestConfig()
    watched, first_seen = watched or set(), first_seen or set()

    digest = Digest(generated_at=now)
    for candidate, decision in decided:
        if not decision.notify:
            digest.suppressed.append((candidate.listing_id, decision.detail))
            continue
        section = assign(
            candidate,
            decision,
            now,
            config,
            watched=candidate.listing_id in watched,
            first_seen=candidate.listing_id in first_seen,
        )
        digest.sections.setdefault(section, []).append(Entry(candidate, section, decision))

    _sort_sections(digest)
    _apply_surfaced_cap(digest, config)
    return digest


def _sort_sections(digest: Digest) -> None:
    """区内排序。

    紧迫区按**拍卖日期**升序 —— 那一区的意义全在时间上，分数最高但下周才拍的
    房子排在明天就拍的前面是帮倒忙。其余区按 fit 降序。
    """
    for section, entries in digest.sections.items():
        if section is Section.URGENT:
            entries.sort(
                key=lambda e: (e.candidate.auction_date or datetime.max, -e.candidate.fit_score)
            )
        else:
            entries.sort(key=lambda e: -e.candidate.fit_score)


def _apply_surfaced_cap(digest: Digest, config: DigestConfig) -> None:
    """§5.2 的上限：`SURFACED` 区只留 top N，其余**落进长尾区而不是被丢掉**。

    丢掉会让「因为你放宽了预算，有 47 套房子第一次符合」这条信息消失，而那
    恰恰是用户改完偏好之后最想知道的事。落进一行摘要区则两全：注意力不被淹，
    信息不丢失。
    """
    surfaced = digest.sections.get(Section.SURFACED, [])
    if len(surfaced) <= config.surfaced_limit:
        return

    kept, spilled = surfaced[: config.surfaced_limit], surfaced[config.surfaced_limit :]
    digest.sections[Section.SURFACED] = kept
    tail = digest.sections.setdefault(Section.STILL_HERE, [])
    # 换 section 标记，否则它们会以完整卡片的形式渲染在长尾区里 —— 那样上限
    # 就白设了（见 `Entry.full`）。
    tail.extend(Entry(e.candidate, Section.STILL_HERE, e.decision) for e in spilled)
    tail.sort(key=lambda e: -e.candidate.fit_score)
    digest.overflow = len(spilled)


def states_after(digest: Digest) -> list[NotificationState]:
    """这封 digest 发出去之后，去重状态应当变成什么。§5.1 / §5.2。

    ## 为什么这一步必须存在

    `decide()` 的判据全部读 `notification_state`：安静期、「分数较上次提高 +10」、
    「上次通知后降价」。**没有人写这张表，那些判据就永远读到 None** —— 表现是每一轮
    都判「第一次越线」，于是同一套房子天天出现在邮件里，而系统看起来完全正常。
    实测：库里那张表现在 0 行。

    ## 只记进了邮件的那些

    `suppressed` 里的候选**不写**：它们没被告知，把它们记成「已通知」会让安静期从
    一次没发生过的通知开始算，等于静默地把它们埋掉 7 天。

    长尾区（`STILL_HERE`）算不算通知过？**算。** 它确实出现在邮件里，一行摘要也是
    「我提过它了」；不记的话它每天都是「第一次越线」，而一行摘要正是为了让长尾
    不再反复占版面。

    ## 版本号一起钉住

    两个都要（`rubric_version` 管 value，`criterion_set_version` 管 fit）：少了后者，
    一次准则重排会让所有 fit 平移，然后被 `scores_comparable` 读成「几十套房子同时
    变好了 +12 分」，发出一封关于准则改动而不是关于房子的邮件。
    """
    return [
        NotificationState(
            listing_id=entry.candidate.listing_id,
            last_notified_at=digest.generated_at,
            last_notified_fit=entry.candidate.fit_score,
            last_notified_value=entry.candidate.value_score,
            last_notified_reason=entry.decision.reason,
            last_notified_rubric_version=entry.candidate.rubric_version,
            last_notified_criterion_set_version=entry.candidate.criterion_set_version,
        )
        for entry in digest.entries()
    ]
