"""Read dependency addresses without exposing connection credentials."""
import os
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url


def endpoints(settings):
    try:
        database = make_url(settings.database_url)
        redis = urlsplit(settings.redis_url)
        graph = urlsplit(os.environ.get('WORKBENCH_NEO4J_URI', ''))
        if (database.drivername != 'postgresql+psycopg' or not database.host
            or redis.scheme not in {'redis', 'rediss'} or not redis.hostname
            or graph.scheme not in {'bolt', 'bolt+s', 'bolt+ssc', 'neo4j', 'neo4j+s', 'neo4j+ssc'} or not graph.hostname):
            raise ValueError
        return {'PostgreSQL': (database.host, database.port or 5432),
                'Redis': (redis.hostname, redis.port or 6379),
                'Neo4j': (graph.hostname, graph.port or 7687)}
    except (ValueError, TypeError):
        raise ValueError('Invalid dependency URL; check WORKBENCH_DATABASE_URL, WORKBENCH_REDIS_URL and WORKBENCH_NEO4J_URI.') from None
