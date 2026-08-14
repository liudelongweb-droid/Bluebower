"""criterion_set and criterion_assessment

Revision ID: 0003_criteria
Revises: 0002_server_defaults
Create Date: 2026-08-15

准则化打分的存储。两张表，分开的理由各自不同：

`criterion_set` 不并进 `user_preference.payload` —— 两者变更节奏不同。改一个通知
阈值不该让所有房源的准则判定失效，而增删一条准则必须让 fit_score 重算。

`criterion_assessment` 不并进 `listing_valuation` 的 JSON —— eval 要按准则聚合
（「哪条准则覆盖率最低」是 `GROUP BY criterion_key` 的一句 SQL），JSON 里做同样的
事既慢又难读。

**CHECK 约束是这次迁移的重点**：`(verdict = 'unknown') = (score IS NULL)`。
契约层已有同样的校验，但本项目所有写入都是裸 SQL，绕过 Pydantic 轻而易举。
UNKNOWN 带分数意味着有人把「判不了」当成了一档分数，而 `aggregate_fit` 的归一化
正是靠这个区分成立的 —— 混进来一条就足以让覆盖率与 fit_score 同时失真，且不报错。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_criteria"
down_revision: str | None = "0002_server_defaults"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "criterion_set",
        sa.Column("version", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint("version"),
    )
    op.create_index("ix_criterion_set_changed_at", "criterion_set", ["changed_at"])

    op.create_table(
        "criterion_assessment",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("listing_id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("criterion_set_version", sa.Integer(), nullable=False),
        sa.Column("criterion_key", sa.String(length=64), nullable=False),
        sa.Column("verdict", sa.String(length=12), nullable=False),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("assessed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["listing_id"], ["listing.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "(verdict = 'unknown') = (score IS NULL)",
            name="ck_assessment_unknown_has_no_score",
        ),
    )
    op.create_index("ix_criterion_assessment_listing_id", "criterion_assessment", ["listing_id"])
    op.create_index("ix_criterion_assessment_run_id", "criterion_assessment", ["run_id"])
    op.create_index(
        "ix_criterion_assessment_criterion_key", "criterion_assessment", ["criterion_key"]
    )
    op.create_index(
        "ix_assessment_listing_version",
        "criterion_assessment",
        ["listing_id", "criterion_set_version"],
    )


def downgrade() -> None:
    op.drop_table("criterion_assessment")
    op.drop_index("ix_criterion_set_changed_at", table_name="criterion_set")
    op.drop_table("criterion_set")
