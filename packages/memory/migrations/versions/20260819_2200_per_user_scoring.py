"""评分归属到人 —— 偏好、准则、分数、状态、花费都带 user_id

Revision ID: 0014_per_user_scoring
Revises: 0013_favorite_soft_delete
Create Date: 2026-08-19

在此之前整个系统只有一份评分：`user_preference` 与 `criterion_set` 是版本化单例，
`listing_valuation` 的主键是 `listing_id` 一列。两个预算不同、通勤目的地不同的用户
跑同一套房子，**后跑的会覆盖先跑的**，而且不会有任何地方报错。

`app_user` / `browse_event` / `favorite`（0011、0012）解决的是"谁看了什么、谁收藏了
什么"。这一条解决的是"**这个分数是给谁算的**"。

## 哪些跟人走，哪些共享

    跟人走   user_preference  criterion_set  listing_valuation
             criterion_assessment  candidate_state  trace_span  work_queue
             listing_label  feedback  watchlist  notification_state

    共享     listing  listing_snapshot  market_baseline  listing_embedding
             suburb_adjacency  valuation_rubric  research_report

`research_report` 共享是刻意的，也是成本上的关键：它是**关于房子的事实**（学区、
规划、周边），不含任何人的偏好。同一套房被两个人收藏，调研只做一次。实测调研占
单套成本的 43%，共享它等于把第二个用户的账单直接砍掉近一半。

`valuation_rubric` 同理共享：它是"我们怎么估值"这件事本身，由运维调、按版本做
eval 归因，不是某个用户的设定。

## 版本号仍然全局递增

`user_preference.version` 保持一个全局序列，主键变成 `(user_id, version)`。**不做
成每人从 1 开始**：那需要一张计数表或 per-user 序列，而它买不到任何东西 ——
版本号的用途是"这个分数按哪一版偏好算的"，全局唯一反而更好排查。

## trace_span 为什么也要

配额要按人算。`run_cost(run_id)` 回答的是"这一轮花了多少"，而产品要问的是"这个
用户今天花了多少" —— 没有这一列就问不出来。它可空：系统级的 span（eval、维护
任务）不属于任何用户。

## 回填

库里只有一个用户，所以历史行全部归给他。**若有数据却没有用户就直接失败** ——
猜一个归属比报错糟糕得多，那会把别人的数据悄悄挂到某个人名下。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014_per_user_scoring"
down_revision: str | None = "0013_favorite_soft_delete"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 加一列 user_id 就够的表（主键不变）。
SIMPLE = ("criterion_assessment", "trace_span", "work_queue", "feedback")

# 主键要从「房源/版本」变成「房源/版本 + 人」的表。
REKEYED: dict[str, tuple[str, ...]] = {
    "user_preference": ("user_id", "version"),
    "criterion_set": ("user_id", "version"),
    "listing_valuation": ("listing_id", "user_id"),
    "candidate_state": ("listing_id", "user_id", "preference_version"),
    "listing_label": ("listing_id", "user_id"),
    "watchlist": ("listing_id", "user_id"),
    "notification_state": ("listing_id", "user_id"),
}

NULLABLE = {"trace_span"}
"""可空的那几张：系统级 span 不属于任何用户。其余都是 NOT NULL —— 一条不知道
算给谁的分数没有意义，让数据库拒掉它。"""


def _sole_user(connection: sa.Connection) -> str | None:
    return connection.execute(
        sa.text("SELECT id FROM app_user ORDER BY created_at LIMIT 1")
    ).scalar()


def upgrade() -> None:
    connection = op.get_bind()
    owner = _sole_user(connection)

    for table in (*SIMPLE, *REKEYED):
        rows = connection.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one()
        # 先建成可空，回填之后再收紧 —— 直接建 NOT NULL 会在有数据的表上失败。
        op.add_column(table, sa.Column("user_id", sa.String(length=36), nullable=True))
        if rows and owner is None:
            raise RuntimeError(
                f"{table} 有 {rows} 行历史数据，但 app_user 是空的 —— 无从判断它们属于谁。"
                " 先登录一次建立用户，或清空这些表。"
            )
        if rows:
            connection.execute(sa.text(f"UPDATE {table} SET user_id = :owner"), {"owner": owner})
        if table not in NULLABLE:
            op.alter_column(table, "user_id", nullable=False)
        op.create_foreign_key(
            f"fk_{table}_user", table, "app_user", ["user_id"], ["id"], ondelete="CASCADE"
        )

    # ── 主键改造
    #
    # 没有任何外键指向这些主键（`preference_version` / `criterion_set_version` 都是
    # 普通整数列，不是 FK），所以直接换掉即可，不必先解开引用。
    for table, columns in REKEYED.items():
        op.drop_constraint(f"{table}_pkey", table, type_="primary")
        op.create_primary_key(f"{table}_pkey", table, list(columns))

    # 配额查询：某个用户在某个时间窗里花了多少。
    op.create_index("ix_trace_span_user_time", "trace_span", ["user_id", "started_at"])
    # 队列按用户取：多用户下一轮 run 只处理一个人的候选。
    op.create_index("ix_work_queue_user", "work_queue", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_work_queue_user", table_name="work_queue")
    op.drop_index("ix_trace_span_user_time", table_name="trace_span")

    # ⚠️ 降级会把多个用户的数据压回单用户形状 —— 若真有多个用户，先跑的和后跑的
    # 会在主键上冲突。所以先删掉"非第一个用户"的行，而不是让 ALTER 报一个
    # 指不向原因的唯一性错误。
    connection = op.get_bind()
    owner = _sole_user(connection)
    if owner is not None:
        for table in REKEYED:
            connection.execute(
                sa.text(f"DELETE FROM {table} WHERE user_id <> :owner"), {"owner": owner}
            )

    for table, _ in REKEYED.items():
        op.drop_constraint(f"{table}_pkey", table, type_="primary")

    op.create_primary_key("user_preference_pkey", "user_preference", ["version"])
    op.create_primary_key("criterion_set_pkey", "criterion_set", ["version"])
    op.create_primary_key("listing_valuation_pkey", "listing_valuation", ["listing_id"])
    op.create_primary_key(
        "candidate_state_pkey", "candidate_state", ["listing_id", "preference_version"]
    )
    op.create_primary_key("listing_label_pkey", "listing_label", ["listing_id"])
    op.create_primary_key("watchlist_pkey", "watchlist", ["listing_id"])
    op.create_primary_key("notification_state_pkey", "notification_state", ["listing_id"])

    for table in (*SIMPLE, *REKEYED):
        op.drop_constraint(f"fk_{table}_user", table, type_="foreignkey")
        op.drop_column(table, "user_id")
