from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

import database
import notifications  # register delivery tables


def test_upgrade_empty_database(monkeypatch):
    engine = create_engine("sqlite://")
    monkeypatch.setattr(database, "engine", engine)
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection),
                                database.Base.metadata) == []


def test_upgrade_preserves_existing_availability(monkeypatch):
    engine = create_engine("sqlite://")
    monkeypatch.setattr(database, "engine", engine)
    config = Config("alembic.ini")
    command.upgrade(config, "4cd4b768f22f")
    with engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO users (id, username, password_hash) VALUES (1,'anya','hash')")
        conn.exec_driver_sql("INSERT INTO game_groups (id, name, owner_id) VALUES (1,'games',1)")
        conn.exec_driver_sql("""INSERT INTO events
            (id, group_id, title, duration_min, min_players, status)
            VALUES (1,1,'Friday',60,2,'planning')""")
        conn.exec_driver_sql("""INSERT INTO windows (event_id,user,start,end)
            VALUES (1,'anya','2030-01-01 10:00','2030-01-01 11:00'),
                   (1,'anya','2030-01-02 10:00','2030-01-02 11:00')""")
    command.upgrade(config, "head")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT * FROM event_responses").all() == [
            (1, 1, "available", None)]
        assert conn.exec_driver_sql("SELECT count(*) FROM windows").scalar() == 2
