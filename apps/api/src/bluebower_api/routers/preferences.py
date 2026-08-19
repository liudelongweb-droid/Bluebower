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
    CriterionProposal,
    CriterionSet,
    Feedback,
    UserPreference,
    weights_from_ranking,
)
from bluebower_telemetry import CACHE_TTL_1H, ROUTES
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

    这是 API 进程里唯一一处模型调用。它不落库 —— 返回的是**提案**，用户在
    编辑器里看过、补全参数（尤其是模型不可能知道的坐标）之后，才随整集
    `PUT /criteria` 一起保存。解构与写入分开，用户始终有否决权。

    ⚠️ 走 `parse()` 而非 `create()`：`CriterionProposal` 的校验器要求
    `criterion` 与 `rejection_reason` **恰好一个**非空。让模型自由发挥文本再
    自己解析，等于把这条不变式交给正则去守。
    """
    if client is None:
        raise HTTPException(503, "ANTHROPIC_API_KEY is not configured on the API process")

    current = await repo.for_user(user.id).current_criteria()
    taken = sorted(c.key for c in current.criteria) if current else []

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
                    f"Existing criterion keys (do not reuse): {taken or 'none'}\n\n"
                    f"Buyer's sentence:\n{body.text}"
                ),
            }
        ],
        span_name="llm.criterion_proposal",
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
