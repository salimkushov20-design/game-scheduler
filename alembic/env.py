from alembic import context

import models  # noqa: F401  (подгружает все таблицы)
import notifications  # noqa: F401
from database import Base, engine

target_metadata = Base.metadata

if context.is_offline_mode():
    raise SystemExit("offline mode is not supported")

with engine.connect() as connection:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,  # SQLite не умеет менять таблицы напрямую
    )
    with context.begin_transaction():
        context.run_migrations()