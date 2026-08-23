"""成交价与成交日期，以及两处该有却没有的枚举约束

Revision ID: 0017_sold_facts
Revises: 0016_app_login_role
Create Date: 2026-08-23

## 为什么现在才有这两列

「房子卖了多少钱」是这套系统最终要被检验的那个数：`value_score` 回答的是「这个挂牌
价相对市场证据合不合理」，而市场在成交那一刻给出裁决。此前它只能人手填进
`listing_label.sold_price`（那一列是**标注**，见迁移 0008），因为维州政府只发 suburb
中位价、不发逐笔成交。

已售页面本身就印着成交价 —— 实测 6 Dion Street 的已售详情页：

    price    = {"display": "$1,785,000", "__typename": "SoldPrice"}
    dateSold = {"display": "25 Apr 2026"}

所以这两列存的是**观察到的市场事实**，与 `listing_label.sold_price`（人工标注）
刻意分开：前者答「市场给了多少」，后者答「我记下的是多少」。中介不公布价格时前者
为 NULL 而 status 仍是 sold，那正是 `ValueState.AWAITING_PRICE` —— 等人补。

## 顺带补两条 CHECK

`listing.status` 与 `listing_snapshot.status` 是封闭取值，按 CLAUDE.md 的约定该有
CHECK 约束，但初始迁移漏了（`favorite.status`、`candidate_state.state` 都有）。
在开始真的写 `sold` 之前补上：写错一个值（`"Sold"`、`"sold "`）数据库照收，而
`WHERE status = 'still_listed'` 从此匹配不到那一行 —— 房源从候选池里静默消失。

⚠️ 值在这里逐字拼出来，不 import `ListingStatus`：迁移必须自洽（同 0014 / 0015）。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017_sold_facts"
down_revision: str | None = "0016_app_login_role"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATUSES = "'still_listed', 'under_offer', 'sold', 'withdrawn'"


def upgrade() -> None:
    op.add_column("listing", sa.Column("sold_price", sa.Integer(), nullable=True))
    op.add_column("listing", sa.Column("sold_at", sa.Date(), nullable=True))
    op.create_check_constraint(
        "ck_listing_sold_price_positive", "listing", "sold_price IS NULL OR sold_price > 0"
    )
    # 已售房源退出重评候选池（§5.1.3），而 eval 要按成交找它们 —— 两个方向都要索引。
    op.create_index("ix_listing_sold_at", "listing", ["sold_at"])

    for table in ("listing", "listing_snapshot"):
        op.create_check_constraint(f"ck_{table}_status", table, f"status IN ({_STATUSES})")


def downgrade() -> None:
    for table in ("listing", "listing_snapshot"):
        op.drop_constraint(f"ck_{table}_status", table, type_="check")
    op.drop_index("ix_listing_sold_at", table_name="listing")
    op.drop_constraint("ck_listing_sold_price_positive", "listing", type_="check")
    op.drop_column("listing", "sold_at")
    op.drop_column("listing", "sold_price")
