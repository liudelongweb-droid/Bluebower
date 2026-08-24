"""外层 Orchestrator —— **五步，全部确定性代码，不调模型**。design.md §3.1 / §3.1.4。

  ⓿ 硬过滤重放       零模型成本的前置 pass（§5.1.2）
  ❶ 组装候选集        增量 lane：Service Bus 队列；存量 lane：失效查询（不入队）
  ❷ 映射 ReusePlan    按失效维度决定跳过哪些阶段
  ❸ 排序             lane 优先 → lane 内按 stale_for DESC
  ❹ 逐个 dispatch     每次 dispatch 前读 run_cost 判断预算熔断（§3.6）

按「执行用代码、优化用 agent」原则，这里的决策全部确定性：
处理哪些房源由 diff 引擎与失效查询输出；是否触发 Research 由 Triage 分类器判定，
Orchestrator 只执行其结果；重试与降级是固定策略。
"""

from __future__ import annotations

import copy
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from bluebower_collector import ZoneIndex
from bluebower_contracts import (
    Ablation,
    CandidateState,
    CriterionAssessment,
    CriterionSet,
    FeedbackEcho,
    Lane,
    ReusePlan,
    StaleCandidate,
    TerminalState,
    UserPreference,
    ValuationRubric,
)
from bluebower_curator import DerivedFacts, evaluate_deterministic, passes_hard_filter
from bluebower_memory import (
    Queue,
    Repo,
    StalenessConfig,
    find_stale,
    sort_for_dispatch,
)
from bluebower_telemetry import (
    InstrumentedAnthropic,
    PostgresRedisSpanProcessor,
    bind_user,
    candidate_span,
)
from langgraph.checkpoint.base import BaseCheckpointSaver

from .checkpointer import build_checkpointer
from .derive import derive_facts
from .graph import build_graph, thread_id

log = logging.getLogger(__name__)


def _start_of_day() -> datetime:
    """配额窗口的起点：UTC 当日零点。

    **不用「过去 24 小时」滚动窗口**：那样用户永远说不清"我今天还能跑几套"，
    额度会随着昨天的花费一点点释放回来。整日窗口的语义是可以在界面上讲清楚的。
    """
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


@dataclass(slots=True)
class RunReport:
    run_id: str
    scored: int = 0
    degraded: int = 0
    skipped_hard_filter: int = 0
    disqualified: int = 0
    """调研查出事实后被判不合格。**不是失败** —— 系统正常工作的结果之一，
    而且它省下了一次 Valuation。混进 failed 会让「有多少真出错了」不可读。"""
    failed: int = 0
    deferred_budget: int = 0
    cost_usd: float = 0.0
    """**这一轮**花了多少。"""
    user_id: str = ""
    """这一轮属于谁 —— 一轮 run 用一个人的偏好评他自己收藏的房源。"""
    user_spend_today_usd: float = 0.0
    """这个用户今天累计花了多少（含本轮）。日额度为 0（不限）时保持 0。"""

    def terminal_total(self) -> int:
        """§3.1.3 第 2 层终止：所有候选进入终态。这是**可断言的**，
        可直接写进 golden set。"""
        return (
            self.scored
            + self.degraded
            + self.skipped_hard_filter
            + self.disqualified
            + self.failed
            + self.deferred_budget
        )


class Orchestrator:
    def __init__(
        self,
        *,
        repo: Repo,
        queue: Queue,
        client: InstrumentedAnthropic,
        tools: list[object],
        span_processor: PostgresRedisSpanProcessor,
        budget_cap_usd: float,
        daily_cap_usd: float = 0.0,
        redis_url: str,
        checkpoint_ttl_hours: int = 48,
        backfill_limit: int = 200,
        zones: ZoneIndex | None = None,
        routes_api_key: str = "",
        ablation: Ablation | None = None,
    ) -> None:
        self._repo = repo
        self._queue = queue
        self._client = client
        self._tools = tools
        self._spans = span_processor
        self._cap = budget_cap_usd
        self._daily_cap_usd = daily_cap_usd
        """这个用户每天的上限。**0 = 不限** —— 单用户开发时不该被它挡住。"""
        self._redis_url = redis_url
        self._ttl_hours = checkpoint_ttl_hours
        self._backfill_limit = backfill_limit
        self._zones = zones
        self._routes_api_key = routes_api_key
        """学区索引由装配层加载（数据文件不进版本库）。为 None 时 within_zone
        准则记 `UNKNOWN` —— 缺一份可选数据不该让整轮跑不起来。"""

        self._ablation = ablation or Ablation()
        """消融臂。默认 baseline —— 也就是说不传它时行为与此前逐字节相同。"""

    def for_user(self, repo: Repo) -> Orchestrator:
        """同一套装配（模型客户端、工具、span、学区索引），换一个绑定了用户的 Repo。

        **一个实例只服务一个用户**，于是 runner 里每一处 `self._repo` 都自动带上
        正确的归属，不需要把 user_id 层层传下去 —— 那种传法漏掉一处不会报错，
        只会拿 A 的偏好评 B 的房子。

        浅拷贝是安全的：被共享的都是无状态或本就该共享的（客户端、工具、span
        处理器、学区索引）。
        """
        clone = copy.copy(self)
        clone._repo = repo
        return clone

    async def run_once(self, run_id: str | None = None) -> RunReport:
        run_id = run_id or f"run_{datetime.now(UTC):%Y%m%dT%H%M%S}_{uuid.uuid4().hex[:6]}"
        with bind_user(self._repo.user_id):
            return await self._run(run_id)

    async def _run(self, run_id: str) -> RunReport:
        """整轮的实体。包在 `bind_user` 里 —— span 的归属、日额度、进度流频道
        全靠那个 contextvar，而它必须覆盖**整轮**：`llm.*` span 自己不知道用户是谁。"""
        report = RunReport(run_id=run_id, user_id=self._repo.user_id)

        preference = await self._repo.current_preference()
        rubric = await self._repo.current_rubric()

        # ⓿ ─────────────────────────────── 硬过滤重放（零模型成本）
        filtered = await self._replay_hard_filter(run_id, preference)
        report.skipped_hard_filter = len(filtered)

        # ❶❷ ───────────────────────────── 组装候选集 + 映射 ReusePlan
        # ⚠️ **必须把硬过滤淘汰的排除掉。** `find_stale` 只看 listing_valuation 的
        # 时间戳，不查 candidate_state —— 光标记 SKIPPED_HARD_FILTER 拦不住任何东西。
        # 实测：一套超预算 80% 的房子被标记后照样走完 triage + research + valuation，
        # 白花约 $0.15。§5.1.2「收窄时免费清出」的前提就是这一步真的把它们挡在外面。
        candidates = [c for c in await self._collect(run_id) if c.listing_id not in filtered]

        # ❸ ─────────────────────────────── 排序：lane 优先，lane 内按陈旧时长
        candidates = sort_for_dispatch(candidates)

        # ❸' ────────────────────────────── 准则判定所需的派生事实（整批一次）
        # 必须在 dispatch 循环**之前**：路由是按元素计费的矩阵查询，一次请求覆盖
        # 全部候选，逐个候选调会把 1 次请求变成 N 次。见 derive.py。
        criteria = await self._repo.current_criteria()
        facts: dict[str, DerivedFacts] = {}
        if criteria and candidates:
            facts = await derive_facts(
                self._repo,
                criteria,
                [c.listing_id for c in candidates],
                zones=self._zones,
                routes_api_key=self._routes_api_key or None,
                # 同一个 Google key：Routes 与 Geocoding 在同一个平台上。
                geocode_api_key=self._routes_api_key or None,
                # 补数据第二层（从中介文案里读土地面积）要模型。给的是同一个
                # 受计量的客户端 —— 这笔钱要落在这一轮的成本里。
                client=self._client,
            )

        # ❹ ─────────────────────────────── 逐个 dispatch
        saver, saver_cm = await build_checkpointer(self._redis_url, ttl_hours=self._ttl_hours)
        try:
            for candidate in candidates:
                # 预算熔断。先 flush span 队列 —— 否则读到的是尚未落库的陈旧花费。
                await self._spans.flush()
                spent = await self._repo.run_cost(run_id)
                report.cost_usd = spent

                # 两层护栏，问的是两个问题：
                #
                #   per-run    这一轮花了多少 —— 失控保险。没有它，一次死循环能在
                #              一天内烧光日额度而中途没有任何刹车。
                #   per-user   这个人今天花了多少 —— 产品护栏。收藏即跑之后每次收藏
                #              都是新的一轮，per-run 的上限对总量不再有任何约束。
                #
                # ⚠️ 这个检查假设**单个 worker 进程**。多进程并发时是"读-判断-花钱"，
                # 会小幅超支；真要严格就得把它变成一次带锁的原子扣减。
                daily = 0.0
                if self._daily_cap_usd > 0:
                    daily = await self._repo.user_spend_since(_start_of_day())
                    report.user_spend_today_usd = daily

                if spent >= self._cap or (self._daily_cap_usd > 0 and daily >= self._daily_cap_usd):
                    # 预算耗尽不丢工作，而是顺延（§3.1.2）
                    await self._repo.mark_state(
                        candidate.listing_id,
                        TerminalState.DEFERRED_BUDGET,
                        run_id=run_id,
                        preference_version=preference.version,
                        lane=candidate.lane,
                        detail=(
                            f"budget run {spent:.4f}/{self._cap:.2f}"
                            f" day {daily:.4f}/{self._daily_cap_usd:.2f}"
                        ),
                    )
                    report.deferred_budget += 1
                    continue

                terminal = await self._dispatch(
                    candidate,
                    run_id=run_id,
                    preference=preference,
                    rubric=rubric,
                    saver=saver,
                    criteria=criteria,
                    facts=facts.get(candidate.listing_id),
                )
                match terminal:
                    case TerminalState.SCORED:
                        report.scored += 1
                    case TerminalState.SCORED_DEGRADED:
                        report.degraded += 1
                    case TerminalState.DISQUALIFIED_BY_RESEARCH:
                        report.disqualified += 1
                    case _:
                        report.failed += 1
        finally:
            await saver_cm.__aexit__(None, None, None)

        await self._spans.flush()
        report.cost_usd = await self._repo.run_cost(run_id)
        log.info(
            "run %s finished: scored=%d degraded=%d skipped=%d disqualified=%d "
            "failed=%d deferred=%d cost=$%.4f",
            run_id,
            report.scored,
            report.degraded,
            report.skipped_hard_filter,
            report.disqualified,
            report.failed,
            report.deferred_budget,
            report.cost_usd,
        )
        return report

    # ══════════════════════════════════════════════ ⓿
    async def _replay_hard_filter(self, run_id: str, preference: UserPreference) -> set[str]:
        """§5.1.2：A 阶段硬过滤是纯确定性代码，**重放它不花模型费**。

        收窄的偏好变更在这里就把一大批清出去；放宽的变更则把之前被
        `SKIPPED_HARD_FILTER` 的房源放回候选池（它们没有 ResearchReport 可复用，
        是最贵的情况 —— 但这正是 §5.1 第 3 条存在的理由：发现被遗漏的候选）。
        """
        filtered: set[str] = set()
        for listing_id, row in await self._repo.still_listed():
            ok, reason = passes_hard_filter(row, preference)
            if not ok:
                await self._repo.mark_state(
                    listing_id,
                    TerminalState.SKIPPED_HARD_FILTER,
                    run_id=run_id,
                    preference_version=preference.version,
                    detail=reason,
                )
                filtered.add(listing_id)
                log.debug("hard filter: %s — %s", listing_id, reason)
        return filtered

    # ══════════════════════════════════════════════ ❶❷
    async def _collect(self, run_id: str) -> list[StaleCandidate]:
        """增量 lane 走队列（KEDA 按其深度伸缩）；存量 lane 由 SQL 驱动、不入队。

        存量重评不入队省掉第二个队列组件，且让 KEDA 只按增量队列深度伸缩 ——
        存量重评在 worker 已经起来之后顺带做，不需要它触发扩容。
        """
        user_id = self._repo.user_id
        async with self._repo.acquire() as conn:
            stale = await find_stale(
                conn, user_id, StalenessConfig(backfill_limit=self._backfill_limit)
            )

        # 队列里的增量项优先级最高：它们是 diff 引擎刚发现的变化。
        # **只取这个用户的** —— 取到别人的不会报错，只会拿他的偏好评别人的房子。
        queued_ids: set[str] = set()
        async for item in self._queue.consume(max_items=64, user_id=user_id):
            queued_ids.add(item.listing_id)
            await self._queue.ack(item)

        # 入队与执行之间隔着时间（`DELIVERY_DELAY` 20 秒 + 排队），这中间「还算不算
        # 候选」可能已经变了：取消收藏，或者房子卖了。**两条 lane 对候选的定义必须
        # 一致** —— 失效查询一直查这两条，增量 lane 此前只查了收藏。
        # ack 已经发生了：撤销掉的工作不该回到队列里反复被取出。
        if queued_ids:
            still = await self._repo.still_candidates(sorted(queued_ids))
            if dropped := queued_ids - still:
                log.info(
                    "跳过 %d 条不再是候选的队列项（已取消收藏或已售）：%s",
                    len(dropped),
                    sorted(dropped),
                )
            queued_ids = still

        by_id = {candidate.listing_id: candidate for candidate in stale}
        for listing_id in queued_ids:
            existing = by_id.get(listing_id)
            if existing is not None:
                object.__setattr__(existing, "lane", Lane.INCREMENTAL)
                continue
            # ⚠️ **入队但不 stale 的房源此前被静默丢掉。** consume + ack 之后没有
            # 任何地方把它变成候选，于是界面上的「Run now」对一套没变过的房源是
            # 空操作：接口回 `enqueued: 1`，worker 报「没有候选」，两边都不报错。
            #
            # 入队是一个**显式请求**，比失效查询的推断更强 —— 有人（或 API）说了
            # 「现在重评这一套」。`force_full` 正是为此存在（契约里它一直没有调用方），
            # 而完整重评是对的：显式要求重评时能省的那点复用，抵不上「按了按钮却
            # 拿到一份复用了旧调研的分数」带来的困惑。
            stale.append(
                StaleCandidate(
                    listing_id=listing_id,
                    lane=Lane.INCREMENTAL,
                    plan=ReusePlan.from_staleness(
                        never_scored=False,
                        listing_stale=False,
                        pref_stale=False,
                        baseline_stale=False,
                        rubric_stale=False,
                        criteria_stale=False,
                        ttl_expired=False,
                        stale_for_hours=0.0,
                        force_full=True,
                    ),
                )
            )
        return stale

    # ══════════════════════════════════════════════ ❹
    async def _dispatch(
        self,
        candidate: StaleCandidate,
        *,
        run_id: str,
        preference: UserPreference,
        rubric: ValuationRubric,
        saver: BaseCheckpointSaver[Any],
        criteria: CriterionSet | None = None,
        facts: DerivedFacts | None = None,
    ) -> TerminalState:
        listing_id = candidate.listing_id
        try:
            listing, snapshot_id = await self._repo.load_listing(listing_id)
            # `no_market_baseline` 臂**不查**基线，而不是查完再丢：查了再丢会让
            # 「政府数据不可得」与「我们选择不用它」在 trace 上看起来一样，
            # 而这一臂的全部意义就是把前者模拟出来。
            market = (
                await self._repo.market_context(listing.suburb, listing.property_type)
                if self._ablation.market_baseline
                else None
            )
        except LookupError as exc:
            await self._repo.mark_state(
                listing_id,
                TerminalState.FAILED,
                run_id=run_id,
                preference_version=preference.version,
                lane=candidate.lane,
                detail=str(exc),
            )
            return TerminalState.FAILED

        # 准则判定 —— 零模型成本的确定性计算，所以放在图之外、模型调用之前。
        # 结果既进 state（Valuation 据此写 fit_rationale，并由 aggregate_fit 算出
        # fit_score）也落库（eval 要按准则聚合覆盖率）。
        #
        # ⚠️ 这里存的是**确定性部分**；semantic 判定要等模型返回，由 persist 节点
        # 覆盖写入完整判定集。先存一次是为了让「模型调用失败」的候选仍留下可查的
        # 判定记录 —— 否则失败的候选在 criterion_assessment 里完全没有痕迹。
        assessments: list[CriterionAssessment] = []
        if criteria is not None:
            assessments = evaluate_deterministic(
                criteria.criteria, listing.model_dump(), facts or DerivedFacts()
            )
            await self._repo.save_assessments(
                listing_id,
                assessments,
                run_id=run_id,
                criterion_set_version=criteria.version,
            )

        graph = build_graph(
            client=self._client,
            repo=self._repo,
            tools=list(self._tools),
            preference=preference,
            rubric=rubric,
            criteria=criteria,
            run_id=run_id,
            listing_snapshot_id=snapshot_id,
            checkpointer=saver,
            lane=candidate.lane,
            ablation=self._ablation,
        )

        state: CandidateState = {
            "run_id": run_id,
            "listing_id": listing_id,
            "listing": listing,
            "market": market,
            "reuse": candidate.plan,
            "research_rounds": 0,
            "assessments": assessments,
        }

        # §5.6：这个人对很像的房子说过什么。纯 SQL，零模型成本，所以与准则判定
        # 一样放在图之外算好。
        #
        # ⚠️ `no_feedback_history` 那一臂**根本不查**，于是这个键不存在 —— 与查了
        # 没结果（空列表）在 prompt 里是两句不同的话（见 `_feedback_block`）。
        # 少了这个区别，那一臂的差异会被读成「这个人恰好没有历史反馈」。
        if self._ablation.feedback_history:
            # `self._repo` 在 `for_user` 那一步就绑好了用户（见它的 docstring），
            # 所以这条查询自动是这个人的 —— 反馈跨用户检索毫无意义。
            echoes: list[FeedbackEcho] = await self._repo.similar_feedback(listing_id)
            state["feedback_echo"] = echoes

        # 复用既有调研 —— 存量重评从昂贵变为可接受的关键（§5.1.4）
        if candidate.plan.reuse_research:
            if existing := await self._repo.latest_research(listing_id):
                state["research"] = existing
        if candidate.plan.reuse_divergence:
            from bluebower_curator import compute_divergence

            state["divergence"] = compute_divergence(listing, market)

        # 一个候选 = 一棵 span 子树（§6.2）
        with candidate_span(run_id, listing_id, candidate.lane.value, candidate.plan.reason):
            try:
                await graph.ainvoke(
                    state,
                    {"configurable": {"thread_id": thread_id(run_id, listing_id)}},
                )
            except Exception:
                log.exception("candidate failed listing=%s", listing_id)
                await self._repo.mark_state(
                    listing_id,
                    TerminalState.FAILED,
                    run_id=run_id,
                    preference_version=preference.version,
                    lane=candidate.lane,
                    detail="graph invocation error",
                )
                return TerminalState.FAILED

        # persist 节点已写终态；这里回读以确定它是 SCORED 还是 SCORED_DEGRADED
        async with self._repo.acquire() as conn:
            state_value = await conn.fetchval(
                "SELECT state FROM candidate_state "
                "WHERE listing_id = $1 AND preference_version = $2",
                listing_id,
                preference.version,
            )
        return TerminalState(state_value) if state_value else TerminalState.FAILED
