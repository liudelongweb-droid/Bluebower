"""add eval_run.subset and eval_run.criterion_set_version

Revision ID: 0007_eval_run_attribution
Revises: 0006_listing_floorplans
Create Date: 2026-08-16

`eval_run` 建表时（0001）只有 `rubric_version` 做归因。此后两件事变了，各让它
少了一个维度：

**`subset`** —— §7 的 Prompt CI 分层跑（PR 跑 10 条 smoke，merge 跑全量）。
两者的 precision 不可比：分母不同、覆盖的房源不同。没有这一列，两种运行会串成
同一条曲线，PR 与 merge 的交替看起来像剧烈的质量波动，而回归门禁会拿 smoke
去比 full，随机地红。

**`criterion_set_version`** —— fit_score 现在由用户准则算出（PR 9/13），不再来自
模型。`rubric_version` 因此只能解释 value_score 的变化；改一条准则或重排一次
优先级会让所有 fit_score 平移，而 eval 曲线上没有任何字段能归因到它。这正是
`rubric_version` 当初存在的理由，只是那个理由现在多了一个来源。

两列都可空：历史行没有这些信息，**不要回填一个猜测**。NULL 表示「那次运行时
还没有这个概念」，填一个默认值会让它看起来像一次真实的观测。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_eval_run_attribution"
down_revision: str | None = "0006_listing_floorplans"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("eval_run", sa.Column("subset", sa.String(length=32), nullable=True))
    op.add_column("eval_run", sa.Column("criterion_set_version", sa.Integer(), nullable=True))
    # 门禁每次都按 (kind, subset, variant) 取最近两行 —— 这是它唯一的查询形状。
    op.create_index(
        "ix_eval_run_series",
        "eval_run",
        ["kind", "subset", "variant", "started_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_eval_run_series", table_name="eval_run")
    op.drop_column("eval_run", "criterion_set_version")
    op.drop_column("eval_run", "subset")
