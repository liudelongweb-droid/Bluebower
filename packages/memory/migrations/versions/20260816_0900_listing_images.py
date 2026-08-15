"""add listing_snapshot.image_templates

Revision ID: 0005_listing_images
Revises: 0004_price_guide_text
Create Date: 2026-08-16

房源照片的 URL 模板列表，形如
`https://i2.au.reastatic.net/{size}/<hash>/image.jpg`。

**存模板而不是定死尺寸的 URL**：`{size}` 填什么是展示层的决定 —— 列表缩略图
`360x270`、展开大图 `800x600` 都来自同一份数据。采集期挑一个写死，等于让
「换个尺寸」变成一次重新解析。

**放快照而不是 `listing`**：中介会换图加图，而快照就是「这一刻这套房子长什么样」
的 append-only 记录。

⚠️ `server_default` 不是可选的：本项目所有写入都是裸 SQL，SQLAlchemy 的
`default=` 永不触发，没有它这一列在旧行和新插入上都会是 NULL 而非 `[]` ——
而 `NULL` 与「这套房子没有照片」在下游是两件事。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_listing_images"
down_revision: str | None = "0004_price_guide_text"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "listing_snapshot",
        sa.Column(
            "image_templates",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("listing_snapshot", "image_templates")
