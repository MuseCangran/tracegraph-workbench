"""Bounded process-local snapshots of immutable published knowledge.

Authorization and current SQL hash metadata are the caller's responsibility on
EVERY access. Only misses read, hash and validate the payload. Private snapshots
are never exposed: frozen contracts still contain mutable nested containers.
The byte limit covers retained Python object graphs, not peak request memory;
loading and returning a deep copy require additional transient memory.
"""
import hashlib
import hmac
import secrets
import sys
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from uuid import uuid4
from weakref import WeakKeyDictionary

from pydantic import BaseModel

from workbench.domain.contracts import fingerprint
from workbench.domain.knowledge import KnowledgeArtifact


@dataclass(frozen=True)
class ArtifactResult:
    artifact: KnowledgeArtifact
    cache_status: str


def _retained_size(value):
    """Account once per object within an entry, including model container slots."""
    pending = [value]
    seen = set()
    size = 0
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        size += sys.getsizeof(item)
        if isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, (tuple, list, set, frozenset)):
            pending.extend(item)
        elif isinstance(item, BaseModel):
            pending.extend((item.__dict__, item.__pydantic_fields_set__,
                            item.__pydantic_extra__, item.__pydantic_private__))
    return size


class ArtifactCache:
    """LRU with a conservative 8-entry / 64 MiB retained-object default.

    Misses may run concurrently; each insertion maintains both limits. Scope is
    deliberately not cached. Salted URL digests survive persistent-database
    engine recreation without exposing credentials. SQLite memory databases
    retain engine-local identities.
    """
    def __init__(self, max_entries=8, max_bytes=64 * 1024 * 1024):
        if max_entries < 0 or max_bytes < 0:
            raise ValueError('invalid_artifact_cache_limit')
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self._entries = OrderedDict()
        self._bytes = 0
        self._lock = RLock()
        self._databases = WeakKeyDictionary()
        self._namespace_salt = secrets.token_bytes(32)

    def namespace(self, database, root, kb_id, revision_id):
        with self._lock:
            token = self._databases.get(database.engine)
            if token is None:
                url = database.engine.url
                name = url.database
                memory = url.get_backend_name() == 'sqlite' and (
                    not name or name == ':memory:' or
                    (name.startswith('file:') and ':memory:' in name) or
                    url.query.get('mode') == 'memory')
                if memory:
                    token = uuid4().hex
                else:
                    # Persistent SQLite files can use relative paths. Normalize
                    # those while retaining URI/query connection semantics.
                    if url.get_backend_name() == 'sqlite' and not name.startswith('file:'):
                        url = url.set(database=str(Path(name).resolve()))
                    token = hmac.new(self._namespace_salt,
                        url.render_as_string(hide_password=False).encode(), hashlib.sha256).hexdigest()
                self._databases[database.engine] = token
        return (token, str(Path(root).resolve()), kb_id, revision_id)

    def get(self, identity, payload_hash, loader):
        key = (identity, payload_hash)
        with self._lock:
            record = self._entries.get(key)
            if record is not None:
                self._entries.move_to_end(key)
        if record is not None:
            return ArtifactResult(record[0].model_copy(deep=True), 'hit')

        payload = loader()
        if fingerprint(payload) != payload_hash:
            raise ValueError('specialized_artifact_hash_mismatch')
        snapshot = KnowledgeArtifact.model_validate(payload)
        size = _retained_size((key, snapshot))
        status = 'oversize_uncached'
        if self.max_entries and size <= self.max_bytes:
            with self._lock:
                previous = self._entries.pop(key, None)
                if previous is not None:
                    self._bytes -= previous[1]
                self._entries[key] = (snapshot, size)
                self._bytes += size
                while len(self._entries) > self.max_entries or self._bytes > self.max_bytes:
                    _, evicted = self._entries.popitem(last=False)
                    self._bytes -= evicted[1]
            status = 'miss'
        return ArtifactResult(snapshot.model_copy(deep=True), status)

    def clear(self):
        with self._lock:
            self._entries.clear()
            self._bytes = 0

    def info(self):
        with self._lock:
            return {'entries': len(self._entries), 'bytes': self._bytes,
                    'max_entries': self.max_entries, 'max_bytes': self.max_bytes}


ARTIFACT_CACHE = ArtifactCache()
