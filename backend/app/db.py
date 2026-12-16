import os
from pathlib import Path

from sqlalchemy import Table, create_engine, event, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session
from sqlalchemy.schema import CreateColumn


class Base(DeclarativeBase):
    pass


database_url = os.getenv(
    "DATABASE_URL", f"sqlite:///{Path(__file__).resolve().parents[1] / 'rapid.db'}"
)
if database_url.startswith("postgres://"):
    database_url = database_url.replace("postgres://", "postgresql+psycopg://", 1)
elif database_url.startswith("postgresql://"):
    database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)

engine = create_engine(database_url, pool_pre_ping=True)
if engine.dialect.name == "sqlite":
    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")


def ensure_columns(engine: Engine, table: Table, fields: tuple[str, ...]) -> None:
    # create_all does not upgrade existing databases.
    with engine.begin() as connection:
        if connection.dialect.name == "sqlite":
            # Lock before checking columns so concurrent startups cannot apply the same change.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        columns = {column["name"] for column in inspect(connection).get_columns(table.name)}
        guard = " IF NOT EXISTS" if connection.dialect.name == "postgresql" else ""
        for field in fields:
            if field not in columns:
                ddl = CreateColumn(table.c[field]).compile(dialect=connection.dialect)
                connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN{guard} {ddl}")


def get_db():
    with Session(engine) as session:
        yield session
