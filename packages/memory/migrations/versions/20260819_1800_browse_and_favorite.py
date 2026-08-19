"""add browse_event + favorite — 浏览与收藏，第一批带 user_id 的表

Revision ID: 0012_browse_and_favorite
Revises: 0011_app_user
Create Date: 2026-08-19

浏览器扩展此前把抓到的东西写成磁盘文件。这两张表是它的落点。

## 三层，各自回答一个问题

    browse_event      时间戳 + id，每次浏览一行      「看过几次、什么时候」
    listing_snapshot  完整内容，变了才追加（已存在）  「那时候它长什么样」
    favorite          一人一房一行                    「哪些在我的清单里」

按浏览次数存内容的代价是实打实的：一份 payload 64 KB，同一套房子看十次就是
640 KB，而十份里通常只有一两份真的不同。反过来，只在"第一次见到"时存内容又会
丢掉改价和换图 —— 而降价检测（偏好里的 `price_drop_pct`）要的正是这些变化。
所以是**每次记浏览、变了才记内容**。

## 这两张表带 user_id，其余仍然不带

`browse_event` / `favorite` 天生属于某个人，没有 user_id 就没有意义。既有的
20 来张表仍然是单用户的 —— 给它们加租户列还要重写每一条裸 SQL 查询，那是独立
的一步。这里先把新表的形状定对，免得将来再改一次。

外键 `ON DELETE CASCADE` 指向 app_user：删号必须连带删掉这个人的浏览与收藏，
而这在做到"用户可以删除自己的数据"之前就该是数据库层面的保证，不是应用层的
自觉。指向 `listing` 的外键刻意**不**级联 —— 房源不会被删（`sold` 也保留，
它是 eval 的标签源）。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_browse_and_favorite"
down_revision: str | None = "0011_app_user"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "browse_event",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("listing_id", sa.String(length=64), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["listing_id"], ["listing.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_browse_event_user_id", "browse_event", ["user_id"])
    op.create_index("ix_browse_event_listing_id", "browse_event", ["listing_id"])
    op.create_index("ix_browse_event_seen_at", "browse_event", ["seen_at"])
    # 「这个人看过这套几次」是最常问的一句，两列一起才走得上索引。
    op.create_index("ix_browse_user_listing", "browse_event", ["user_id", "listing_id"])

    op.create_table(
        "favorite",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("listing_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detected_as", sa.String(length=16), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["listing_id"], ["listing.id"]),
        # 一人一房一行 —— 收藏是状态不是流水。重复的收藏消息靠这个主键挡掉，
        # 而不是靠应用层先查后插（那中间有竞态）。
        sa.PrimaryKeyConstraint("user_id", "listing_id"),
        sa.CheckConstraint(
            "detected_as IN ('user-action', 'on-load')", name="ck_favorite_detected_as"
        ),
    )
    op.create_index("ix_favorite_created_at", "favorite", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_favorite_created_at", table_name="favorite")
    op.drop_table("favorite")
    for name in (
        "ix_browse_user_listing",
        "ix_browse_event_seen_at",
        "ix_browse_event_listing_id",
        "ix_browse_event_user_id",
    ):
        op.drop_index(name, table_name="browse_event")
    op.drop_table("browse_event")
