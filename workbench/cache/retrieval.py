"""Optional Redis cache. Identity includes user, epoch, revision and every strategy."""

import json

from redis import Redis

from workbench.domain.contracts import fingerprint
from workbench.retrieval.lance import FTS_CONFIG


class RetrievalCache:
    def __init__(self, url):
        self.redis = Redis.from_url(url, socket_timeout=1, socket_connect_timeout=1)
        self.status = "unused"

    def key(self, kind, scope, query, config, providers):
        return (
            "graphrag-specialized:rag:v2:"
            + kind
            + ":"
            + fingerprint(
                {
                    "scope": scope.model_dump(),
                    "query": query,
                    "config": config.model_dump(),
                    "providers": providers,
                "tokenizer": FTS_CONFIG,
                }
            )
        )

    def get(self, key):
        try:
            value = self.redis.get(key)
            self.status = "hit" if value else "miss"
            return json.loads(value) if value else None
        except Exception:
            self.status = "unavailable"
            return None

    def put(self, key, value):
        try:
            self.redis.set(key, json.dumps(value, ensure_ascii=False), ex=300)
        except Exception:
            self.status = "unavailable"

    def close(self):
        self.redis.close()
