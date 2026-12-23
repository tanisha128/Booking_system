"""Call events for the voice layer: per-turn latency, and when a caller interrupted.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-05 18:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BEFORE = (
    "'call_started', 'caller_turn', 'agent_turn', 'tool_call', 'tool_result', 'handoff', "
    "'call_ended', 'error'"
)
_AFTER = _BEFORE + ", 'voice_turn', 'barge_in'"


def _allow_event_types(allowed: str) -> None:
    # op.f: this is the full name already, so the naming convention mustn't add to it.
    name = op.f("ck_call_events_call_event_type")
    op.drop_constraint(name, "call_events", type_="check")
    op.create_check_constraint(name, "call_events", f"type IN ({allowed})")


def upgrade() -> None:
    _allow_event_types(_AFTER)


def downgrade() -> None:
    # The log can't be edited, by design, so a downgrade has to refuse if these events exist.
    _allow_event_types(_BEFORE)
