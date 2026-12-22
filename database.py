from pathlib import Path

from sqlalchemy import URL, create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

engine = create_engine(
    URL.create("sqlite", database=str(Path(__file__).with_name("scheduler.db"))),
    connect_args= {"check_same_thread": False}
)


@event.listens_for(engine, "connect")
def enable_foreign_keys(connection, _record):
    connection.execute("PRAGMA foreign_keys=ON")


SessionLocal = sessionmaker(bind=engine, autoflush=False)

class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def begin_write(db):
    """Acquire the SQLite writer lock before reading mutable event state."""
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
