"""The name each booking is for. People who share a phone number share one customer record.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-22 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("bookings", sa.Column("customer_name", sa.Text(), nullable=True))
    # Keep the names bookings show today, so a later caller on the same phone can't change them.
    # Not the ones saved by mistake (the clinic's own name, "Unknown"): those stay empty and go
    # on showing the customer's name, which is put right when they next give it.
    op.execute(
        """
        UPDATE bookings AS b SET customer_name = c.name
          FROM customers AS c JOIN tenants AS t ON t.id = c.tenant_id
         WHERE c.tenant_id = b.tenant_id AND c.id = b.customer_id
           AND lower(c.name) NOT IN (lower(t.name), 'unknown', 'caller')
        """
    )


def downgrade() -> None:
    op.drop_column("bookings", "customer_name")
