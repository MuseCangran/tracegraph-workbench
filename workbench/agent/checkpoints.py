"""Explicit checkpoint setup; execution never silently switches to memory."""

import os
import re
from contextlib import contextmanager

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row

from workbench.settings import Settings


def schema_name():
    name = os.getenv("WORKBENCH_CHECKPOINT_SCHEMA", "rag_checkpoints")
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", name):
        raise ValueError("invalid_checkpoint_schema")
    return name


@contextmanager
def saver(settings):
    url = settings.database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(
        url,
        autocommit=True,
        row_factory=dict_row,
        connect_timeout=3,
        options=f"-csearch_path={schema_name()} -cstatement_timeout=15000",
    ) as conn:
        yield PostgresSaver(conn)


def setup(settings):
    url = settings.database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema_name()}"')
    with saver(settings) as store:
        store.setup()


if __name__ == "__main__":
    setup(Settings.from_env())
    print("PostgreSQL RAG checkpoint schema initialized")
