"""偏好编辑 + 反馈闭环。design.md §5.1 / §5.5 / §9。

⚠️ **每次写入都产生新版本行**（append-only）。这是 §5.1.1 失效检测的基础：
`changed_at` 参与时间比较，`version` 做归因。

⚠️ 编辑器会在几分钟内产生十几次写入（重排一次准则就是一版）—— 这没关系，
**debounce 在读端**（失效查询里的
`AND p.changed_at < now() - interval '10 minutes'`）。把 debounce 放在读端而非
写端，是因为写端 debounce 会丢掉中间版本的审计轨迹。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from bluebower_contracts import (
    DERIVED_WEIGHT_FIELDS,
    MIN_OCCURRENCES,
    SERIALIZED_DEFAULTS_REQUIRED,
    CriterionProposal,
    CriterionSet,
    Feedback,
    InducedTheme,
    RankingProposal,
    ThemeProposal,
    UserPreference,
    dismissal_key,
    propose_reordering,
    weights_from_ranking,
)
from bluebower_curator import induce_themes
from bluebower_telemetry import CACHE_TTL_1H, ROUTES, InstrumentedAnthropic
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError

from ..auth import CurrentUser
from ..deps import AnthropicDep, PoolDep, RepoDep, as_user

router = APIRouter(tags=["preferences"])


@router.get("/preferences", response_model=UserPreference)
async def current_preference(user: CurrentUser, repo: RepoDep) -> UserPreference:
    try:
        return await repo.for_user(user.id).current_preference()
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/criteria", response_model=CriterionSet | None)
async def current_criteria(user: CurrentUser, repo: RepoDep) -> CriterionSet | None:
    """当前准则集。**没配置时返回 null 而不是 404** —— 与 `Repo.current_criteria`
    的语义一致：偏好是运行前提，准则是叠在上面的打分机制，缺席不是错误。"""
    return await repo.for_user(user.id).current_criteria()


class CriteriaUpdate(BaseModel):
    """整集替换。**不做逐条 PATCH**：准则之间的权重是相对的，改一条就改变了
    所有条的相对影响，逐条更新会让中间态出现「权重和不为 1」的不一致版本。

    **列表顺序就是优先级排序。** 见 `update_criteria`。
    """

    criteria: list[dict[str, object]]


@router.put("/criteria", response_model=CriterionSet)
async def update_criteria(update: CriteriaUpdate, user: CurrentUser, pool: PoolDep) -> CriterionSet:
    """写入新版本（append-only，与偏好同一套版本化语义）。

    ⚠️ 校验走契约层 —— `CriterionSet` 的 validator 会拦下重复 key 与
    「否决项带权重」，让坏数据在入库前就被拒绝，而不是等到评分时才炸。

    ## 权重由列表顺序推导，请求里带的 `weight` 会被覆盖

    `WeightSource` 描述的是「排序 → Rank-Order Centroid」，理由是排序比赋值
    稳定得多。既然如此，`weight` 就不该是一个客户端能直接写的字段 —— 否则
    「权重从哪来」这个问题又会有两个答案。

    落在这一层而不是前端：前端为了让用户看见重排的效果，确实也算一遍 ROC
    （`CriteriaEditor` 里那份镜像），但**权威的那份在这里**。两边算出不同的数
    时，存进库的是这一份。
    """
    changed_at = datetime.now(UTC)
    try:
        validated = CriterionSet.model_validate(
            {"version": 0, "changed_at": changed_at, "criteria": update.criteria}
        )
    except ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc

    validated = validated.model_copy(update={"criteria": weights_from_ranking(validated.criteria)})
    payload = [c.model_dump(mode="json") for c in validated.criteria]
    async with as_user(pool, user.id) as conn:
        row = await conn.fetchrow(
            "INSERT INTO criterion_set (changed_at, payload, user_id) VALUES ($1,$2,$3)"
            " RETURNING version",
            changed_at,
            json.dumps(payload),
            user.id,
        )
    if row is None:  # pragma: no cover
        raise HTTPException(500, "insert returned no version")
    return validated.model_copy(update={"version": row["version"]})


_PROPOSE_SYSTEM = """You turn one sentence of a home buyer's wishlist into a
scoring criterion, or explain why it cannot become one.

## Prefer structure over semantics

The free-text box is an entry point, not a destination. Try hardest to promote
the sentence into a criterion that **code** can judge:

- `threshold` — a number already on the listing (`land_size_sqm`, `beds`,
  `baths`, `carspaces`, `asking_price`). Set `floor` and/or `ceiling`, and set
  `ideal` when more (or less) keeps being better past the cutoff.
- `proximity` — travel time to a place. Always needs a departure time; a drive
  to the CBD at 8am and at Sunday noon differ by more than double.
- `within_zone` — whether the property falls inside one specific published
  polygon. Use it only when the buyer names the zone and means it literally
  ("must be in the Balwyn High catchment").
- `zone_quality` — which zone the property lands in **and how good that zone
  is**. Use this when the buyer wants a good school rather than a named one
  ("somewhere with a decent high school", "the better the school zone the
  better"). Put the ratings the buyer implies in `zone_scores`, keyed by the
  exact zone name, and say in `source_note` what the ratings are based on. If
  the buyer gave you no basis for rating zones, that is a rejection — do not
  invent a ranking of schools from memory.

Only fall back to `semantic` — judged by a model reading the agent's copy —
when the property genuinely cannot be resolved from structured data but the
listing text would plausibly mention it (condition, renovation, aspect, noise
described in words).

## Do not propose something they already have

You are given the criteria the buyer has already configured, with what each one
judges. If one of them already covers this sentence, **reject it** and name the
criterion in `rejection_reason` ("your existing `condition` criterion already
judges whether the property is renovated"). A second criterion saying almost the
same thing is worse than no criterion: it silently doubles that idea's share of
the weighting, and the buyer has no way to see that from the list.

Close is not the same as identical. "Renovated, no major work needed" already
covers "the renovation looked good"; it does not cover "north-facing living
areas". When it is genuinely a different question, propose it.

## Refusing is a real answer, and often the right one

Return `rejection_reason` instead of a criterion when no data source could
settle the question. Ask yourself: is there a public dataset that aligns to a
property's coordinates, and would a selling agent ever write this in the copy?
If neither, a `semantic` criterion will not judge it — it will hallucinate a
verdict that reads perfectly reasonable, and nothing downstream can detect
that. "Not within 200m of a high-voltage powerline" is the standing example:
no alignable public data, and no agent would ever mention it.

A rejection is not a failure. Say plainly what you would have needed.

## Filling the fields

- `key`: short snake_case, unique among the existing keys you are given.
- `label`, `description`, `rejection_reason`: **English**, they go into prompts
  and onto the board. The buyer may write in any language.
- `weight`: always 0, and leave `weight_source` at its default. Weights are
  derived in code from where the buyer ranks this criterion against the others
  (Rank-Order Centroid), and anything you put there is overwritten on save.
- `veto`: true only if the buyer's wording is absolute ("must be", "won't even
  look at"). A veto skips the weighted sum and goes to the hard filter.
- Coordinates you cannot know (a `proximity` destination such as "my parents'
  place"): set `destination_lat` and `destination_lon` to 0. The buyer fills
  them in on the form. Do not guess a location you were not given.
- `dataset` for `within_zone`: use `vic_school_zone_2026_secondary` for
  secondary school catchments. If you need a dataset that does not exist,
  that is a rejection, not a guess.
"""


class ProposeRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    """买家原话。**允许任何语言** —— 它不进 prompt 的指令部分，只作为待解构的输入
    与回显；模型在 `label` / `description` 里翻译成英文。"""


@router.post("/criteria/propose", response_model=CriterionProposal)
async def propose_criterion(
    user: CurrentUser,
    body: ProposeRequest,
    repo: RepoDep,
    client: AnthropicDep,
) -> CriterionProposal:
    """一句自由输入 → 一条结构化准则，**或者一个说得清的拒绝**。

    它不落库 —— 返回的是**提案**，用户在
    编辑器里看过、补全参数（尤其是模型不可能知道的坐标）之后，才随整集
    `PUT /criteria` 一起保存。解构与写入分开，用户始终有否决权。

    ⚠️ 走 `parse()` 而非 `create()`：`CriterionProposal` 的校验器要求
    `criterion` 与 `rejection_reason` **恰好一个**非空。让模型自由发挥文本再
    自己解析，等于把这条不变式交给正则去守。
    """
    if client is None:
        raise HTTPException(503, "ANTHROPIC_API_KEY is not configured on the API process")

    current = await repo.for_user(user.id).current_criteria()
    return await _propose(client, body.text, existing_criteria(current))


def existing_criteria(current: CriterionSet | None) -> list[str]:
    """已有准则的一行摘要，喂给解构 prompt。

    ## 只给 key 是不够的

    此前这里给的是一串 key（「不要重复使用这些名字」）。名字不重复解决的是保存时
    的 `duplicate criterion key`，解决不了真正的问题：**模型不知道这条准则已经
    有人在判了**。实测那条「装修看起来不错」的主题被提议成一条新的 `reno_quality`
    semantic 准则，而准则集里早就有一条 `condition` —— "renovated or well
    maintained, no major work needed"。

    两条几乎同义的准则不是冗余那么简单：ROC 权重按条数分配，多一条就等于把
    「装修」这件事的份额悄悄翻倍，而列表上看不出来。

    摘要只取判定相关的字段，不取 `weight` 那三个 —— 它们由代码定，对「这条已经
    在判什么」这个问题没有信息量。
    """
    if current is None:
        return []
    skip = {"key", "label", "kind", "veto", *DERIVED_WEIGHT_FIELDS}
    lines: list[str] = []
    for criterion in current.criteria:
        params = {k: v for k, v in criterion.model_dump(mode="json").items() if k not in skip}
        veto = " [veto]" if criterion.veto else ""
        lines.append(f"- {criterion.key}{veto} ({criterion.kind}): {criterion.label} — {params}")
    return lines


async def _propose(
    client: InstrumentedAnthropic, text: str, existing: list[str]
) -> CriterionProposal:
    """一句话 → 一条准则或一个拒绝。**两个调用方**：自由输入框，和主题提案。

    抽出来是因为第二个调用方（`/criteria/suggestions`）必须走完全相同的这一次
    调用 —— 包括同一段 system 和同一个断点。另起一段 prompt 会让「归纳出来的
    准则」与「自己打字打出来的准则」在质量与拒绝口径上不一致，而用户没有任何
    办法看出这两条路的区别。
    """
    return await client.parse(
        route=ROUTES["criterion_proposal"],
        output_format=CriterionProposal,
        # 断点打在 system 上。实测单次调用 ~7.7k input token，而这段 system 只有
        # ~700 —— 大头是 `CriterionProposal` 的 JSON schema（`Criterion` 判别联合
        # 的四套字段全在里面）。schema 与 system 在每次解构之间逐字相同，
        # 用户连着输入几条时全是命中。不打断点就是每条都全价重发同一份 schema，
        # 而这正是 anthropic_client 那条「prefix polluted?」告警在喊的事。
        system=[{"type": "text", "text": _PROPOSE_SYSTEM, "cache_control": CACHE_TTL_1H}],
        messages=[
            {
                "role": "user",
                "content": (
                    "The buyer's existing criteria — do not duplicate these, "
                    "and do not reuse their keys:\n"
                    f"{chr(10).join(existing) or '(none configured)'}\n\n"
                    f"Buyer's sentence:\n{text}"
                ),
            }
        ],
        span_name="llm.criterion_proposal",
        # ⚠️ **没有这一行，这次调用直接是 400。** 权重那三个字段乘以五路分支
        # 把强制结构化输出的语法撑爆了（见 `parse` 的 `omit_fields`）。而它们
        # 本来就不该问：上面那段 prompt 自己写着「weight: always 0 … anything
        # you put there is overwritten on save」—— 权重由 ROC 从顺序推导，
        # `PUT /criteria` 保存时覆盖。让模型填一个必然被丢掉的数字，此前只是
        # 一份不要钱的浪费，现在是一次失败的请求。
        omit_fields=DERIVED_WEIGHT_FIELDS,
    )


class PreferenceUpdate(BaseModel):
    payload: dict[str, object]


class PreferenceVersionInfo(BaseModel):
    version: int
    changed_at: str
    will_trigger_backfill: bool
    """收窄 vs 放宽的成本差异很大（§5.1.2）—— 前端应当提示用户。"""


@router.put("/preferences", response_model=PreferenceVersionInfo)
async def update_preference(
    body: PreferenceUpdate, user: CurrentUser, pool: PoolDep
) -> PreferenceVersionInfo:
    now = datetime.now(UTC)
    async with as_user(pool, user.id) as conn:
        version = await conn.fetchval(
            "INSERT INTO user_preference (changed_at, payload, user_id) VALUES ($1,$2,$3)"
            " RETURNING version",
            now,
            body.payload,
            user.id,
        )
    return PreferenceVersionInfo(
        version=int(version),
        changed_at=now.isoformat(),
        # 任何偏好变更都会让存量评分失效（scored_at < changed_at）。
        # debounce 后才真正进入重评集合。
        will_trigger_backfill=True,
    )


@router.post("/feedback", status_code=201)
async def submit_feedback(body: Feedback, user: CurrentUser, pool: PoolDep) -> dict[str, str]:
    """§5.5 自然语言反馈闭环。

    `reason` 同时是 §5.6 方案 C 的 embedding 输入 ——
    支撑「这套房命中了我过去拒绝的理由」这个检索（阶段 8）。
    """
    async with as_user(pool, user.id) as conn:
        await conn.execute(
            "INSERT INTO feedback (listing_id, verdict, reason, created_at, user_id)"
            " VALUES ($1,$2,$3,$4,$5)",
            body.listing_id,
            body.verdict,
            body.reason,
            body.created_at,
            user.id,
        )
    return {"status": "recorded"}


# ══════════════════════════════════════════════════════ 提案（§5.5 反馈回路）

MAX_PROPOSED_THEMES = 3
"""一次最多把几条主题送去解构。

每条主题就是一次 `criterion_proposal` 调用（实测 ~7.7k input token，靠 system
断点摊薄，但输出仍然是全价）。不封顶的话，一个写了三十条理由的人第一次点开
这个区域就会连着触发十几次调用 —— 而他一次也读不完十几张卡。

按 `occurrences` 降序取前三：说得最多的那几条本来就是最该先看的。
"""


class Suggestions(BaseModel):
    """`GET /criteria/suggestions` 的全部产物。**没有任何一部分落库。**"""

    # 带默认值的字段在生成的 TS 里会变成 `themes?: ... | undefined`，而这个接口
    # 永远两个键都给。见 `SERIALIZED_DEFAULTS_REQUIRED` 与 listings.py 里同样的注释。
    model_config = SERIALIZED_DEFAULTS_REQUIRED

    themes: list[ThemeProposal] = Field(default_factory=list[ThemeProposal])
    """归纳出来的主题，按说过的次数降序。**说过一次的也在里面** —— 它们带不了
    提案（契约层的锁），但前端要能显示「这条再说一次就能给出建议」。"""

    ranking: RankingProposal | None = None
    """相邻交换的回测结果。`None` = 三种拒绝之一（样本不足 / 基线算不出 / 增益在
    噪音带里），见 `bluebower_contracts.reweight`。**这一部分不花钱**。"""

    considered: int
    """这次读了多少条带理由的反馈。卡片下面那句「based on N notes」用它。"""

    labelled: int
    """有多少套房源既标注过 fit、又有当前这版准则的判定 —— 回测的样本量。
    低于 `reweight.MIN_LABELS` 时 `ranking` 必然是 None，而界面应当说清是因为
    这个，而不是「你的顺序没问题」。"""


@router.get("/criteria/suggestions", response_model=Suggestions)
async def criteria_suggestions(
    user: CurrentUser, repo: RepoDep, client: AnthropicDep
) -> Suggestions:
    """反馈 → 主题 → 提案，外加一次免费的排序回测。design.md §5.5。

    ## ⚠️ 这个 GET 会花钱，所以前端不自动拉它

    一次归纳 + 最多三次解构。放在页面加载里就是「每次打开准则页都付一次钱」，
    而准则页是会被反复打开的。所以它由用户显式触发（Suggestions 区里那个按钮，
    按钮上写着成本），这条约定在前端 `Suggestions.tsx` 里有对应的注释。

    回测那部分不花钱，但它与主题拼在同一个响应里 —— 分成两个端点会让前端为了
    一张卡片多一次往返，而那张卡片本来就要和主题卡并排显示。

    ## 三条拒绝路径，都不是错误

        没配 API key        → 503。回测本身不需要模型，但半个响应更难解释
        反馈不足 3 条        → themes 为空，且**没有调用发生**（induce_themes 里那道锁）
        主题已被忽略过       → 从结果里剔掉，见 dismissed_theme

    ## 提案与写入之间隔着一个人

    这里返回的每一条都是提案：`ThemeProposal` 不落库，`RankingProposal` 也不
    落库。用户接受之后，前端把它变成编辑器里的一条未保存草稿，随整集
    `PUT /criteria` 保存 —— 与自由输入框解构出来的准则走的是同一条路。
    """
    if client is None:
        raise HTTPException(503, "ANTHROPIC_API_KEY is not configured on the API process")

    scoped = repo.for_user(user.id)
    notes = await scoped.recent_feedback()
    current = await scoped.current_criteria()

    themes = await induce_themes(notes, client=client)
    dismissed = await scoped.dismissed_themes()
    themes = [t for t in themes if dismissal_key(t) not in dismissed]
    themes.sort(key=lambda t: t.occurrences, reverse=True)

    proposals = await _propose_for(themes, client=client, existing=existing_criteria(current))

    labelled = (
        await scoped.labelled_with_assessments(current.version) if current is not None else []
    )
    ranking = propose_reordering(current.criteria, labelled) if current is not None else None

    return Suggestions(
        themes=proposals,
        ranking=ranking,
        considered=len(notes),
        labelled=len(labelled),
    )


async def _propose_for(
    themes: list[InducedTheme], *, client: InstrumentedAnthropic, existing: list[str]
) -> list[ThemeProposal]:
    """够格的主题送去解构，不够格的原样带回。

    **不够格的主题必须留在列表里。** 只返回能点的那几条，会让界面在「你还没
    说够」和「你说的这些我归纳不出主题」之间失去区别 —— 而前者只需要再写一条
    理由，后者说明这条路对这个人不奏效。

    `existing` 随每一条提案增长：模型只是被**告知**已有哪些准则，没有保证。连着
    提三条时若不把上一条加进去，后面两条既可能撞在同一个 key 上（重复 key 会让
    整集在保存时被 `CriterionSet` 的校验器拒掉），也可能提出三条同义的准则 ——
    而它们同时被接受的话，那件事在 ROC 权重里的份额就翻了三倍。
    """
    known = list(existing)
    out: list[ThemeProposal] = []
    proposed = 0
    for theme in themes:
        if theme.occurrences < MIN_OCCURRENCES or proposed >= MAX_PROPOSED_THEMES:
            out.append(ThemeProposal(theme=theme))
            continue
        proposal = await _propose(client, theme.theme, known)
        if proposal.criterion is not None:
            known.append(f"- {proposal.criterion.key}: {proposal.criterion.label} (just proposed)")
        proposed += 1
        out.append(ThemeProposal(theme=theme, proposal=proposal))
    return out


class DismissRequest(BaseModel):
    theme_key: str = Field(min_length=1, max_length=80)
    """`ThemeProposal.key` 原样回传 —— 服务端算好的那个，不是前端拼的。"""


@router.post("/criteria/suggestions/dismiss", status_code=204)
async def dismiss_suggestion(body: DismissRequest, user: CurrentUser, repo: RepoDep) -> None:
    """「别再提这条」。**这是这条路上唯一的写入**，而它由人按下。

    归纳模块拿不到 `Repo`，提案不落库 —— 整个反馈回路里能改变系统状态的只有
    两件事：用户保存准则集，以及用户在这里说不要。两件都是显式动作。

    重复按下不是错误（复合主键 `ON CONFLICT DO NOTHING`）。
    """
    await repo.for_user(user.id).dismiss_theme(body.theme_key)
