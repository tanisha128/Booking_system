"""Call event numbering, one open handoff per call, hold expiry, tenant-scoped unique keys.

Unique rules now include tenant_id. Without it, a forged insert naming another
tenant's id could learn from the error that the other tenant's row exists, because
unique checks run before foreign key checks.

expire_slot_holds() is SECURITY DEFINER because the worker must clear expired holds
across all tenants, and RLS hides them from the runtime role. It takes no input and
can only delete holds that have already expired.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-04 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "calls",
        sa.Column("next_event_seq", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )

    op.drop_constraint("uq_call_events_call_id_seq", "call_events", type_="unique")
    op.create_unique_constraint(
        "uq_call_events_tenant_id_call_id_seq", "call_events", ["tenant_id", "call_id", "seq"]
    )
    op.drop_constraint(
        "uq_working_hours_staff_id_weekday_start_time", "working_hours", type_="unique"
    )
    op.create_unique_constraint(
        "uq_working_hours_tenant_id_staff_id_weekday_start_time",
        "working_hours",
        ["tenant_id", "staff_id", "weekday", "start_time"],
    )
    op.drop_constraint("pk_staff_services", "staff_services", type_="primary")
    op.create_primary_key(
        "pk_staff_services", "staff_services", ["tenant_id", "staff_id", "service_id"]
    )

    # A retried handoff_to_human tool call must not open a second handoff.
    op.create_index(
        "uq_handoffs_one_open",
        "handoffs",
        ["tenant_id", "call_id"],
        unique=True,
        postgresql_where=sa.text("status <> 'resolved'"),
    )

    op.execute(
        """
        CREATE FUNCTION expire_slot_holds()
            RETURNS integer
            LANGUAGE sql VOLATILE SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp
            AS $$
                WITH expired AS (
                    DELETE FROM public.slot_holds
                    WHERE id IN (
                        SELECT h.id FROM public.slot_holds h
                        WHERE h.expires_at <= now()
                        LIMIT 1000
                    )
                    RETURNING 1
                )
                SELECT count(*)::integer FROM expired
            $$
        """
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION expire_slot_holds()")
    op.drop_index("uq_handoffs_one_open", table_name="handoffs")
    op.drop_constraint("pk_staff_services", "staff_services", type_="primary")
    op.create_primary_key("pk_staff_services", "staff_services", ["staff_id", "service_id"])
    op.drop_constraint(
        "uq_working_hours_tenant_id_staff_id_weekday_start_time", "working_hours", type_="unique"
    )
    op.create_unique_constraint(
        "uq_working_hours_staff_id_weekday_start_time",
        "working_hours",
        ["staff_id", "weekday", "start_time"],
    )
    op.drop_constraint("uq_call_events_tenant_id_call_id_seq", "call_events", type_="unique")
    op.create_unique_constraint("uq_call_events_call_id_seq", "call_events", ["call_id", "seq"])
    op.drop_column("calls", "next_event_seq")
