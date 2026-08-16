"""add listing_label — 人工标签，eval 的地面真相

Revision ID: 0008_listing_label
Revises: 0007_eval_run_attribution
Create Date: 2026-08-16

上一版把 golden set 放在 `eval/golden/valuation.toml` 里手填。那个形状有两个
问题：标注和「看房源」是两件分开的事（于是永远不会去标），而 TOML 里没有地方
记录这条标签是在哪个版本的偏好下给出的。

这张表让标注回到卡片上，并带上归因。

## 两轴的标签形状不同

    fit         1–5 主观评分     只有用户知道「多符合我的偏好」
    sold_price  真实成交价       市场裁决「这个价合不合理」

value 轴刻意**不是**一个 1–5 的评分。让人凭感觉打分是把它当成偏好，而它不是；
让模型打分更糟 —— `value_score` 本来就是模型产出的，标签也归模型的话，
`precision_at_10_value` 测的是模型与自己一致，很高、很稳、毫无信息。

⚠️ `sold_price` **不能自动回填**：维州政府只发布 suburb 中位价，不发布逐笔成交。
所以现在是成交后手工录一个数，口子留在这里等逐笔数据源。

## 为什么不复用 `watchlist.sold_price`

那一列是「我关注的这套后来卖了多少」，属于 §5.4 的关注列表；它要求先把房源加进
关注列表才能记。这里要的是「任何一套被标注过的房源的地面真相」，两者的**population
不同**。留着那一列不动，本表是 eval 用途的权威来源。

## 为什么覆盖式而不是 append-only

这里记的是「你现在怎么看这套房子」，不是需要审计的决策流水。`labelled_at` 加两个
版本号已经说明了它属于哪个时期；保留历次修改只会让「当前标签是哪条」变成一个
需要查询的问题。价格历史需要 append-only，一句主观评分不需要。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_listing_label"
down_revision: str | None = "0007_eval_run_attribution"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "listing_label",
        sa.Column("listing_id", sa.String(length=64), nullable=False),
        sa.Column("fit", sa.Integer(), nullable=True),
        sa.Column("sold_price", sa.Integer(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("labelled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("preference_version", sa.Integer(), nullable=True),
        sa.Column("criterion_set_version", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["listing_id"], ["listing.id"]),
        sa.PrimaryKeyConstraint("listing_id"),
        # 契约层的 `ListingLabel` 已经校验过一次，但**本项目所有写入都是裸 SQL**，
        # 绕过 Pydantic 轻而易举。把范围钉在数据库上 —— 一个越界的 7 分会静默
        # 改变 Spearman 的秩和 precision 的分子，而没有任何下游会发现。
        sa.CheckConstraint("fit IS NULL OR fit BETWEEN 1 AND 5", name="ck_label_fit_range"),
        sa.CheckConstraint(
            "sold_price IS NULL OR sold_price > 0", name="ck_label_sold_price_positive"
        ),
    )


def downgrade() -> None:
    op.drop_table("listing_label")
