"""add notification_state.last_notified_criterion_set_version

Revision ID: 0010_notify_criteria_ver
Revises: 0009_fit_scale_to_ten
Create Date: 2026-08-16

去重规则里有一条「任一分数较上次通知实质提高（+10）」，而它只在**同一套评分
定义**下成立。`last_notified_rubric_version` 已经守住了一半，但 rubric 只解释得了
`value_score` —— `fit_score` 现在由用户准则算出（PR 9/13），改一条准则或重排一次
优先级会让所有 fit 整体平移。

少了这一列，一次准则重排会被读成「几十套房子同时变好了 +12 分」，然后发出一封
关于 rubric 而不是关于房子的邮件。7 天安静期能压住频率，压不住这个误读。

⚠️ revision id 要短于 32 字符 —— `alembic_version.version_num` 是 varchar(32)，
超了会在 DDL 成功之后、写版本号时才失败，留下一个「表改了但版本没记」的半截状态。

可空：历史行没有这个信息。**不要回填一个猜测** —— NULL 与「当时的准则版本」
不相等，于是那些行的 +10 判据自动停用，而这正是想要的行为（我们确实不知道
它们是在哪一版准则下发出的）。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_notify_criteria_ver"
down_revision: str | None = "0009_fit_scale_to_ten"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "notification_state",
        sa.Column("last_notified_criterion_set_version", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("notification_state", "last_notified_criterion_set_version")
