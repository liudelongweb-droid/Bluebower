"""add listing_snapshot.floorplan_templates

Revision ID: 0006_listing_floorplans
Revises: 0005_listing_images
Create Date: 2026-08-16

户型图的 URL 模板列表，与上一版加的 `image_templates` 同源
（REA 另存页的 `media.floorplans`，形状与 `media.images` 相同）。

**为什么单独一列而不是并进 `image_templates`**：合并能省掉这次迁移，但会
永久丢掉「哪张是户型图」这条信息 —— URL 本身分辨不出来（同一个 CDN、同样的
`{size}/<hash>/image.jpg` 形状，扩展名也不可靠）。而这条信息正是这个字段
存在的理由：户型图对买家的信息密度往往高于照片（房间怎么连、朝向、有没有
「三房但要穿过另一间」的布局），混进一条 20 张的图片流就等于没有。

`server_default` 与上一列同理：本项目所有写入都是裸 SQL，SQLAlchemy 的
`default=` 永不触发。没有它，旧行与新插入都会是 NULL，而 NULL 与
「这套房子没有户型图」在下游是两件事 —— 后者非常常见（中介没上传），
前者是我们自己的 bug。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_listing_floorplans"
down_revision: str | None = "0005_listing_images"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "listing_snapshot",
        sa.Column(
            "floorplan_templates",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("listing_snapshot", "floorplan_templates")
