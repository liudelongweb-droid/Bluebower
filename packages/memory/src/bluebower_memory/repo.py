"""仓储层 —— 领域表的读写。外层循环与节点只通过这里碰数据库。"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from bluebower_contracts import (
    MAX_ECHOES,
    CriterionAssessment,
    CriterionSet,
    FavoriteStatus,
    FeedbackEcho,
    FeedbackNote,
    FeedbackVerdict,
    LabelledListing,
    Lane,
    ListingStatus,
    MarketContext,
    NormalizedListing,
    PropertyType,
    ResearchReport,
    TerminalState,
    UserPreference,
    ValuationResult,
    ValuationRubric,
)

from .db import LOCK_CLASS_RESEARCH, reset_scope, scope_to_user

if TYPE_CHECKING:
    import asyncpg


class Repo:
    """薄封装。刻意用 asyncpg 直连而非 ORM session：

    这一层的查询多是聚合与 LATERAL（run_cost、失效查询、precision@10），
    ORM 表达它们得不偿失。ORM 模型（models.py）的价值在迁移与 schema 定义。
    """

    def __init__(self, pool: asyncpg.Pool, *, user_id: str | None = None) -> None:
        self._pool = pool
        self._user_id = user_id

    @property
    def user_id(self) -> str:
        """当前操作属于谁。没绑用户就调按人分的方法 —— **直接抛错**。

        这是刻意的设计选择。另一种做法是给八个方法各加一个 `user_id` 参数，但
        漏掉一处不会有任何反应：查询照样返回结果，只是那是别人的数据。绑在对象上
        之后，"忘了指定用户"从一次静默串数据变成一次异常。

        应用层的保险到此为止；数据库层的那道在 `_acquire` 里 —— 绑了用户的 Repo
        会把连接切到 `bluebower_app` 角色并设上 `app.user_id`，于是漏写 WHERE 的
        后果是"查不到"，而不是"查到别人的"（迁移 0015）。
        """
        if self._user_id is None:
            raise RuntimeError(
                "这个查询按用户区分，但 Repo 是不带用户构造的。"
                " 用 repo.for_user(<id>) 取一个绑定了用户的实例。"
            )
        return self._user_id

    def for_user(self, user_id: str) -> Repo:
        """同一个连接池，绑定到某个用户。共享的读（房源、调研、市场基线）不受影响。"""
        return Repo(self._pool, user_id=user_id)

    @asynccontextmanager
    async def acquire(self) -> AsyncGenerator[Any]:
        """给需要跑自定义 SQL 的调用方（如 §5.1.4 的失效查询）一个公开入口。

        不让外部碰 `_pool` —— 否则连接生命周期的责任就散到调用方去了。

        产出类型只能是 `Any`：asyncpg 的 `pool.acquire()` 在当前 stub 下产出
        `PoolConnectionProxy | Unknown`，而 `PoolConnectionProxy` 是靠 `__getattr__`
        转发到 `Connection` 的动态代理 —— 它在**运行时**满足 `SqlConn`，
        但静态上证不了。

        设计价值仍在 —— **消费侧**标 `SqlConn`（见 `find_stale`），
        于是 `staleness.py` 不依赖 asyncpg 的内部类型层次，且测试可塞假连接。
        """
        async with self._acquire() as conn:
            yield conn

    @asynccontextmanager
    async def _acquire(self) -> AsyncGenerator[Any]:
        """取一条连接，**绑了用户就顺手把 RLS 的归属设上**（迁移 0015）。

        放在这一层而不是每个方法里：这个类有二十来处取连接，逐个记得设一次是
        「漏掉一处不会报错」的那种要求 —— 而 RLS 存在的理由正是消灭这一类。

        没绑用户时不切角色，仍以 owner 身份跑，策略不生效。那是给系统路径用的
        （eval、脚本、worker 找「谁有待办」），它们本来就跨用户。
        """
        async with self._pool.acquire() as conn:
            if self._user_id is None:
                yield conn
                return
            await scope_to_user(conn, self._user_id)
            try:
                yield conn
            finally:
                await reset_scope(conn)

    # ══════════════════════════════════════════════ 预算（§3.1.4 控制路径）
    async def run_cost(self, run_id: str) -> float:
        """从 trace 表读累计花费。

        ⚠️ 调用前必须先 `await span_processor.flush()` —— 否则读到的是尚未落库的
        陈旧花费。这是 trace 承担 usage metering 角色的直接后果（§6.1）。
        """
        async with self._acquire() as conn:
            value = await conn.fetchval(
                """
                SELECT COALESCE(SUM((attributes->>'bluebower.cost.usd')::float8), 0)
                FROM trace_span
                WHERE run_id = $1 AND attributes ? 'bluebower.cost.usd'
                """,
                run_id,
            )
        return float(value or 0.0)

    async def user_spend_since(self, since: datetime) -> float:
        """这个用户从 `since` 起累计花了多少。配额的读数。

        与 `run_cost` 的区别是问题不同：`run_cost` 问"这一轮花了多少"，是失控保险；
        这个问"这个人今天花了多少"，是产品护栏。两者都要留 —— 只有后者的话，
        一次死循环能在一天内烧光额度而中途没有任何刹车。

        ⚠️ 同样要先 `flush()`，理由与 `run_cost` 相同。
        """
        async with self._acquire() as conn:
            value = await conn.fetchval(
                """
                SELECT COALESCE(SUM((attributes->>'bluebower.cost.usd')::float8), 0)
                FROM trace_span
                WHERE user_id = $1 AND started_at >= $2
                  AND attributes ? 'bluebower.cost.usd'
                """,
                self.user_id,
                since,
            )
        return float(value or 0.0)

    # ══════════════════════════════════════════════ 终态（§3.1.2）
    async def terminal_listing_ids(self, preference_version: int) -> set[str]:
        """粗粒度恢复：一行 SQL 跳过已完成候选，**零成本且不依赖 checkpointer**。

        「跑到 40/47 被杀不重付前 40 条」由这一级保证；LangGraph 的 checkpoint
        只是在此之上再省下一个候选内部的重复开销。

        注意 `preference_version` 条件：终态是相对偏好版本终止的，不是绝对终止 ——
        偏好放宽后 `SKIPPED_HARD_FILTER` 的房源必须被重新考虑。
        """
        async with self._acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT listing_id FROM candidate_state
                WHERE user_id = $3
                  AND preference_version = $1
                  AND state = ANY($2::text[])
                """,
                preference_version,
                [
                    TerminalState.SCORED,
                    TerminalState.SKIPPED_HARD_FILTER,
                    TerminalState.SCORED_DEGRADED,
                ],
                self.user_id,
            )
        return {r["listing_id"] for r in rows}

    async def mark_state(
        self,
        listing_id: str,
        state: TerminalState,
        *,
        run_id: str,
        preference_version: int,
        lane: Lane = Lane.INCREMENTAL,
        detail: str | None = None,
    ) -> None:
        async with self._acquire() as conn:
            await conn.execute(
                """
                INSERT INTO candidate_state
                    (listing_id, user_id, preference_version, run_id, state, lane,
                     updated_at, detail)
                VALUES ($1,$8,$2,$3,$4,$5,$6,$7)
                ON CONFLICT (listing_id, user_id, preference_version) DO UPDATE
                SET state = EXCLUDED.state,
                    run_id = EXCLUDED.run_id,
                    lane = EXCLUDED.lane,
                    updated_at = EXCLUDED.updated_at,
                    detail = EXCLUDED.detail,
                    retry_count = candidate_state.retry_count
                                  + CASE WHEN EXCLUDED.state = 'FAILED' THEN 1 ELSE 0 END
                """,
                listing_id,
                preference_version,
                run_id,
                state.value,
                lane.value,
                datetime.now(UTC),
                detail,
                self.user_id,
            )

    # ══════════════════════════════════════════════ 评估输入
    async def current_preference(self) -> UserPreference:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT version, changed_at, payload FROM user_preference "
                "WHERE user_id = $1 ORDER BY version DESC LIMIT 1",
                self.user_id,
            )
        if row is None:
            raise LookupError(f"user {self.user_id} has no preference — set one before running")
        return UserPreference.model_validate(
            {**row["payload"], "version": row["version"], "changed_at": row["changed_at"]}
        )

    async def coordinates_for(self, listing_ids: list[str]) -> dict[str, tuple[float, float]]:
        """批量取坐标。**一次查询，不是一房源一次。**

        路由是按元素计费的矩阵查询，必须整批一起发；那就要求坐标也整批拿到。
        缺坐标的房源不在返回值里 —— 调用方据此把 proximity / within_zone 记成
        `UNKNOWN`，而不是拿一个假坐标去算。
        """
        if not listing_ids:
            return {}
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, latitude, longitude FROM listing "
                "WHERE id = ANY($1::text[]) AND latitude IS NOT NULL AND longitude IS NOT NULL",
                listing_ids,
            )
        return {r["id"]: (float(r["latitude"]), float(r["longitude"])) for r in rows}

    async def still_candidates(self, listing_ids: list[str]) -> set[str]:
        """这些房源里，**现在仍然算候选**的那些：还收藏着，而且还在售。

        队列项是一次请求，而请求与执行之间隔着时间（`DELIVERY_DELAY` 20 秒，加上
        排队），这中间两件事都可能变：

          取消收藏  API 会删掉待投递的行，但那条消息可能丢（扩展被关掉、网络断了）
          房子卖了  已售房源不该再评分 —— 它买不到了，而每轮要花约 $0.20

        存量 lane 的失效查询本来就有这两个条件（`JOIN favorite … status='active'`
        与 `WHERE l.status = 'still_listed'`）。增量 lane 此前只查了前者，于是
        「收藏一套已售房源」会照跑一整条流水线 —— 两条 lane 对「什么是候选」的
        定义必须是同一个（§5.1.4）。
        """
        if not listing_ids:
            return set()
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT f.listing_id FROM favorite f"
                " JOIN listing l ON l.id = f.listing_id"
                " WHERE f.user_id = $1 AND f.status = $2 AND l.status = $3"
                "   AND f.listing_id = ANY($4::text[])",
                self.user_id,
                FavoriteStatus.ACTIVE.value,
                ListingStatus.STILL_LISTED.value,
                listing_ids,
            )
        return {r["listing_id"] for r in rows}

    async def coordinates_for_address(self, address: str) -> tuple[float, float] | None:
        """按**地址**取坐标 —— 调研工具用。

        工具的参数是地址而不是 listing_id：那是模型在 prompt 里看得见的东西，
        而 listing_id 不是。地址来自同一张表，所以先精确匹配；再退一步做去空白的
        不区分大小写匹配，因为模型偶尔会把地址重排成 `35 Douglas St, Ashwood`。
        两次都没中就返回 None，由调用方决定要不要去 geocode。
        """
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT latitude, longitude FROM listing"
                " WHERE (address = $1 OR lower(btrim(address)) = lower(btrim($1)))"
                "   AND latitude IS NOT NULL AND longitude IS NOT NULL"
                " LIMIT 1",
                address,
            )
        return (float(row["latitude"]), float(row["longitude"])) if row else None

    async def addresses_without_coordinates(self, listing_ids: list[str]) -> dict[str, str]:
        """缺坐标的那些房源的**完整地址**，供地理编码补齐。

        `address` 而不是 `suburb + shortAddress` 拼出来的：库里存的就是 REA 的
        `fullAddress`，含州与邮编，正是地理编码器最好用的形式。
        """
        if not listing_ids:
            return {}
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, address FROM listing "
                "WHERE id = ANY($1::text[]) AND (latitude IS NULL OR longitude IS NULL)",
                listing_ids,
            )
        return {r["id"]: r["address"] for r in rows}

    async def save_coordinates(self, points: dict[str, tuple[float, float]]) -> None:
        """把补到的坐标写回 `listing`。

        ⚠️ **只填空，不覆盖**（`WHERE latitude IS NULL`）。REA 自己的 geocode 来自
        房源登记，比按地址匹配出来的更可信；一次并发或重跑不该让它被地理编码的
        结果替换掉。

        坐标落在 `listing` 而不是 `listing_snapshot`：它是房子的固有属性，不是
        会变的挂牌内容。副作用是补坐标**不会**触发失效重评 —— 所以补齐必须发生在
        评分**之前**（见 `derive_facts`），否则那条房源会永远停在缺一半权重的分数上。
        """
        if not points:
            return
        async with self._acquire() as conn:
            await conn.executemany(
                "UPDATE listing SET latitude = $2, longitude = $3 "
                "WHERE id = $1 AND (latitude IS NULL OR longitude IS NULL)",
                [(lid, lat, lon) for lid, (lat, lon) in points.items()],
            )

    async def listings_missing_land_size(self, listing_ids: list[str]) -> list[str]:
        """这些房源里，还缺土地面积的那些。

        `land` 准则的权重仅次于通勤，而 REA 的 `propertySizes.land` 经常是 null
        （实测 6 条缺 1 条，结果页那 24 条更是全缺）。缺了它这条准则判 UNKNOWN、
        退出加权分母 —— 分数看起来完全正常，只是少了三成权重。
        """
        if not listing_ids:
            return []
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT id FROM listing WHERE id = ANY($1::text[]) AND land_size_sqm IS NULL",
                listing_ids,
            )
        return [r["id"] for r in rows]

    async def save_land_sizes(self, sizes: dict[str, int]) -> None:
        """把补到的土地面积写回 `listing`。

        ⚠️ **只填空，不覆盖**（`WHERE land_size_sqm IS NULL`），与 `save_coordinates`
        同一个理由：结构化字段里已有的值来自房源登记，比事后补的更可信。

        同样落在 `listing` 而不是快照上，所以补齐**不会**触发失效重评 ——
        必须发生在评分之前。
        """
        if not sizes:
            return
        async with self._acquire() as conn:
            await conn.executemany(
                "UPDATE listing SET land_size_sqm = $2 WHERE id = $1 AND land_size_sqm IS NULL",
                list(sizes.items()),
            )

    async def current_criteria(self) -> CriterionSet | None:
        """当前准则集。**没有配置时返回 None 而不是抛错。**

        与 `current_preference` 的行为刻意不同：偏好是系统运行的前提（缺了连硬过滤
        都做不了），而准则是叠加在上面的打分机制。既有部署没有准则集也应当照常跑完
        一轮，只是不产出准则判定 —— 让新功能的缺席变成致命错误是没有道理的。
        """
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT version, changed_at, payload FROM criterion_set "
                "WHERE user_id = $1 ORDER BY version DESC LIMIT 1",
                self.user_id,
            )
        if row is None:
            return None
        return CriterionSet.model_validate(
            {
                "version": row["version"],
                "changed_at": row["changed_at"],
                "criteria": row["payload"],
            }
        )

    async def save_assessments(
        self,
        listing_id: str,
        assessments: list[CriterionAssessment],
        *,
        run_id: str,
        criterion_set_version: int,
    ) -> None:
        """写入一个房源的全部准则判定。

        **先删后插**：判定是「这一版准则对这个房源的当前结论」，不是 append-only 的
        事件流。同一准则集版本下重跑应当覆盖而非堆积 —— 否则 `GROUP BY criterion_key`
        的覆盖率统计会把同一条准则数很多遍。跨版本的历史由
        `criterion_set_version` 区分，仍然留着。
        """
        if not assessments:
            return
        now = datetime.now(UTC)
        rows = [
            (
                listing_id,
                run_id,
                criterion_set_version,
                item.criterion_key,
                item.verdict.value,
                item.score,
                item.evidence,
                now,
                self.user_id,
            )
            for item in assessments
        ]
        async with self._acquire() as conn, conn.transaction():
            # ⚠️ 删除必须也按用户收紧 —— 少了这个条件，A 重跑一遍会把 B 对同一
            # 套房、同一版准则的判定一起删掉，而且不会有任何报错。
            await conn.execute(
                "DELETE FROM criterion_assessment "
                "WHERE listing_id = $1 AND criterion_set_version = $2 AND user_id = $3",
                listing_id,
                criterion_set_version,
                self.user_id,
            )
            await conn.executemany(
                """
                INSERT INTO criterion_assessment (
                    listing_id, run_id, criterion_set_version, criterion_key,
                    verdict, score, evidence, assessed_at, user_id
                ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                """,
                rows,
            )

    # ══════════════════════════════════════════════ 反馈回路（§5.5）
    async def recent_feedback(self, limit: int = 40) -> list[FeedbackNote]:
        """最近 N 条**带理由**的反馈 —— 主题归纳的输入。

        ## 三个筛选条件各挡掉一类噪音

        `reason` 非空：不带理由的喜欢/跳过在归纳里毫无用处（模型无从知道你为什么
        喜欢它），但它们在库里是多数 —— 看板上点一下就是一行。

        `limit` + 倒序：偏好会漂移。半年前「地大就好」和上个月「离父母近」都是
        真实的，但把它们等量齐观地喂进去，模型会归纳出一个从没存在过的、两者
        平均出来的人。

        **不 DISTINCT**：同一套房子被说过两次「地太小」就是两次 —— 那是同一个
        判断被重复确认，正是 `MIN_OCCURRENCES` 要数的东西。

        ⚠️ 走 `_acquire`，所以绑了用户就受 RLS 约束。**反馈是按人的，跨用户归纳
        没有意义** —— 别人的「地太小」说的是别人的地。
        """
        async with self._acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT listing_id, verdict, reason, created_at
                FROM feedback
                WHERE user_id = $1 AND reason IS NOT NULL AND btrim(reason) <> ''
                ORDER BY created_at DESC
                LIMIT $2
                """,
                self.user_id,
                limit,
            )
        return [
            FeedbackNote(
                listing_id=row["listing_id"],
                verdict=FeedbackVerdict(row["verdict"]),
                reason=row["reason"],
                created_at=row["created_at"].isoformat(),
            )
            for row in rows
        ]

    async def similar_feedback(
        self, listing_id: str, *, limit: int = MAX_ECHOES
    ) -> list[FeedbackEcho]:
        """这个人对**很像的房子**说过什么。design.md §5.6，全文检索基线。

        ## 为什么是 Postgres 自带的全文检索

        原计划是 pg_trgm，实测它在 Azure Database for PostgreSQL 上没有被 allow-list
        （放开要去门户改 `azure.extensions`）—— 也就是说那条「零凭据」的路其实带着
        一个基础设施前提。`to_tsvector` / `ts_rank` 属于核心，不需要任何扩展。
        完整的理由见 `bluebower_contracts.history` 的模块 docstring。

        ## 查询怎么读

        `plainto_tsquery` 把一整篇文案变成一串 **AND**，那样什么都匹配不上。所以这里
        先把目标文案切成词位（`unnest(to_tsvector(...))`），再用 `|` 拼成一个 OR 查询 ——
        于是 `ts_rank` 打的分就是「两篇文案的词面重合有多少」。

        `quote_literal` 不能省：词位里可能带引号或撇号（`owner's`），直接拼进
        tsquery 就是一次语法错误，而且那是可以由中介文案触发的。

        ## 一套房只带最近的那一条反馈

        `feedback` 是追加式的，同一套房可以先 skipped 后 liked（见 listings.py）。
        全带上会让一套房子在 prompt 里出现两次，且两次说的是相反的话 ——
        `DISTINCT ON (listing_id)` 取最近那条，与看板卡片的取法一致。

        ## 文案在快照上，不在 listing 上

        `description` 属于 `listing_snapshot`（中介改文案是常态，快照是 append-only
        的历史）。所以两侧都要 LATERAL 到最近一条快照 —— 目标房源一次，候选各一次。

        ## 候选池小到不需要索引

        只在**这个人给过反馈的房源**里找 —— 那通常是几十行，多也就几百。
        `ts_rank` 是顺序扫描，在这个量级上是微秒级；建 GIN 索引要维护成本，
        换来的是一个量不到的加速。

        ⚠️ `rank > 0` 这个下限很低（一个词位重合就过），刻意如此：这是基线，它的
        任务是产出第一组消融数字，而不是精确。分数一起返回，让 prompt 那边能说
        「这条只是勉强算像」。
        """
        async with self._acquire() as conn:
            rows = await conn.fetch(
                """
                WITH target AS (
                    SELECT to_tsvector('english', coalesce(s.description, '')) AS lexemes
                    FROM listing_snapshot s
                    WHERE s.listing_id = $2
                    ORDER BY s.snapshot_at DESC LIMIT 1
                ),
                query AS (
                    SELECT string_agg(quote_literal(lexeme), ' | ') AS text
                    FROM unnest((SELECT lexemes FROM target))
                ),
                judged AS (
                    SELECT DISTINCT ON (f.listing_id)
                           f.listing_id, f.verdict, f.reason, f.created_at
                    FROM feedback f
                    WHERE f.user_id = $1
                      AND f.listing_id <> $2
                      AND f.reason IS NOT NULL AND btrim(f.reason) <> ''
                    ORDER BY f.listing_id, f.created_at DESC
                )
                SELECT l.id, l.address, j.verdict, j.reason,
                       ts_rank(
                           to_tsvector('english', coalesce(s.description, '')),
                           (SELECT text FROM query)::tsquery
                       ) AS rank
                FROM judged j
                JOIN listing l ON l.id = j.listing_id
                JOIN LATERAL (
                    SELECT description FROM listing_snapshot
                    WHERE listing_id = l.id ORDER BY snapshot_at DESC LIMIT 1
                ) s ON TRUE
                WHERE (SELECT text FROM query) IS NOT NULL
                  AND ts_rank(
                          to_tsvector('english', coalesce(s.description, '')),
                          (SELECT text FROM query)::tsquery
                      ) > 0
                ORDER BY rank DESC, j.created_at DESC
                LIMIT $3
                """,
                self.user_id,
                listing_id,
                limit,
            )
        return [
            FeedbackEcho(
                listing_id=row["id"],
                address=row["address"],
                verdict=FeedbackVerdict(row["verdict"]),
                reason=row["reason"],
                similarity=round(float(row["rank"]), 4),
            )
            for row in rows
        ]

    async def dismissed_themes(self) -> set[str]:
        """这个人说过「别再提」的主题键。"""
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT theme_key FROM dismissed_theme WHERE user_id = $1", self.user_id
            )
        return {row["theme_key"] for row in rows}

    async def dismiss_theme(self, theme_key: str) -> None:
        """记下「别再提这条」。**重复按下不是错误** —— 复合主键挡掉，不报错。"""
        async with self._acquire() as conn:
            await conn.execute(
                "INSERT INTO dismissed_theme (user_id, theme_key, dismissed_at)"
                " VALUES ($1,$2,$3) ON CONFLICT (user_id, theme_key) DO NOTHING",
                self.user_id,
                theme_key,
                datetime.now(UTC),
            )

    async def labelled_with_assessments(self, criterion_set_version: int) -> list[LabelledListing]:
        """回测的输入：**既标注过 fit、又有这一版准则判定**的房源。

        ## 为什么要钉住准则集版本

        判定是按版本存的（`save_assessments`）。跨版本混起来会让回测在一个从未
        存在过的准则集上算指标 —— 一半房源按 v1 判、另一半按 v2 判，而那个
        「顺序」不对应任何一次真实的评分。

        ## 为什么不筛「标注是否过期」

        `listing_label` 记了标注当时的偏好/准则版本，看板据此显示「待复核」。这里
        **不**拿它筛：过期的标注仍然是这个人当时的真实判断，而回测比的是两个顺序
        在同一批标注上的相对表现 —— 两侧用的是同一批数据，陈旧影响的是绝对值，
        不影响哪个顺序更贴合。真正该挡的是样本量，那道锁在 `reweight.MIN_LABELS`。

        ⚠️ 内连接 `listing_label` 与 `criterion_assessment`：两张表的交集通常远
        小于任何一边（标了但还没评分、评了分但没标注，都很常见）。
        """
        async with self._acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT lab.listing_id, lab.fit,
                       ca.criterion_key, ca.verdict, ca.score, ca.evidence
                FROM listing_label lab
                JOIN criterion_assessment ca
                  ON ca.listing_id = lab.listing_id
                 AND ca.user_id = lab.user_id
                 AND ca.criterion_set_version = $2
                WHERE lab.user_id = $1 AND lab.fit IS NOT NULL
                ORDER BY lab.listing_id
                """,
                self.user_id,
                criterion_set_version,
            )

        grouped: dict[str, tuple[int, list[CriterionAssessment]]] = {}
        for row in rows:
            _, items = grouped.setdefault(row["listing_id"], (int(row["fit"]), []))
            items.append(
                CriterionAssessment(
                    criterion_key=row["criterion_key"],
                    verdict=row["verdict"],
                    score=row["score"],
                    evidence=row["evidence"],
                )
            )
        return [
            LabelledListing(listing_id=listing_id, assessments=items, labelled_fit=fit)
            for listing_id, (fit, items) in grouped.items()
        ]

    async def current_rubric(self) -> ValuationRubric:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT version_hash, changed_at, prompt, anchors FROM valuation_rubric "
                "ORDER BY changed_at DESC LIMIT 1"
            )
        if row is None:
            raise LookupError("no valuation_rubric row — seed one before running")
        return ValuationRubric.model_validate(dict(row))

    async def market_context(self, suburb: str, property_type: PropertyType) -> MarketContext:
        """§5.6 ①②：市场可比由硬过滤 + 结构化距离筛出，纯 SQL，不碰向量。

        阶段 1–2 只做这一层 —— 先验证结构化可比房源本身有没有用，
        向量层的增量价值才变得可测量（§7 的消融对照组）。

        ⚠️ **按 `quarter` 排序，不是 `published_at`。** 两个字段语义不同：

          `published_at`  这份数据**何时为我们所知** —— §5.1.1 失效检测的输入源
                          时间戳。一个 VPSR 文件覆盖 5 个季度，它们**确实是同时
                          到手的**，所以统一时间戳是正确的，不该造假。
          `quarter`       这个数值**描述哪个时期** —— 表达「哪个更新」的是它。

        实测教训：按 `published_at DESC` 排序时，五行时间戳全相同 ⇒ 排序退化成
        任意顺序 ⇒ 「最新基线」随机挑中了**一年前的 2024Q4**，而四季度趋势
        更是在打乱顺序的序列上算出来的。divergence 的分母和趋势同时错，
        且完全静默 —— 数字看着完全合理。

        `quarter` 是 '2025Q4' 这种格式，字典序恰好等于时间序。
        """
        async with self._acquire() as conn:
            baseline = await conn.fetchrow(
                """
                SELECT median_price, published_at, quarter FROM market_baseline
                WHERE suburb = $1 AND property_type = $2
                ORDER BY quarter DESC LIMIT 1
                """,
                suburb,
                property_type.value,
            )
            trend = await conn.fetch(
                """
                SELECT median_price, quarter FROM market_baseline
                WHERE suburb = $1 AND property_type = $2
                ORDER BY quarter DESC LIMIT 5
                """,
                suburb,
                property_type.value,
            )
        if baseline is None:
            raise LookupError(f"no market baseline for {suburb}/{property_type}")

        # prices[0] 是最新季度，prices[-1] 是最旧 —— 顺序由上面的 quarter DESC 保证
        prices = [r["median_price"] for r in trend]
        trend_4q = (prices[0] - prices[-1]) / prices[-1] if len(prices) >= 2 else 0.0

        return MarketContext(
            suburb=suburb,
            property_type=property_type,
            vic_median_price=baseline["median_price"],
            vic_median_trend_4q=trend_4q,
            baseline_published_at=baseline["published_at"],
            # domain_avm_estimate 留空 —— Price Estimation 是独立 package，
            # 待 portal 确认可得性后在 collector 层填入
            domain_avm_estimate=None,
        )

    # ══════════════════════════════════════════════ 房源
    async def load_listing(self, listing_id: str) -> tuple[NormalizedListing, int]:
        """返回 (契约对象, latest_snapshot_id)。快照 id 供 persist 绑定。"""
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT l.*, s.id AS snapshot_id, s.asking_price, s.price_guide_text,
                       s.description, s.agency, s.auction_date, s.next_inspection_at
                FROM listing l
                JOIN LATERAL (
                    SELECT * FROM listing_snapshot WHERE listing_id = l.id
                    ORDER BY snapshot_at DESC LIMIT 1
                ) s ON TRUE
                WHERE l.id = $1
                """,
                listing_id,
            )
        if row is None:
            raise LookupError(f"listing {listing_id} not found")
        return (
            NormalizedListing(
                source=row["source"],
                source_id=row["source_id"],
                address=row["address"],
                suburb=row["suburb"],
                postcode=row["postcode"],
                asking_price=row["asking_price"],
                price_guide_text=row["price_guide_text"],
                beds=row["beds"],
                baths=row["baths"],
                carspaces=row["carspaces"],
                property_type=PropertyType(row["property_type"]),
                land_size_sqm=row["land_size_sqm"],
                description=row["description"],
                agency=row["agency"],
                listed_at=row["first_seen_at"],
                auction_date=row["auction_date"],
                next_inspection_at=row["next_inspection_at"],
                latitude=row["latitude"],
                longitude=row["longitude"],
            ),
            row["snapshot_id"],
        )

    async def still_listed(self) -> list[tuple[str, dict[str, Any]]]:
        """§5.1.2 硬过滤重放的输入。零模型成本的前置 pass。"""
        async with self._acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT l.id, l.suburb, l.property_type, l.beds, l.baths,
                       l.land_size_sqm, s.asking_price, s.description
                FROM listing l
                JOIN LATERAL (
                    SELECT asking_price, description FROM listing_snapshot
                    WHERE listing_id = l.id ORDER BY snapshot_at DESC LIMIT 1
                ) s ON TRUE
                WHERE l.status = 'still_listed'
                """
            )
        return [(r["id"], dict(r)) for r in rows]

    # ══════════════════════════════════════════════ 复用（§5.1.4）
    async def research_for_snapshot(self, listing_snapshot_id: int) -> ResearchReport | None:
        """**这一版文案**有没有调研过。防重的第一层。

        ## 为什么按快照查，而不是按房源

        调研的语义是「关于这套房子**这一版文案**的客观事实」。快照没变，事实就没变 ——
        `latest_research` 的说法（改预算不会改变「这套房临主干道」这个事实）正是这个
        意思，只是它按 listing 查，会把**上一版文案**的调研也认成可用。

        按快照查则两件事同时成立：同一版文案不重复调研，换了文案一定重新调研。

        ## 它挡掉的是顺序重复，不是并发竞态

        `ReusePlan.reuse_research` 只在 `baseline_stale` 那一条分支为真；
        never_scored / listing_stale / ttl_expired / forced 全都会重新调研 ——
        哪怕这个快照昨天刚调研过。实测库里 16 份报告只覆盖 9 个快照，
        7 份是重复的，相隔从 27 分钟到 3 天。**那不是竞态，是复用条件太窄。**

        并发那一半由 `research_lock` 挡（第二层）。
        """
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT payload FROM research_report WHERE listing_snapshot_id = $1 "
                "ORDER BY created_at DESC LIMIT 1",
                listing_snapshot_id,
            )
        return ResearchReport.model_validate(row["payload"]) if row else None

    @asynccontextmanager
    async def research_lock(self, listing_id: str) -> AsyncGenerator[bool]:
        """「这套房源现在有没有人在调研」。防重的第二层。

        产出 `True` = 拿到了，可以跑；`False` = 别人正在跑，**这条连接已经还回池子**，
        调用方该去等结果而不是硬跑（策略在 `graph.py` 的 `_research` 里）。

        ## 为什么是 try 而不是阻塞等

        `pg_advisory_lock` 是**会话级**的：一旦拿到，那条连接就必须一直握在手里直到
        解锁 —— 还回池子并不会释放锁，只会让一条带着锁的连接去服务下一个请求。
        所以只有**赢的那一个**长期占一条连接（调研实测 23s，最坏 180s），
        输的那些立刻把连接还回去，靠轮询查报告来结束等待。

        反过来写（阻塞 `pg_advisory_lock`）的话，八个等待者会同时占住八条连接，
        而池子只有 10 条 —— 图里其它查询会拿不到连接，表现为整个 worker 卡死。

        ## 崩溃怎么办

        advisory lock 随连接断开自动释放，不留僵尸锁 —— 与 `_user_lock` 同一个理由。
        """
        async with self._pool.acquire() as conn:
            acquired = bool(
                await conn.fetchval(
                    "SELECT pg_try_advisory_lock($1, hashtext($2))",
                    LOCK_CLASS_RESEARCH,
                    listing_id,
                )
            )
            try:
                yield acquired
            finally:
                if acquired:
                    await conn.fetchval(
                        "SELECT pg_advisory_unlock($1, hashtext($2))",
                        LOCK_CLASS_RESEARCH,
                        listing_id,
                    )

    async def latest_research(self, listing_id: str) -> ResearchReport | None:
        """存量重评复用已有调研 —— 改预算不会改变「这套房临主干道」这个事实。

        ⚠️ **按 listing 查，会把上一版文案的调研也算进来。** 这是 `ReusePlan`
        判定可复用时的语义（`baseline_stale`：房源事实未变）。跑之前的幂等检查
        要用 `research_for_snapshot`，两者不能互换。
        """
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT payload FROM research_report WHERE listing_id = $1 "
                "ORDER BY created_at DESC LIMIT 1",
                listing_id,
            )
        return ResearchReport.model_validate(row["payload"]) if row else None

    async def save_research(self, report: ResearchReport, *, listing_snapshot_id: int) -> None:
        async with self._acquire() as conn:
            await conn.execute(
                """
                INSERT INTO research_report
                    (listing_id, created_at, listing_snapshot_id, payload, degraded)
                VALUES ($1,$2,$3,$4,$5)
                """,
                report.listing_id,
                datetime.now(UTC),
                listing_snapshot_id,
                report.model_dump(mode="json"),  # dict，不是 str —— JSON codec 负责序列化
                report.degraded,
            )

    # ══════════════════════════════════════════════ 提交点（§6.5 单独事务）
    async def save_valuation(
        self,
        result: ValuationResult,
        *,
        divergence: dict[str, Any],
        preference_version: int,
        rubric_version: str,
        listing_snapshot_id: int,
    ) -> None:
        """`persist_node` 的唯一写入。**不与 span 同事务**（§6.5）。"""
        async with self._acquire() as conn, conn.transaction():
            await conn.execute(
                """
                INSERT INTO listing_valuation (
                    listing_id, scored_at, preference_version, rubric_version,
                    listing_snapshot_id, fit_score, value_score,
                    fit_rationale, value_rationale, red_flags, comparisons,
                    divergence, confidence, user_id
                ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)
                ON CONFLICT (listing_id, user_id) DO UPDATE SET
                    scored_at = EXCLUDED.scored_at,
                    preference_version = EXCLUDED.preference_version,
                    rubric_version = EXCLUDED.rubric_version,
                    listing_snapshot_id = EXCLUDED.listing_snapshot_id,
                    fit_score = EXCLUDED.fit_score,
                    value_score = EXCLUDED.value_score,
                    fit_rationale = EXCLUDED.fit_rationale,
                    value_rationale = EXCLUDED.value_rationale,
                    red_flags = EXCLUDED.red_flags,
                    comparisons = EXCLUDED.comparisons,
                    divergence = EXCLUDED.divergence,
                    confidence = EXCLUDED.confidence
                """,
                result.listing_id,
                datetime.now(UTC),
                preference_version,
                rubric_version,
                listing_snapshot_id,
                result.fit_score,
                result.value_score,
                result.fit_rationale,
                result.value_rationale,
                [f for f in result.red_flags],
                [c.model_dump(mode="json") for c in result.comparisons],
                divergence,
                result.confidence,
                self.user_id,
            )
