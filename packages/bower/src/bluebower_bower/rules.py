"""通知判定 —— 要不要告诉你这套房子，以及凭什么。design.md §5.1。

**去重按「值得告知的程度」变化，而非按房源变化。** 这是这一层唯一真正难的地方：
一套房源每天都会被重评，但「它变得更值得告诉你了吗」是另一个问题。判据错一点，
结果要么是每天一封重复的邮件（然后被归档规则吞掉），要么是漏掉真正的变化。

## 五条判据，任一成立即通知

    从未通知过且达阈值        第一次
    任一分数实质提高（+10）    它变好了 —— ⚠️ 仅同 rubric 版本内有效，见下
    上次通知后降价超阈值      价格动了
    触发了新的理由类别        原本因高 fit 通知，现在也变划算了
    （以上都不成立）→ 不通知

## 两道闸

    同房源 N 天内最多一次      存量重评洪水的最后一道闸（默认 7 天）
    分区上限（见 digest.py）   偏好放宽后数百套首次越线时，邮件仍然可读

两道闸都是必需的：只有前者，一封邮件仍可能有三百行；只有后者，同一批房源会
连着七天各占十行。

## ⚠️ 跨 rubric 版本比较分数是无意义的

`NotificationState.last_notified_rubric_version` 的存在就是为了这件事。换了 rubric
之后所有分数会整体平移，「比上次高 10 分」于是变成一句关于 rubric 的陈述，而不是
关于房子的。

处理方式是**只停用那一条判据**，不是把整条房源当成没通知过：

  · 当成没通知过 → 换一次 rubric 就是一封几百行的邮件，而房子一套都没变
  · 只停用 +10   → 降价、新理由类别照常触发，7 天闸照常兜底

同一个道理适用于 `criterion_set_version`：fit_score 现在由准则算出，改一条准则
同样会让所有 fit 平移。所以两个版本号任一不同，`+10` 这条就不可用。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from bluebower_contracts import NotificationState, NotifyReason


@dataclass(frozen=True, slots=True)
class DigestConfig:
    """所有可调的数字集中在一处。

    散在各个判断里的字面量是这类逻辑最常见的腐烂方式 —— 半年后没人知道 7 是
    「七天」还是「七套」，也没人敢改。每个字段都带上它为什么是这个值。
    """

    fit_threshold: float = 75.0
    """fit 达到多少值得通知。§5.1：**通知条件是 `fit ≥ A` 或 `value ≥ B`**，
    两轴独立 —— 一套「完美符合但挂高了」和一套「一般但很划算」是两种不同的通知。"""
    value_threshold: float = 75.0

    material_score_gain: float = 10.0
    """分数提高多少算「实质」。10 分是刻意的粗粒度：模型重跑的抖动通常在 ±5 以内，
    门槛设得太细会让噪音变成通知。"""

    price_drop_pct: float = 0.03
    """降价多少算值得再说一次。3% 对一套 $2M 的房子是 6 万 —— 中介的试探性调价
    通常小于此，真正的让步大于此。"""

    quiet_days: int = 7
    """同一房源两次通知的最小间隔。**按房源计，不按理由类别计** —— 否则一套房源
    可以在同一周里因为四个不同理由发四封。"""

    urgent_auction_days: int = 5
    """拍卖还剩几天算「紧迫」。§5.2：周六拍卖的房子周三才通知来不及安排 inspection，
    所以紧迫层的意义全在这个提前量上。"""
    urgent_score: float = 85.0
    """紧迫层的分数门槛。**必须高于常规阈值** —— 即时提醒一旦常见就失去意义，
    §5.2 原话是「罕见，门槛须高」。"""

    surfaced_limit: int = 10
    """「因偏好变更浮现」区的上限（§5.2）。超出的落进长尾一行摘要区。"""

    def __post_init__(self) -> None:
        if self.urgent_score < max(self.fit_threshold, self.value_threshold):
            raise ValueError(
                f"urgent_score {self.urgent_score} must sit above the regular thresholds "
                f"({self.fit_threshold} / {self.value_threshold}) — an alert that fires as "
                f"often as the digest is not an alert"
            )


@dataclass(frozen=True, slots=True)
class NotifyDecision:
    """通知与否，**以及为什么**。

    `reason` 不只是给邮件用的标题 —— 它会写回 `NotificationState`，下一轮判断
    「触发了新的理由类别」正是拿它比对。所以「为什么」是这条判断的一部分状态，
    不是一句可有可无的说明。
    """

    notify: bool
    reason: NotifyReason | None = None
    detail: str = ""
    """英文，会进邮件与日志。说清是哪一条判据成立（或哪一条把它拦住了）。"""

    @property
    def suppressed(self) -> bool:
        return not self.notify


@dataclass(frozen=True, slots=True)
class Candidate:
    """判定所需的一套房源的全部输入。

    刻意不是 `ValuationResult` 也不是 `ListingCard` —— 判定要的字段横跨评分、
    房源、快照三张表，而把它们拼齐是调用方的事。这一层只做判断，不查库，
    于是它可以被完整地单测。
    """

    listing_id: str
    fit_score: float
    value_score: float
    rubric_version: str
    criterion_set_version: int | None = None

    asking_price: int | None = None
    previous_asking_price: int | None = None
    """上次通知时的要价。`None` = 没有可比的历史，降价判据因此不可用。"""

    auction_date: datetime | None = None
    surfaced_by_pref_change: bool = False
    """这一轮是因为偏好放宽才首次越线的（存量重评 lane）。"""
    reviewed: bool = False
    """你已经在看板上给过判断（打了 fit 或写了备注）。

    §5.2 的紧迫层要求「**尚未查看**」。系统能观察到的最接近的信号就是标注 ——
    它是你确实看过这套房子的唯一证据。这是一个推断，写出来是为了让它可被质疑，
    而不是藏在一个 `and not viewed` 里。
    """


def price_drop_pct(candidate: Candidate) -> float | None:
    """相对上次通知时的降幅。`None` = 没有可比的历史价格。

    返回正数表示降价 —— 与直觉一致，且让阈值比较不必带负号。
    """
    before, now = candidate.previous_asking_price, candidate.asking_price
    if not before or not now or before <= 0:
        return None
    return (before - now) / before


def scores_comparable(candidate: Candidate, state: NotificationState) -> bool:
    """上次通知时的分数还能不能和这次比。见模块 docstring 的 ⚠️ 段。

    **两个版本号都要查。** `rubric_version` 只解释得了 `value_score`；fit 现在
    由用户准则算出，改一条准则同样会让所有 fit 平移。任一不同，`+10` 这条判据
    就不可用 —— **只停用这一条，其余判据照常。**
    """
    return (
        state.last_notified_rubric_version == candidate.rubric_version
        and state.last_notified_criterion_set_version == candidate.criterion_set_version
    )


def is_urgent(candidate: Candidate, now: datetime, config: DigestConfig) -> bool:
    """够不够格进「即时/紧急」层。

    三个条件缺一不可：分数够高、拍卖临近、**你还没看过**。少了第三个，同一套房子
    会在拍卖前每天提醒一次，而你早就决定不去了。
    """
    if candidate.auction_date is None or candidate.reviewed:
        return False
    if max(candidate.fit_score, candidate.value_score) < config.urgent_score:
        return False
    days_away = (candidate.auction_date - now).days
    # 负数 = 拍卖已过。已经结束的拍卖不构成紧迫，只构成一条过期数据。
    return 0 <= days_away <= config.urgent_auction_days


def decide(
    candidate: Candidate,
    state: NotificationState | None,
    now: datetime,
    config: DigestConfig | None = None,
) -> NotifyDecision:
    """要不要通知这套房源。**纯函数** —— 不查库、不看时钟，`now` 由调用方传。

    判据的顺序即优先级：先看够不够格（阈值），再看安静期，最后逐条查「变了什么」。
    """
    config = config or DigestConfig()

    reason = _threshold_reason(candidate, config)
    if reason is None:
        return NotifyDecision(
            False,
            detail=(
                f"fit {candidate.fit_score:.0f} and value {candidate.value_score:.0f} are both "
                f"below the {config.fit_threshold:.0f} / {config.value_threshold:.0f} thresholds"
            ),
        )

    if is_urgent(candidate, now, config):
        # ⚠️ 紧迫层**绕过安静期**。这是唯一一处例外，理由是它本来就罕见
        # （门槛 85 分 + 五天内拍卖 + 没看过），而错过一次拍卖是不可逆的。
        return NotifyDecision(
            True,
            "urgent_auction",
            f"auction in {(candidate.auction_date - now).days if candidate.auction_date else 0} "
            f"days and you have not looked at it yet",
        )

    if state is None or state.last_notified_at is None:
        return NotifyDecision(True, reason, "first time it has crossed the threshold")

    quiet_until = state.last_notified_at + timedelta(days=config.quiet_days)
    if now < quiet_until:
        return NotifyDecision(
            False,
            detail=(
                f"last mentioned {(now - state.last_notified_at).days} days ago; "
                f"quiet for another {(quiet_until - now).days + 1}"
            ),
        )

    return _what_changed(candidate, state, reason, config)


def _threshold_reason(candidate: Candidate, config: DigestConfig) -> NotifyReason | None:
    """够格的理由。两轴独立，**fit 优先** —— 它是这个产品的主轴，
    而一套两轴都过线的房子在标题里说「符合你」比说「便宜」更有用。"""
    if candidate.fit_score >= config.fit_threshold:
        return "high_fit"
    if candidate.value_score >= config.value_threshold:
        return "good_value"
    return None


def _what_changed(
    candidate: Candidate,
    state: NotificationState,
    reason: NotifyReason,
    config: DigestConfig,
) -> NotifyDecision:
    """安静期已过，且仍然够格 —— 但只有**变了**才值得再说一次。"""
    drop = price_drop_pct(candidate)
    if drop is not None and drop >= config.price_drop_pct:
        return NotifyDecision(
            True, "price_drop", f"asking price is down {drop:.1%} since last time"
        )

    if reason != state.last_notified_reason:
        # 新的理由类别 —— 原本因为「符合你」通知，现在它也变划算了。
        # 这是一条关于房子的新信息，不是同一件事说第二遍。
        return NotifyDecision(
            True, reason, f"now qualifies as {reason}, previously {state.last_notified_reason}"
        )

    if not scores_comparable(candidate, state):
        # 分数不可比，而其余判据都不成立 —— 唯一诚实的选择是不打扰。
        # 把它当成「变好了」会让每次改 rubric 都变成一次全量通知。
        return NotifyDecision(
            False,
            detail=(
                f"scores were set under rubric {state.last_notified_rubric_version}, now "
                f"{candidate.rubric_version} — the +{config.material_score_gain:.0f} test does "
                f"not apply across versions, and nothing else changed"
            ),
        )

    gain = max(
        candidate.fit_score - (state.last_notified_fit or 0),
        candidate.value_score - (state.last_notified_value or 0),
    )
    if gain >= config.material_score_gain:
        return NotifyDecision(True, reason, f"score is up {gain:.0f} points since last time")

    return NotifyDecision(False, detail=f"nothing material changed (best move {gain:+.0f} points)")
