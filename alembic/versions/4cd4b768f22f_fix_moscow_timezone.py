"""fix moscow timezone

Revision ID: 4cd4b768f22f
Revises: 0001_initial
Create Date: 2026-12-03 15:01:42.807807

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '4cd4b768f22f'
down_revision: Union[str, Sequence[str], None] = '0001_initial'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "UPDATE users SET timezone = 'Europe/Moscow' WHERE timezone = 'MSK'"
    )


def downgrade() -> None:
    pass
