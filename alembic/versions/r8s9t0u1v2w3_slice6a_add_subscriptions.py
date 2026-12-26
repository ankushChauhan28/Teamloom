"""slice6a_add_subscriptions

Revision ID: r8s9t0u1v2w3
Revises: q7r8s9t0u1v2
Create Date: 2026-12-26 23:58:00.000000

"""
import logging

from alembic import op
import sqlalchemy as sa

logger = logging.getLogger("alembic.runtime.migration")

# revision identifiers, used by Alembic.
revision = "r8s9t0u1v2w3"
down_revision = "q7r8s9t0u1v2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "subscriptions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=50),
            server_default="pending_payment",
            nullable=False,
        ),
        sa.Column("plan_code", sa.String(length=50), nullable=True),
        sa.Column("billing_cycle", sa.String(length=20), nullable=True),
        sa.Column("seat_limit", sa.Integer(), nullable=True),
        sa.Column("current_period_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('pending_payment', 'active', 'past_due', 'read_only', 'cancel_at_period_end', 'deleted')",
            name="check_subscription_status",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_subscriptions_id"), "subscriptions", ["id"], unique=False)
    op.create_index(
        op.f("ix_subscriptions_organization_id"),
        "subscriptions",
        ["organization_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_subscriptions_status"),
        "subscriptions",
        ["status"],
        unique=False,
    )

    conn = op.get_bind()
    anomalies = conn.execute(
        sa.text(
            "SELECT id, name, status FROM organizations "
            "WHERE is_internal = false AND status != 'pending_payment' "
            "ORDER BY id"
        )
    ).fetchall()
    for org_id, org_name, org_status in anomalies:
        msg = (
            f"Non-internal organization id={org_id} name={org_name!r} "
            f"has Organization.status={org_status!r} (expected 'pending_payment'); "
            "backfilling subscription as 'pending_payment'."
        )
        logger.warning(msg)
        print(f"WARNING: {msg}")

    conn.execute(
        sa.text(
            "INSERT INTO subscriptions (organization_id, status) "
            "SELECT id, CASE WHEN is_internal THEN 'active' ELSE 'pending_payment' END "
            "FROM organizations"
        )
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_subscriptions_status"), table_name="subscriptions")
    op.drop_index(op.f("ix_subscriptions_organization_id"), table_name="subscriptions")
    op.drop_index(op.f("ix_subscriptions_id"), table_name="subscriptions")
    op.drop_table("subscriptions")
