"""initial schema —— 16 张表 + 三个扩展

Revision ID: 0001_initial
Revises:
Create Date: 2026-08-13

由 `alembic.autogenerate.render_python_code` 从 `models.py` 的 `Base.metadata`
渲染，非手抄。表顺序取自 `metadata.sorted_tables`，已满足外键依赖。

**扩展必须在建表之前** —— `listing_embedding` 用了 pgvector 的 `VECTOR` 类型，
`vector` 扩展不存在时该表建不出来。`cube` 是 `earthdistance` 的硬依赖，
顺序不能颠倒（§5.6 陷阱 2 用 earthdistance 算 suburb 距离）。

⚠️ Azure Database for PostgreSQL 上需先在服务器参数 `azure.extensions` 里放行
VECTOR / CUBE / EARTHDISTANCE，否则这三条 CREATE EXTENSION 会 permission denied。
"""

from __future__ import annotations

from collections.abc import Sequence

import pgvector.sqlalchemy
import sqlalchemy as sa
from alembic import op
from sqlalchemy import Text
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ── 扩展（必须先于建表）
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS cube")
    op.execute("CREATE EXTENSION IF NOT EXISTS earthdistance")

    op.create_table(
        "eval_run",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("rubric_version", sa.String(length=64), nullable=False),
        sa.Column("git_sha", sa.String(length=40), nullable=True),
        sa.Column("variant", sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "listing",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("source_id", sa.String(length=64), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("suburb", sa.String(length=64), nullable=False),
        sa.Column("postcode", sa.String(length=8), nullable=True),
        sa.Column("beds", sa.Integer(), nullable=False),
        sa.Column("baths", sa.Float(), nullable=False),
        sa.Column("carspaces", sa.Integer(), nullable=False),
        sa.Column("property_type", sa.String(length=16), nullable=False),
        sa.Column("land_size_sqm", sa.Integer(), nullable=True),
        sa.Column("latitude", sa.Float(), nullable=True),
        sa.Column("longitude", sa.Float(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source", "source_id", name="uq_listing_source"),
    )
    op.create_index(
        "ix_listing_active", "listing", ["status", "suburb", "property_type"], unique=False
    )
    op.create_index(op.f("ix_listing_property_type"), "listing", ["property_type"], unique=False)
    op.create_index(op.f("ix_listing_status"), "listing", ["status"], unique=False)
    op.create_index(op.f("ix_listing_suburb"), "listing", ["suburb"], unique=False)
    op.create_table(
        "market_baseline",
        sa.Column("suburb", sa.String(length=64), nullable=False),
        sa.Column("property_type", sa.String(length=16), nullable=False),
        sa.Column("quarter", sa.String(length=8), nullable=False),
        sa.Column("median_price", sa.Integer(), nullable=False),
        sa.Column("sale_count", sa.Integer(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("median_price > 0", name="ck_baseline_positive"),
        sa.PrimaryKeyConstraint("suburb", "property_type", "quarter"),
    )
    op.create_index(
        op.f("ix_market_baseline_published_at"), "market_baseline", ["published_at"], unique=False
    )
    op.create_table(
        "suburb_adjacency",
        sa.Column("suburb", sa.String(length=64), nullable=False),
        sa.Column("neighbour", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("suburb", "neighbour"),
    )
    op.create_table(
        "trace_span",
        sa.Column("span_id", sa.String(length=32), nullable=False),
        sa.Column("parent_span_id", sa.String(length=32), nullable=True),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=True),
        sa.Column("listing_id", sa.String(length=64), nullable=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("attributes", postgresql.JSONB(astext_type=Text()), nullable=False),
        sa.Column("payload_input", postgresql.JSONB(astext_type=Text()), nullable=True),
        sa.Column("payload_output", postgresql.JSONB(astext_type=Text()), nullable=True),
        sa.PrimaryKeyConstraint("span_id"),
    )
    op.create_index("ix_span_run_cost", "trace_span", ["run_id", "name"], unique=False)
    op.create_index(op.f("ix_trace_span_listing_id"), "trace_span", ["listing_id"], unique=False)
    op.create_index(op.f("ix_trace_span_name"), "trace_span", ["name"], unique=False)
    op.create_index(
        op.f("ix_trace_span_parent_span_id"), "trace_span", ["parent_span_id"], unique=False
    )
    op.create_index(op.f("ix_trace_span_run_id"), "trace_span", ["run_id"], unique=False)
    op.create_index(op.f("ix_trace_span_trace_id"), "trace_span", ["trace_id"], unique=False)
    op.create_table(
        "user_preference",
        sa.Column("version", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=Text()), nullable=False),
        sa.PrimaryKeyConstraint("version"),
    )
    op.create_index(
        op.f("ix_user_preference_changed_at"), "user_preference", ["changed_at"], unique=False
    )
    op.create_table(
        "valuation_rubric",
        sa.Column("version_hash", sa.String(length=64), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("anchors", postgresql.JSONB(astext_type=Text()), nullable=False),
        sa.PrimaryKeyConstraint("version_hash"),
    )
    op.create_index(
        op.f("ix_valuation_rubric_changed_at"), "valuation_rubric", ["changed_at"], unique=False
    )
    op.create_table(
        "candidate_state",
        sa.Column("listing_id", sa.String(length=64), nullable=False),
        sa.Column("preference_version", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("lane", sa.String(length=16), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["listing_id"], ["listing.id"]),
        sa.PrimaryKeyConstraint("listing_id", "preference_version"),
    )
    op.create_index(op.f("ix_candidate_state_run_id"), "candidate_state", ["run_id"], unique=False)
    op.create_index(op.f("ix_candidate_state_state"), "candidate_state", ["state"], unique=False)
    op.create_table(
        "eval_metric",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("eval_run_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("detail", postgresql.JSONB(astext_type=Text()), nullable=True),
        sa.ForeignKeyConstraint(["eval_run_id"], ["eval_run.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_eval_metric_eval_run_id"), "eval_metric", ["eval_run_id"], unique=False
    )
    op.create_table(
        "feedback",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("listing_id", sa.String(length=64), nullable=False),
        sa.Column("verdict", sa.String(length=8), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["listing_id"], ["listing.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_feedback_listing_id"), "feedback", ["listing_id"], unique=False)
    op.create_table(
        "listing_embedding",
        sa.Column("listing_id", sa.String(length=64), nullable=False),
        sa.Column("feature_vec", pgvector.sqlalchemy.vector.VECTOR(dim=16), nullable=True),
        sa.Column("text_vec", pgvector.sqlalchemy.vector.VECTOR(dim=512), nullable=True),
        sa.Column("feedback_vec", pgvector.sqlalchemy.vector.VECTOR(dim=512), nullable=True),
        sa.Column("embedding_model", sa.String(length=64), nullable=False),
        sa.Column("source_text_hash", sa.String(length=64), nullable=False),
        sa.Column("embedded_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["listing_id"], ["listing.id"]),
        sa.PrimaryKeyConstraint("listing_id"),
    )
    op.create_table(
        "listing_snapshot",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("listing_id", sa.String(length=64), nullable=False),
        sa.Column("snapshot_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("asking_price", sa.Integer(), nullable=True),
        sa.Column("price_guide_text", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("agency", sa.String(length=128), nullable=True),
        sa.Column("auction_date", sa.Date(), nullable=True),
        sa.Column("next_inspection_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("change_kind", sa.String(length=16), nullable=False),
        sa.ForeignKeyConstraint(["listing_id"], ["listing.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_listing_snapshot_listing_id"), "listing_snapshot", ["listing_id"], unique=False
    )
    op.create_index(
        op.f("ix_listing_snapshot_snapshot_at"), "listing_snapshot", ["snapshot_at"], unique=False
    )
    op.create_table(
        "notification_state",
        sa.Column("listing_id", sa.String(length=64), nullable=False),
        sa.Column("last_notified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_notified_fit", sa.Float(), nullable=True),
        sa.Column("last_notified_value", sa.Float(), nullable=True),
        sa.Column("last_notified_reason", sa.String(length=32), nullable=True),
        sa.Column("last_notified_rubric_version", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["listing_id"], ["listing.id"]),
        sa.PrimaryKeyConstraint("listing_id"),
    )
    op.create_table(
        "watchlist",
        sa.Column("listing_id", sa.String(length=64), nullable=False),
        sa.Column("watched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=True),
        sa.Column("sold_price", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["listing_id"], ["listing.id"]),
        sa.PrimaryKeyConstraint("listing_id"),
    )
    op.create_table(
        "listing_valuation",
        sa.Column("listing_id", sa.String(length=64), nullable=False),
        sa.Column("scored_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("preference_version", sa.Integer(), nullable=False),
        sa.Column("rubric_version", sa.String(length=64), nullable=False),
        sa.Column("listing_snapshot_id", sa.BigInteger(), nullable=False),
        sa.Column("fit_score", sa.Float(), nullable=False),
        sa.Column("value_score", sa.Float(), nullable=False),
        sa.Column("fit_rationale", sa.Text(), nullable=False),
        sa.Column("value_rationale", sa.Text(), nullable=False),
        sa.Column("red_flags", postgresql.JSONB(astext_type=Text()), nullable=False),
        sa.Column("comparisons", postgresql.JSONB(astext_type=Text()), nullable=False),
        sa.Column("divergence", postgresql.JSONB(astext_type=Text()), nullable=False),
        sa.Column("confidence", sa.String(length=8), nullable=False),
        sa.CheckConstraint("fit_score BETWEEN 0 AND 100", name="ck_fit_range"),
        sa.CheckConstraint("value_score BETWEEN 0 AND 100", name="ck_value_range"),
        sa.ForeignKeyConstraint(["listing_id"], ["listing.id"]),
        sa.ForeignKeyConstraint(["listing_snapshot_id"], ["listing_snapshot.id"]),
        sa.PrimaryKeyConstraint("listing_id"),
    )
    op.create_index(
        op.f("ix_listing_valuation_fit_score"), "listing_valuation", ["fit_score"], unique=False
    )
    op.create_index(
        op.f("ix_listing_valuation_rubric_version"),
        "listing_valuation",
        ["rubric_version"],
        unique=False,
    )
    op.create_index(
        op.f("ix_listing_valuation_scored_at"), "listing_valuation", ["scored_at"], unique=False
    )
    op.create_index(
        op.f("ix_listing_valuation_value_score"), "listing_valuation", ["value_score"], unique=False
    )
    op.create_table(
        "research_report",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("listing_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("listing_snapshot_id", sa.BigInteger(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=Text()), nullable=False),
        sa.Column("degraded", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["listing_id"], ["listing.id"]),
        sa.ForeignKeyConstraint(["listing_snapshot_id"], ["listing_snapshot.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_research_report_listing_id"), "research_report", ["listing_id"], unique=False
    )


def downgrade() -> None:
    # 逆序 drop —— 外键依赖要求先删引用方。扩展不 drop：可能有其他库对象在用。
    for table in (
        "research_report",
        "listing_valuation",
        "watchlist",
        "notification_state",
        "listing_snapshot",
        "listing_embedding",
        "feedback",
        "eval_metric",
        "candidate_state",
        "valuation_rubric",
        "user_preference",
        "trace_span",
        "suburb_adjacency",
        "market_baseline",
        "listing",
        "eval_run",
    ):
        op.drop_table(table)
