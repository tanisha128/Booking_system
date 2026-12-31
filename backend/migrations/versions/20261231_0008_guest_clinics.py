"""Guest visits: sample clinics that delete themselves.

A clinic with guest_until set is a visitor's sample clinic, full of made-up data, and is
removed once that time has passed.

live_guest_tenants() and delete_expired_guest_tenants() are SECURITY DEFINER because they act
across clinics, and row-level security hides every clinic from the runtime role until one is
chosen. The first only counts sample clinics, to cap how many exist at once. The second only
ever deletes clinics whose guest_until has passed: a real clinic has no guest_until, so it can
never match. It deletes children before parents, in the order the foreign keys require.

The call log stays append-only: its trigger now makes one exception, deleting the rows of a
sample clinic whose time is up. A real clinic's calls can still never be changed or deleted.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-31 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Every table with a tenant_id, children before the tables they point at.
_DELETE_ORDER = (
    "messages",
    "booking_change_requests",
    "slot_holds",
    "bookings",
    "handoffs",
    "call_events",
    "calls",
    "idempotency_keys",
    "users",
    "working_hours",
    "time_off",
    "staff_services",
    "staff",
    "services",
    "customers",
    "phone_numbers",
)


_REJECT_CHANGE = """
        CREATE OR REPLACE FUNCTION reject_append_only_change() RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
{exception}
                RAISE EXCEPTION '% is append-only; % is not allowed', TG_TABLE_NAME, TG_OP
                    USING ERRCODE = 'restrict_violation';
            END
            $$
"""
# Only for a whole sample clinic going at the end of its visit.
_EXPIRED_SAMPLE_CLINIC = """
                IF TG_OP = 'DELETE' THEN
                    IF EXISTS (
                        SELECT 1 FROM public.tenants t
                        WHERE t.id = OLD.tenant_id AND t.guest_until <= now()
                    ) THEN
                        RETURN OLD;
                    END IF;
                END IF;"""


def upgrade() -> None:
    op.add_column("tenants", sa.Column("guest_until", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        """
        CREATE FUNCTION live_guest_tenants()
            RETURNS bigint
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp
            AS $$
                SELECT count(*) FROM public.tenants WHERE guest_until > now()
            $$
        """
    )
    op.execute(_REJECT_CHANGE.format(exception=_EXPIRED_SAMPLE_CLINIC))
    deletes = "\n".join(
        f"                DELETE FROM public.{table} WHERE tenant_id = ANY(gone);"  # noqa: S608
        for table in _DELETE_ORDER
    )
    op.execute(
        f"""
        CREATE FUNCTION delete_expired_guest_tenants()
            RETURNS integer
            LANGUAGE plpgsql VOLATILE SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp
            AS $$
            DECLARE
                gone uuid[];
            BEGIN
                SELECT coalesce(array_agg(id), '{{}}') INTO gone FROM public.tenants
                WHERE guest_until IS NOT NULL AND guest_until <= now();
                IF cardinality(gone) = 0 THEN
                    RETURN 0;
                END IF;
{deletes}
                DELETE FROM public.tenants WHERE id = ANY(gone);
                RETURN cardinality(gone);
            END
            $$
        """  # noqa: S608 - the table names are the constants above
    )


def downgrade() -> None:
    op.execute(_REJECT_CHANGE.format(exception=""))
    op.execute("DROP FUNCTION delete_expired_guest_tenants()")
    op.execute("DROP FUNCTION live_guest_tenants()")
    op.drop_column("tenants", "guest_until")
