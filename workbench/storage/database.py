"""Short transaction boundaries shared by API and workers."""

from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker


class Database:
    def __init__(self, url: str):
        parsed = make_url(url)
        if parsed.get_backend_name() == "postgresql":
            options = (
                str(parsed.query.get("options", ""))
                + " -cstatement_timeout=15000 -clock_timeout=5000"
            )
            parsed = parsed.update_query_dict(
                {"connect_timeout": "3", "options": options.strip()}
            )
        self.engine = create_engine(parsed, pool_pre_ping=True, hide_parameters=True)
        if parsed.get_backend_name() == "sqlite":
            # Explicit test databases only; Settings.from_env rejects SQLite.
            @event.listens_for(self.engine, "connect")
            def sqlite_constraints(connection, record):
                connection.execute("PRAGMA foreign_keys=ON")

        self.session = sessionmaker(self.engine, expire_on_commit=False)

    def transaction(self):
        return self.session.begin()
