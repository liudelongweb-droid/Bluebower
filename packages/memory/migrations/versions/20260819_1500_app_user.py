"""add app_user — 登录身份

Revision ID: 0011_app_user
Revises: 0010_notify_criteria_ver
Create Date: 2026-08-19

第一张与"人"有关的表。此前整个系统没有用户概念：`user_preference` 是个 versioned
单例，API 的 `auth_required` 默认为 False，§9.4 写的是"单用户场景下建议 Entra ID"。

## 为什么身份锚点是 `google_sub`

Google 的 `sub` 是这个账号在这个 OAuth client 下永不改变的标识。email 会变，
而且被释放的地址会被重新分配 —— 拿 email 当身份的系统会在某人改邮箱后把他变成
新用户，或者把新用户接到旧用户的数据上。所以 `google_sub` 唯一，email 不唯一。

## 为什么主键是我们自己的 uuid 而不是 `google_sub`

将来接第二个身份提供方时，主键不该带着"这是个 Google 用户"的语义 —— 否则那次
迁移要动每一张引用它的外键。多花一列，换掉一次全库改造。

## 这次**只建表**

既有的 20 来张表仍然没有 `user_id`。看板与 worker 照旧按单用户跑，本迁移不改动
任何既有表，也不加任何外键指向它。租户列与 RLS 是独立的下一步：混在一次迁移里，
出问题时分不清是登录坏了还是查询漏了过滤。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_app_user"
down_revision: str | None = "0010_notify_criteria_ver"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "app_user",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("google_sub", sa.String(length=255), nullable=False),
        # 320 = RFC 5321 的 local(64) + @ + domain(255)。
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=True),
        sa.Column("picture_url", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        # 唯一约束落在 sub 上，不在 email 上 —— 见模块 docstring。
        sa.UniqueConstraint("google_sub", name="uq_app_user_google_sub"),
    )
    op.create_index("ix_app_user_last_seen_at", "app_user", ["last_seen_at"])


def downgrade() -> None:
    op.drop_index("ix_app_user_last_seen_at", table_name="app_user")
    op.drop_table("app_user")
