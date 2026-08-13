"""server_default for columns that raw-SQL INSERTs omit

Revision ID: 0002_server_defaults
Revises: 0001_initial
Create Date: 2026-08-13

`models.py` 上原本只有 SQLAlchemy 的 `default=`（Python 侧，仅 ORM 插入时生效）。
本项目**所有写入都是裸 SQL**，于是 `repo.mark_state()` 省略 `retry_count` 时
拿到的是 NULL 而不是 0：

    NotNullViolationError: null value in column "retry_count"
    of relation "candidate_state" violates not-null constraint

四列一起补上 DB 侧默认值。另外把已有的 NULL 回填掉 —— 上一轮失败的写入
可能已经留下脏行（`candidate_state` 的 INSERT 是在事务外单独执行的）。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_server_defaults"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEFAULTS: tuple[tuple[str, str, str], ...] = (
    ("candidate_state", "retry_count", "0"),
    ("listing", "source", "'domain_api'"),
    ("listing", "status", "'still_listed'"),
    ("research_report", "degraded", "false"),
)


def upgrade() -> None:
    for table, column, default in _DEFAULTS:
        op.execute(f"UPDATE {table} SET {column} = {default} WHERE {column} IS NULL")
        op.alter_column(table, column, server_default=sa.text(default))


def downgrade() -> None:
    for table, column, _ in _DEFAULTS:
        op.alter_column(table, column, server_default=None)
