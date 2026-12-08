"""Offline migration graph/syntax and target PostgreSQL DDL checks.

Does NOT execute migration functions or certify database upgrades/backfills.
"""
import ast
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_mock_engine

from workbench.storage.schema import Base


def main():
    root = Path(__file__).resolve().parents[1]
    scripts = ScriptDirectory.from_config(Config(str(root / 'alembic.ini')))
    heads = scripts.get_heads()
    if len(heads) != 1:
        raise ValueError(f'expected one migration head, found {heads}')
    revisions = list(scripts.walk_revisions())
    for revision in revisions:
        ast.parse(Path(revision.path).read_text(), filename=revision.path)
    statements = []
    engine = create_mock_engine('postgresql+psycopg://', lambda sql, *a, **k: statements.append(str(sql.compile(dialect=engine.dialect))))
    Base.metadata.create_all(engine)
    print(f'head={heads[0]}; {len(revisions)} migration modules; {len(statements)} target DDL statements compiled; real upgrade NOT RUN')


if __name__ == '__main__':
    main()
