"""Pre-tenant lookups: find a login by email and a tenant by dialed number.

These two questions must be answered before any tenant is known, when row-level
security hides every row from the runtime role. Each function runs with its
owner's rights (SECURITY DEFINER) and answers exactly one narrow question, so the
runtime role gains no general way around RLS. search_path is pinned and the table
is schema-qualified so a caller cannot redirect them to objects of its own.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-03 10:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION auth_find_user(p_email text)
            RETURNS TABLE (
                id uuid,
                tenant_id uuid,
                password_hash text,
                role text,
                staff_id uuid,
                is_active boolean
            )
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp
            AS $$
                SELECT u.id, u.tenant_id, u.password_hash, u.role::text, u.staff_id, u.is_active
                FROM public.users u
                WHERE u.email = p_email
            $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION resolve_tenant_by_phone_number(p_e164 text)
            RETURNS uuid
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp
            AS $$
                SELECT p.tenant_id FROM public.phone_numbers p WHERE p.e164 = p_e164
            $$
        """
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION resolve_tenant_by_phone_number(text)")
    op.execute("DROP FUNCTION auth_find_user(text)")
