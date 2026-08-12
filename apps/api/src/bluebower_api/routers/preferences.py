"""偏好编辑 + 反馈闭环。design.md §5.1 / §5.5 / §9。

⚠️ **每次写入都产生新版本行**（append-only）。这是 §5.1.1 失效检测的基础：
`changed_at` 参与时间比较，`version` 做归因。

⚠️ 权重滑块会在几分钟内产生十几次写入 —— 这没关系，**debounce 在读端**
（失效查询里的 `AND p.changed_at < now() - interval '10 minutes'`）。
把 debounce 放在读端而非写端，是因为写端 debounce 会丢掉中间版本的审计轨迹。
"""

from __future__ import annotations

from datetime import UTC, datetime

from bluebower_contracts import Feedback, UserPreference
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..deps import PoolDep, RepoDep

router = APIRouter(tags=["preferences"])


@router.get("/preferences", response_model=UserPreference)
async def current_preference(repo: RepoDep) -> UserPreference:
    try:
        return await repo.current_preference()
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


class PreferenceUpdate(BaseModel):
    payload: dict[str, object]


class PreferenceVersionInfo(BaseModel):
    version: int
    changed_at: str
    will_trigger_backfill: bool
    """收窄 vs 放宽的成本差异很大（§5.1.2）—— 前端应当提示用户。"""


@router.put("/preferences", response_model=PreferenceVersionInfo)
async def update_preference(body: PreferenceUpdate, pool: PoolDep) -> PreferenceVersionInfo:
    now = datetime.now(UTC)
    async with pool.acquire() as conn:
        version = await conn.fetchval(
            "INSERT INTO user_preference (changed_at, payload) VALUES ($1,$2) RETURNING version",
            now,
            body.payload,
        )
    return PreferenceVersionInfo(
        version=int(version),
        changed_at=now.isoformat(),
        # 任何偏好变更都会让存量评分失效（scored_at < changed_at）。
        # debounce 后才真正进入重评集合。
        will_trigger_backfill=True,
    )


@router.post("/feedback", status_code=201)
async def submit_feedback(body: Feedback, pool: PoolDep) -> dict[str, str]:
    """§5.5 自然语言反馈闭环。

    `reason` 同时是 §5.6 方案 C 的 embedding 输入 ——
    支撑「这套房命中了我过去拒绝的理由」这个检索（阶段 8）。
    """
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO feedback (listing_id, verdict, reason, created_at) "
            "VALUES ($1,$2,$3,$4)",
            body.listing_id,
            body.verdict,
            body.reason,
            body.created_at,
        )
    return {"status": "recorded"}
