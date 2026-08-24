"""dismissed_theme —— 「别再提这条」，以及 feedback.verdict 那条该有却没有的 CHECK

Revision ID: 0018_dismissed_theme
Revises: 0017_sold_facts
Create Date: 2026-08-24

## 一张只回答一个问题的表

主题归纳（§5.5）每次都是重新读一遍全部反馈理由，它没有记忆。用户按下「别再提
这条」之后，如果这个动作不落库，下一次打开准则页同一条提案会原样再出现 ——
而一个反复提出已被拒绝的建议的界面，会被整块学会忽略，连带埋掉真正有用的那几条。

主题本身**不落库**（它是每次算出来的提案，见 `ThemeProposal`）。这张表只存
「这个键我说过不要」。

⚠️ `theme_key` 由模型生成，只是尽量稳定 —— 同一批理由第二次归纳可能给出一个
略微不同的键，那时被忽略过的主题会再冒出来一次。已知的代价：另一条路是拿理由
原文做哈希，那样连改一个字的同一句话都算新主题，只会更糟。

## 策略要在这里建，不能只往 0015 的 OWNED 里补一行

0015 已经在这个库上跑过了，改它不会重跑（`packages/memory/tests/test_rls_coverage.py`
仍然要求那份清单是全的 —— 它对的是「有没有想到」，不是「跑没跑过」）。所以策略
在本迁移里显式建出来，逐字照抄 0015 的形状：`FOR ALL` 一条策略同时管读与写，
只有 USING 而没有 WITH CHECK 的话，写别人的 user_id 是允许的。

## 顺带补 feedback.verdict 的 CHECK

`verdict` 是闭集（`FeedbackVerdict`），按 CLAUDE.md 的约定该有 CHECK，但初始迁移
漏了 —— 与 0017 补 `listing.status` 是同一件事。在归纳开始按方向分组之前补上：
写错一个值（`'Liked'`、`'skipped '`）数据库照收，而 `WHERE verdict = 'skipped'`
从此匹配不到那一行，那条反馈就从负向主题里静默消失了。

⚠️ 值在这里逐字拼出来，不 import `FeedbackVerdict`：迁移必须自洽（同 0014 / 0015 /
0017）。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018_dismissed_theme"
down_revision: str | None = "0017_sold_facts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "bluebower_app"
POLICY = "app_user_owns_row"

_VERDICTS = "'liked', 'skipped'"


def upgrade() -> None:
    op.create_table(
        "dismissed_theme",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("theme_key", sa.String(length=80), nullable=False),
        sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["app_user.id"], ondelete="CASCADE"),
        # 一人一键一行 —— 忽略是状态不是流水。重复按下靠主键挡掉，
        # 而不是靠应用层先查后插（那中间有竞态）。
        sa.PrimaryKeyConstraint("user_id", "theme_key"),
    )

    op.execute("ALTER TABLE dismissed_theme ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY {POLICY} ON dismissed_theme
            FOR ALL TO {APP_ROLE}
            USING (user_id = current_setting('app.user_id', true))
            WITH CHECK (user_id = current_setting('app.user_id', true))
        """
    )

    op.create_check_constraint("ck_feedback_verdict", "feedback", f"verdict IN ({_VERDICTS})")
    # 归纳每次都问「这个人最近 N 条带理由的反馈」，按时间倒序。
    op.create_index("ix_feedback_user_created", "feedback", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_feedback_user_created", table_name="feedback")
    op.drop_constraint("ck_feedback_verdict", "feedback", type_="check")
    op.execute(f"DROP POLICY IF EXISTS {POLICY} ON dismissed_theme")
    op.drop_table("dismissed_theme")
