"""失效查询与派发顺序。design.md §5.1.4 / §3.1.4。

**这个模块错起来不报错，只是候选集悄悄变空**，而表现是「worker 每次都说没有候选」——
一个看起来像「没有新东西」的正常状态。整条链上没有任何一层会说「查询写坏了」。

查询本身要连库才能跑（那是集成测试的事），但它最容易出错的两处不需要数据库：

  · SQL 里那几条**结构性**约定 —— 哪个 join 是 LEFT、有没有状态过滤。
    模块注释专门记了 `criterion_set` 用 CROSS JOIN 会让整张表变空，
    那正是一条只要有人「顺手统一一下写法」就会重犯的错。
  · 拿到行之后的**派发顺序** —— 纯函数，而它决定的是「偏好一改，第二天上架的
    新房源会不会排在几百个存量重评后面」。
"""

from __future__ import annotations

from bluebower_contracts import Lane, ReusePlan, StaleCandidate
from bluebower_memory.staleness import STALENESS_SQL, StalenessConfig, sort_for_dispatch


def _candidate(listing_id: str, lane: Lane, stale_for_hours: float) -> StaleCandidate:
    return StaleCandidate(
        listing_id=listing_id,
        lane=lane,
        plan=ReusePlan(
            reuse_divergence=False,
            reuse_research=False,
            reason="new",
            stale_for_hours=stale_for_hours,
        ),
    )


# ══════════════════════════════════════════ 派发顺序


def test_lane_beats_staleness() -> None:
    """**顺序不能颠倒。** 墨尔本是拍卖市场，新房源数天内就有 offer；存量重评不是。
    一次偏好放宽可能产生比日常批次大 10–40 倍的重评集合 —— 不分 lane 的话，
    偏好变更第二天上架的新房源会排在几百个陈旧重评之后。"""
    ordered = sort_for_dispatch(
        [
            _candidate("old-backfill", Lane.BACKFILL, 999.0),
            _candidate("fresh-incremental", Lane.INCREMENTAL, 0.5),
        ]
    )
    assert [c.listing_id for c in ordered] == ["fresh-incremental", "old-backfill"]


def test_within_a_lane_the_stalest_goes_first() -> None:
    ordered = sort_for_dispatch(
        [
            _candidate("recent", Lane.BACKFILL, 10.0),
            _candidate("ancient", Lane.BACKFILL, 500.0),
            _candidate("middling", Lane.BACKFILL, 100.0),
        ]
    )
    assert [c.listing_id for c in ordered] == ["ancient", "middling", "recent"]


def test_a_missing_staleness_duration_sorts_last_not_first() -> None:
    """`stale_for_hours` 为 None 时按 0 处理。当成「无穷旧」的话，一条缺时间戳的
    记录会永远插队到最前面，而它恰恰是我们知道得最少的那一条。"""
    unknown = StaleCandidate(
        listing_id="unknown",
        lane=Lane.BACKFILL,
        plan=ReusePlan(reuse_divergence=False, reuse_research=False, reason="new"),
    )
    ordered = sort_for_dispatch([unknown, _candidate("known", Lane.BACKFILL, 5.0)])
    assert [c.listing_id for c in ordered] == ["known", "unknown"]


def test_sorting_does_not_mutate_the_input() -> None:
    """调用方（Orchestrator）在排序之后还会用原列表统计 —— 就地排序会让
    「这一轮取了哪些」与「按什么顺序跑的」变成同一个对象的两种读法。"""
    given = [_candidate("a", Lane.BACKFILL, 1.0), _candidate("b", Lane.INCREMENTAL, 1.0)]
    sort_for_dispatch(given)
    assert [c.listing_id for c in given] == ["a", "b"]


# ══════════════════════════════════════════ SQL 的结构性约定


def test_criterion_set_is_left_joined() -> None:
    """**准则集是可选的**（`current_criteria()` 返回 None 是合法状态）。

    写成 CROSS JOIN 的话，没配准则的部署会让子查询为空 ⇒ **整张失效表变空** ⇒
    worker 每轮都说没有候选，而且不报任何错。模块注释专门记了这一条，
    这条测试是它的执行版本。
    """
    tail = STALENESS_SQL[STALENESS_SQL.index("criterion_set") - 200 :]
    assert "LEFT JOIN LATERAL" in tail.split("criterion_set")[0].upper()


def test_preference_and_rubric_are_cross_joined() -> None:
    """偏好与 rubric **不是**可选的：没有它们就没有评分标准，此时返回空候选集
    是对的。两者与 criterion_set 的区别正是 LEFT / CROSS 的分界。"""
    head = STALENESS_SQL[: STALENESS_SQL.index("criterion_set")]
    assert "CROSS JOIN (SELECT changed_at FROM user_preference" in head
    assert "CROSS JOIN (SELECT changed_at FROM valuation_rubric" in head


def test_only_live_listings_are_considered() -> None:
    """已成交/已撤下的房源不该被重评 —— 它们不可行动，重评一次就是纯烧钱。
    （成交价仍然要能录进来，那条路走的是看板，不是这里。）"""
    assert "l.status = 'still_listed'" in STALENESS_SQL


def test_debounce_and_ttl_are_bound_parameters() -> None:
    """两个 interval 必须是绑定参数而不是拼进字符串 —— 拼字符串在 asyncpg 的
    二进制协议下会得到 `DataError: 'str' object has no attribute 'days'`，
    而那条错误信息完全指不向真正的原因。"""
    assert "$1::interval" in STALENESS_SQL
    assert "$2::interval" in STALENESS_SQL


def test_defaults_debounce_the_slider_and_cap_the_backfill() -> None:
    """偏好页是权重滑块，拖一次会产生十几次变更。没有 debounce 的话，
    每个中间态都会触发一轮重评 —— 而它们全都会被下一次拖动作废。"""
    cfg = StalenessConfig()
    assert cfg.debounce.total_seconds() >= 60
    assert cfg.score_ttl.days >= 7
    assert cfg.backfill_limit > 0


def test_only_favourited_listings_are_candidates() -> None:
    """候选集由**意图**定义，不由「在表里」定义。

    §3.1 原本设想的采集是 collector 按搜索条件去拉房源 —— 系统决定什么进库，
    于是"在 listing 表里"与"是候选"是同一件事。浏览器扩展把这个前提反过来了：
    进库的是用户浏览过的一切，而扫一眼不等于想让它花钱跑一遍主流程。

    实测一天的正常使用攒下 13 条候选，其中只有 1 条是真的收藏了的 —— 另外 12 条
    会被照常评估，而且不报任何错。
    """
    assert "JOIN favorite fav ON fav.listing_id = l.id" in STALENESS_SQL


def test_removed_favourites_are_excluded() -> None:
    """取消收藏 = 「我不要这条了」。软删除保留了那一行（它是负向信号），
    所以这里必须显式判 `active`，否则取消掉的会照样被重评。"""
    assert "fav.status = 'active'" in STALENESS_SQL
