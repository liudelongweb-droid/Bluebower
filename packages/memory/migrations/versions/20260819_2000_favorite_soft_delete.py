"""favorite 加显式状态 —— 取消收藏是一条信号，不是一次遗忘

Revision ID: 0013_favorite_soft_delete
Revises: 0012_browse_and_favorite
Create Date: 2026-08-19

0012 里取消收藏走的是 DELETE。那样做丢掉的东西比看上去多：**"收了又取消"是一条
真实的负向信号**，而且是最强的那一类 —— 用户看过、认真到愿意收藏、然后改了主意。
删掉之后，这套房子在库里与从未被看上过的房子毫无区别。

## 为什么是状态列而不是一个可空的 `removed_at`

拿"时间戳是不是 NULL"隐含状态，读侧每一条查询都得记得写 `IS NULL`；漏写不会报错，
只会把取消掉的房源当成还在清单里 —— 这类错误没有任何下游会发现。

而且本项目已经有既定做法：`listing.status`、`candidate_state.state`、
`criterion_assessment.verdict` 全是「字符串列 + CHECK 约束」。再发明一种表达状态的
方式，只会让下一个人每张表都要重新判断"这里的状态藏在哪"。

## 三个时间字段各管一件事

    created_at          第一次收藏的时刻，**永不改变**
    status_changed_at   最近一次状态翻转的时刻
    （snapshot 那边）    房源本身的变化，与收藏无关

重新收藏不重置 `created_at`：「什么时候第一次进了我的清单」比「最近一次」更有
信息量，而「最近一次」由 `status_changed_at` 承担。

⚠️ 这不保留完整的开关历史 —— 收了取消收了取消，只留得下最后一次翻转。真要完整
历史那是一张事件表，而目前没有任何消费方需要它。这里存的是**状态**。

## `server_default` 不是可选的

本项目所有写入都是裸 SQL，`default=` 是 SQLAlchemy 的 Python 侧默认值，裸 SQL 的
INSERT 省略该列时拿到的是 NULL 而不是默认值 —— `candidate_state.retry_count`
就是这么炸的。所以 `status` 必须有 DB 侧默认值。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_favorite_soft_delete"
down_revision: str | None = "0012_browse_and_favorite"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "favorite",
        sa.Column(
            "status", sa.String(length=16), nullable=False, server_default=sa.text("'active'")
        ),
    )
    # 已有的行都是当时还收藏着的，翻转时刻只能取它们的收藏时刻 —— 那是我们知道的
    # 最后一个真实时间点。写 now() 会凭空造出一个从未发生过的状态变更。
    op.add_column("favorite", sa.Column("status_changed_at", sa.DateTime(timezone=True)))
    op.execute("UPDATE favorite SET status_changed_at = created_at")
    op.alter_column("favorite", "status_changed_at", nullable=False)

    op.create_check_constraint("ck_favorite_status", "favorite", "status IN ('active', 'removed')")
    # 部分索引：只索引还在清单里的。看板问的永远是「我现在收藏了哪些」，
    # 取消掉的那些只在做偏好学习时才回头查。
    op.create_index(
        "ix_favorite_active",
        "favorite",
        ["user_id", "created_at"],
        postgresql_where=sa.text("status = 'active'"),
    )


def downgrade() -> None:
    # 降级会**丢掉取消收藏的记录** —— 那些行会重新变得与"当前收藏"无法区分。
    # 所以先删掉它们，而不是留下一批语义已经变了的行。
    op.execute("DELETE FROM favorite WHERE status = 'removed'")
    op.drop_index("ix_favorite_active", table_name="favorite")
    op.drop_constraint("ck_favorite_status", "favorite", type_="check")
    op.drop_column("favorite", "status_changed_at")
    op.drop_column("favorite", "status")
