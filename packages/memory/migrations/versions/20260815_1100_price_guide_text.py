"""widen listing_snapshot.price_guide_text to Text

Revision ID: 0004_price_guide_text
Revises: 0003_criteria
Create Date: 2026-08-15

`price_guide_text` 原为 `VARCHAR(64)`，实测装不下真实文案：

    Expressions of Interest Close Tue 18 Aug 3.00pm — Indicative price: $2,100,000 - $2,300,000

91 字符。EOI / 拍卖房源的价格文案是「截止时间 + 指示价区间」拼起来的，而这类
文案没有可靠的长度上限 —— 中介想写多长就写多长。所以改 Text，而不是换一个
更大的 varchar 再赌一次。

**这个 bug 只有真写库才会暴露。** 解析、判定、聚合的验证全程走内存，
`StringDataRightTruncationError` 是接线的第一份回报。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_price_guide_text"
down_revision: str | None = "0003_criteria"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "listing_snapshot",
        "price_guide_text",
        existing_type=sa.String(length=64),
        type_=sa.Text(),
        existing_nullable=True,
    )


def downgrade() -> None:
    # 回退会截断超长文案 —— 先裁剪再收窄，否则 ALTER 直接失败。
    op.execute("UPDATE listing_snapshot SET price_guide_text = left(price_guide_text, 64)")
    op.alter_column(
        "listing_snapshot",
        "price_guide_text",
        existing_type=sa.Text(),
        type_=sa.String(length=64),
        existing_nullable=True,
    )
