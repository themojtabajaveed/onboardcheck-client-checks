"""redact typed usernames in failed sign-in audit rows

Revision ID: 84a45fc0ad84
Revises: 2985e7b48fd9
Create Date: 2026-10-21 20:23:48.778129

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "84a45fc0ad84"
down_revision: str | Sequence[str] | None = "2985e7b48fd9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Remove text typed in the username box from failed sign-in rows written before
    milestone 3. The typed text was stored as the actor; the notes never held it."""
    op.execute(
        "UPDATE audit_log SET actor = 'failed sign-in', "
        "note = CASE WHEN note IS NULL OR note = '' THEN 'typed username removed' "
        "ELSE note || ' (typed username removed)' END "
        "WHERE action = 'login_failed' AND actor <> 'failed sign-in'"
    )


def downgrade() -> None:
    """Nothing to restore: the typed text is gone on purpose."""
