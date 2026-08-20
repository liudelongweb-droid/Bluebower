"""§5.1.4 失效查询 —— 声明式，不用事件驱动入队。

**为什么不事件驱动**（偏好一变就塞几百条重评消息）：
  1. **幂等** —— 失效是**状态**而非**事件**。崩溃、重启、跑两次都无所谓；
     事件驱动一旦丢消息，那套房永久停在旧分数上而你不会发现。
  2. **多重失效自然合并** —— 偏好变了且季度数据也落地了 ⇒ 一条记录同时命中两维，
     跳过集自动取交集，不必处理「两个重评事件撞在一起」。
  3. **不用入队几千条消息。**
  4. **「哪一维失效」直接推导出「跳过哪些阶段」。**
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from bluebower_contracts import Lane, ReusePlan, StaleCandidate

from .db import SqlConn

# 时间戳判失效、版本号做归因。GREATEST 在 Postgres 里会跳过 NULL，
# 所以缺市场基线（新 suburb）不会让整行失效判断变成 NULL。
STALENESS_SQL = """
WITH inputs AS (
  SELECT l.id                AS listing_id,
         p.changed_at        AS pref_at,
         b.published_at      AS baseline_at,
         r.changed_at        AS rubric_at,
         c.changed_at        AS criteria_at,
         s.snapshot_at       AS listing_at,
         s.id                AS snapshot_id
  FROM listing l
  JOIN LATERAL (
        SELECT id, snapshot_at FROM listing_snapshot
        WHERE listing_id = l.id ORDER BY snapshot_at DESC LIMIT 1
  ) s ON TRUE
  LEFT JOIN LATERAL (
        SELECT published_at FROM market_baseline
        WHERE suburb = l.suburb AND property_type = l.property_type
        ORDER BY published_at DESC LIMIT 1
  ) b ON TRUE
  -- 偏好与准则集都取**这个用户的**最新一版。rubric 是共享的（估值方法由运维
  -- 调、按版本做 eval 归因），所以它不带 user_id。
  CROSS JOIN (SELECT changed_at FROM user_preference
               WHERE user_id = $4 ORDER BY version DESC LIMIT 1) p
  CROSS JOIN (SELECT changed_at FROM valuation_rubric  ORDER BY changed_at DESC LIMIT 1) r
  -- ⚠️ **LEFT JOIN，不是 CROSS JOIN。** 准则集是可选的（`current_criteria()` 返回
  -- None 是合法状态，见 routers/preferences）。用 CROSS JOIN 的话，没配准则的部署
  -- 会让这个子查询为空，进而**整张失效表变空** —— 表现是「worker 每次都说没有候选」，
  -- 而不是任何一处报错。GREATEST 会跳过 NULL，所以 criteria_at 为空不影响其余维度。
  LEFT JOIN LATERAL (
        SELECT changed_at FROM criterion_set
         WHERE user_id = $4 ORDER BY version DESC LIMIT 1
  ) c ON TRUE
  -- ③ **候选 = 被收藏过的房源**，不是表里的全部。
  --
  -- 这一条是随浏览器扩展加上的，它推翻了原设计的一个前提。§3.1 设想的采集是
  -- collector 按搜索条件去拉房源 —— **系统决定什么进库**，于是「在 listing 表里」
  -- 与「是候选」是同一件事，这里只需判状态与硬过滤。
  --
  -- 扩展把前提反过来了：进库的是用户**浏览过的一切**。浏览是探索性的，扫一眼
  -- 不等于想让它花钱跑 triage + research + valuation。实测一天的正常使用就攒下
  -- 13 条候选，其中只有 1 条是真的收藏了的。
  --
  -- 收藏是明确意图，所以它是候选集的定义。取消收藏的（status='removed'）也排除：
  -- 那正是"我不要这条了"。
  --
  -- ⚠️ `fav.user_id = $4` 不是可省的：不带它就是「任何人收藏过」，于是会拿 A 的
  -- 偏好去评 B 收藏的房子 —— 而这不会报错，只会安静地记在 A 名下、花 A 的额度。
  JOIN favorite fav ON fav.listing_id = l.id AND fav.status = 'active'
                   AND fav.user_id = $4
  WHERE l.status = 'still_listed'                    -- ① 状态过滤（§5.1.3）
    AND p.changed_at < now() - $1::interval          -- ② debounce（§5.1.1）
)
SELECT i.listing_id,
       v.scored_at IS NULL                                    AS never_scored,
       COALESCE(v.scored_at < i.listing_at,  FALSE)            AS listing_stale,
       COALESCE(v.scored_at < i.pref_at,     FALSE)            AS pref_stale,
       COALESCE(v.scored_at < i.baseline_at, FALSE)            AS baseline_stale,
       COALESCE(v.scored_at < i.rubric_at,   FALSE)            AS rubric_stale,
       COALESCE(v.scored_at < i.criteria_at, FALSE)            AS criteria_stale,
       COALESCE(v.scored_at < now() - $2::interval, FALSE)     AS ttl_expired,
       EXTRACT(EPOCH FROM (
           now() - GREATEST(i.pref_at, i.baseline_at, i.rubric_at, i.criteria_at, i.listing_at)
       )) / 3600.0                                            AS stale_for_hours
FROM inputs i
-- ⚠️ 比的是**这个用户的**分数。不带 user_id 的话，A 已经评过的房源会让 B 看起来
-- 「不 stale」—— B 从此拿不到自己的分数，而且没有任何报错。
LEFT JOIN listing_valuation v ON v.listing_id = i.listing_id AND v.user_id = $4
WHERE v.scored_at IS NULL
   OR v.scored_at < GREATEST(i.pref_at, i.baseline_at, i.rubric_at, i.criteria_at, i.listing_at)
   OR v.scored_at < now() - $2::interval
ORDER BY stale_for_hours DESC NULLS FIRST
LIMIT $3
"""


@dataclass(frozen=True, slots=True)
class StalenessConfig:
    debounce: timedelta = timedelta(minutes=10)
    """§9 的偏好编辑是**权重滑块**，拖动会在几分钟内产生十几次变更。
    事件驱动会为每个中间态各烧一次钱；这里一行 WHERE 条件就解决了。"""
    score_ttl: timedelta = timedelta(days=30)
    """兜底：四个维度都没变但世界变了。没有 TTL，长期挂牌且输入未变的房源
    会永久停在首次评分上。"""
    backfill_limit: int = 200
    """存量 lane 每轮取 top N，不追求一轮补完。"""


async def find_stale(
    conn: SqlConn, user_id: str, cfg: StalenessConfig | None = None
) -> list[StaleCandidate]:
    """这条查询用 raw SQL —— ORM 表达 LATERAL + GREATEST 得不偿失。

    ⚠️ 两个 interval 参数**直接传 `timedelta`**，不要转成 `'600 seconds'` 这类字符串。
    SQL 里的 `$1::interval` 让 asyncpg 把参数类型推断为 interval，而它走二进制协议、
    原生编码 `datetime.timedelta`；喂字符串会得到
    `DataError: 'str' object has no attribute 'days'`（那是 psycopg 的文本协议写法）。
    """
    cfg = cfg or StalenessConfig()
    rows = await conn.fetch(
        STALENESS_SQL,
        cfg.debounce,
        cfg.score_ttl,
        cfg.backfill_limit,
        user_id,
    )

    out: list[StaleCandidate] = []
    for row in rows:
        plan = ReusePlan.from_staleness(
            never_scored=row["never_scored"],
            listing_stale=row["listing_stale"],
            pref_stale=row["pref_stale"],
            baseline_stale=row["baseline_stale"],
            rubric_stale=row["rubric_stale"],
            criteria_stale=row["criteria_stale"],
            ttl_expired=row["ttl_expired"],
            stale_for_hours=row["stale_for_hours"],
        )
        # never_scored / listing_stale ⇒ 增量 lane（时间敏感）；其余是背景补齐
        lane = Lane.INCREMENTAL if plan.reason in ("new", "listing_changed") else Lane.BACKFILL
        out.append(StaleCandidate(listing_id=row["listing_id"], lane=lane, plan=plan))
    return out


def sort_for_dispatch(candidates: list[StaleCandidate]) -> list[StaleCandidate]:
    """§3.1.4 第 ❸ 步：**lane 优先 → lane 内按 stale_for DESC**。

    ⚠️ 顺序不能颠倒。增量（NEW / PRICE_DROP）是时间敏感的 —— 墨尔本是拍卖市场，
    好房源数天内即有 offer；存量重评不是。一次偏好放宽可能产生比日常批次大
    10–40 倍的重评集合，若不分 lane，偏好变更第二天上架的新房源会排在
    数百个陈旧重评之后。`DEFERRED_BUDGET` 的「优先处理」只在**同 lane 内**成立。
    """
    return sorted(
        candidates,
        key=lambda c: (
            0 if c.lane is Lane.INCREMENTAL else 1,
            -(c.plan.stale_for_hours or 0.0),
        ),
    )
