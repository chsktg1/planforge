import os
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://planforge:planforge@127.0.0.1:5432/planforge"
)

_SCHEMA = (Path(__file__).parent / "schema.sql").read_text()


def connect() -> psycopg.Connection:
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def init_db() -> None:
    with connect() as conn:
        conn.execute(_SCHEMA)
