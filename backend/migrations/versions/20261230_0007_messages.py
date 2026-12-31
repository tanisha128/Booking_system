"""Text messages to patients: the outbox the worker sends from.

tenants_with_messages_to_send() and tenants_with_bookings_soon() are SECURITY DEFINER because
the worker must find, across all clinics, which ones have texts to send or reminders to queue,
and row-level security hides every row from the runtime role until a clinic is chosen. Each
answers only that question, returning clinic ids and nothing else; the work itself then runs in
each clinic's own transaction under its RLS policy.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-30 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "messages",
        sa.Column("booking_id", sa.Uuid(), nullable=True),
        sa.Column(
            "kind",
            sa.Enum(
                "booking_confirmed",
                "booking_moved",
                "booking_cancelled",
                "reminder",
                "test",
                name="message_kind",
                native_enum=False,
                create_constraint=True,
                length=17,
            ),
            nullable=False,
        ),
        sa.Column("to_phone", sa.Text(), nullable=False),
        sa.Column("recipient_name", sa.Text(), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("appointment_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "queued",
                "sending",
                "sent",
                "delivered",
                "failed",
                "not_sent",
                name="message_status",
                native_enum=False,
                create_constraint=True,
                length=9,
            ),
            nullable=False,
        ),
        sa.Column("provider", sa.Text(), nullable=True),
        sa.Column("provider_message_id", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("attempts", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "send_after",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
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
            "to_phone ~ '^\\+[1-9][0-9]{6,14}$'", name=op.f("ck_messages_to_phone_e164_format")
        ),
        sa.CheckConstraint(
            "char_length(body) BETWEEN 1 AND 1000", name=op.f("ck_messages_body_length")
        ),
        sa.CheckConstraint(
            "(kind = 'test') = (booking_id IS NULL)", name=op.f("ck_messages_booking_matches_kind")
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_messages_attempts_not_negative")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "booking_id"],
            ["bookings.tenant_id", "bookings.id"],
            name=op.f("fk_messages_tenant_id_booking_id_bookings"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_messages_tenant_id_tenants")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_messages")),
    )
    op.create_index(
        "uq_messages_one_reminder",
        "messages",
        ["tenant_id", "booking_id", "appointment_at"],
        unique=True,
        postgresql_where=sa.text("kind = 'reminder'"),
    )
    op.create_index(
        op.f("ix_messages_tenant_id_created_at"), "messages", ["tenant_id", "created_at"]
    )
    op.create_index(
        op.f("ix_messages_tenant_id_booking_id"), "messages", ["tenant_id", "booking_id"]
    )
    op.create_index(
        "ix_messages_due",
        "messages",
        ["send_after"],
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.execute("ALTER TABLE messages ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON messages "
        "USING (tenant_id = app_current_tenant_id()) "
        "WITH CHECK (tenant_id = app_current_tenant_id())"
    )

    op.execute(
        """
        CREATE FUNCTION tenants_with_messages_to_send()
            RETURNS SETOF uuid
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp
            AS $$
                SELECT DISTINCT m.tenant_id FROM public.messages m
                WHERE (m.status = 'queued' AND m.send_after <= now())
                   OR (m.status = 'sending' AND m.provider_message_id IS NOT NULL
                       AND m.updated_at > now() - interval '1 day')
            $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION tenants_with_bookings_soon()
            RETURNS SETOF uuid
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp
            AS $$
                SELECT DISTINCT b.tenant_id FROM public.bookings b
                WHERE b.status = 'confirmed'
                  AND b.starts_at > now() AND b.starts_at <= now() + interval '1 day'
            $$
        """
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION tenants_with_bookings_soon()")
    op.execute("DROP FUNCTION tenants_with_messages_to_send()")
    # Dropping the table also drops its policy and indexes.
    op.drop_table("messages")
