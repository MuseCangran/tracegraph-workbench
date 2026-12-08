"""Explicit migrations only: API/Worker never create or mutate schemas at boot."""

from alembic import context
from sqlalchemy import create_engine, pool

from workbench.settings import Settings
from workbench.storage.schema import Base

url = Settings.from_env().database_url
if context.is_offline_mode():
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata)
        with context.begin_transaction():
            context.run_migrations()
