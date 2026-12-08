"""Offline immutable revision cache contracts; SQL and graph fixtures are synthetic."""
import copy
import pytest
from sqlalchemy import event

from workbench.domain.contracts import QueryScope, RetrievalConfig, fingerprint
from workbench.domain.knowledge import KnowledgeArtifact
from workbench.domain.scope import ScopeError
from workbench.graph.specialized import project
from workbench.storage.database import Database
from workbench.storage.schema import Document, IndexRevision, Membership, RevisionKnowledge, User, utcnow
from workbench.tests.test_media_contracts import media_platform
from workbench.tests.test_specialized import artifact
from workbench.retrieval.artifact_cache import ArtifactCache
import workbench.retrieval.specialized as adapter


def test_artifact_cache_reuses_validation_and_isolates_all_nested_mutation(monkeypatch):
    cache = ArtifactCache(); payload = artifact().model_dump(); calls = []
    def loader():
        calls.append(1)
        return payload
    first = cache.get(('db', 'root', 'kb', 'r'), fingerprint(payload), loader)
    first.artifact.propositions[0].source_ids.clear()
    first.artifact.facts[0].conditions.clear()
    first.artifact.entities.clear()
    monkeypatch.setattr(KnowledgeArtifact, 'model_validate', classmethod(lambda *a, **kw: pytest.fail('warm parse')))
    second = cache.get(('db', 'root', 'kb', 'r'), fingerprint(payload), loader)
    assert second.cache_status == 'hit' and calls == [1]
    assert second.artifact.propositions[0].source_ids == ['one']
    assert second.artifact.facts[0].conditions == {'dual': 'on'}
    assert len(second.artifact.entities) == 3


def test_artifact_cache_lru_byte_budget_oversize_and_hash_validation():
    payload = artifact().model_dump(); digest = fingerprint(payload)
    cache = ArtifactCache(max_entries=2)
    cache.get(('one',), digest, lambda: payload)
    cache.get(('two',), digest, lambda: payload)
    cache.get(('one',), digest, lambda: pytest.fail('hit'))
    cache.get(('three',), digest, lambda: payload)
    assert cache.get(('two',), digest, lambda: payload).cache_status == 'miss'
    assert cache.info()['entries'] == 2
    size = cache.info()['bytes']
    bounded = ArtifactCache(max_entries=8, max_bytes=size // 2 + 128)
    for key in range(4):
        bounded.get((key,), digest, lambda: payload)
        assert bounded.info()['bytes'] <= bounded.info()['max_bytes']
    assert bounded.info()['entries'] == 1
    tiny = ArtifactCache(max_bytes=1)
    assert tiny.get(('x',), digest, lambda: payload).cache_status == 'oversize_uncached'
    assert tiny.info()['entries'] == 0 and tiny.info()['bytes'] == 0
    with pytest.raises(ValueError, match='artifact_hash_mismatch'):
        cache.get(('bad',), 'invalid', lambda: payload)
    broken = {**payload, 'entities': []}
    with pytest.raises(ValueError, match='unbound_proposition'):
        cache.get(('bad',), fingerprint(broken), lambda: broken)


@pytest.fixture
def indexed(media_platform, monkeypatch, tmp_path):
    database, _, ids, *_ = media_platform
    cache = ArtifactCache()
    monkeypatch.setattr(adapter, 'ARTIFACT_CACHE', cache)
    a = artifact(); projection = project(a)
    with database.transaction() as db:
        for rid in (ids['r1'], ids['r2']):
            db.add(RevisionKnowledge(revision_id=rid, payload=a.model_dump(), payload_hash=fingerprint(a.model_dump())))
            db.get(IndexRevision, rid).manifest = {'knowledge_hash': fingerprint(a.model_dump()), 'projection_hash': fingerprint(projection)}
    class Store:
        def close(self): pass
    monkeypatch.setattr(adapter, 'GraphStore', Store)
    monkeypatch.setattr(adapter, 'load', lambda *args: copy.deepcopy(projection))
    monkeypatch.setattr(adapter, 'load_local', lambda *args: {'nodes': [{'id': 'p0', 'kind': 'proposition'}], 'edges': [], 'truncated': True})
    scope = QueryScope(user_id=ids['alice'], revisions={ids['kb']: ids['r1']}, permission_epochs={ids['kb']: 0})
    config = RetrievalConfig(mode='bm25', graph_strategy='og_domain', selection_strategy='og_budgeted')
    def run(scope=scope, root=tmp_path, config=config, database=database, query='A'):
        return adapter.search(database, root, scope, query, config, [], None, 1)
    return database, ids, cache, scope, config, run


def test_artifact_cache_warm_adapter_does_not_read_hash_or_parse_payload(indexed, monkeypatch):
    database, _, _, _, _, run = indexed
    cold, _ = run(); statements = []
    def capture(conn, cursor, sql, parameters, context, many):
        statements.append(sql)
    event.listen(database.engine, 'before_cursor_execute', capture)
    import workbench.retrieval.artifact_cache as module
    monkeypatch.setattr(module, 'fingerprint', lambda *args: pytest.fail('warm full hash'))
    monkeypatch.setattr(KnowledgeArtifact, 'model_validate', classmethod(lambda *args, **kw: pytest.fail('warm parse')))
    try:
        warm, trace = run()
    finally:
        event.remove(database.engine, 'before_cursor_execute', capture)
    assert warm == cold and trace[0]['artifact']['cache_status'] == 'hit'
    selects = [s for s in statements if 'specialized_revisions' in s.lower()]
    assert selects and all('specialized_revisions.payload,' not in s and 'specialized_revisions.payload \n' not in s for s in selects)
    assert all('specialized_revisions.payload_hash' in s for s in selects)


@pytest.mark.parametrize('change', ['manifest', 'row_hash', 'revision_status', 'row_delete', 'membership', 'user', 'document'])
def test_artifact_cache_warm_access_rechecks_changes(indexed, change):
    database, ids, _, _, _, run = indexed
    run()
    with database.transaction() as db:
        if change == 'manifest': db.get(IndexRevision, ids['r1']).manifest = {'knowledge_hash': 'changed'}
        if change == 'row_hash': db.get(RevisionKnowledge, ids['r1']).payload_hash = 'changed'
        if change == 'revision_status': db.get(IndexRevision, ids['r1']).status = 'invalidated'
        if change == 'row_delete': db.delete(db.get(RevisionKnowledge, ids['r1']))
        if change == 'membership': db.delete(db.get(Membership, (ids['kb'], ids['alice'])))
        if change == 'user': db.get(User, ids['alice']).disabled = True
        if change == 'document': db.get(Document, ids['doc']).deleted_at = utcnow()
    if change == 'row_delete':
        hits, trace = run()
        assert not hits and trace[0]['fallback'] == 'legacy_revision_without_specialized_index'
    else:
        with pytest.raises((ScopeError, ValueError)):
            run()


def test_artifact_cache_hash_revision_database_and_root_namespace(indexed, tmp_path):
    database, ids, cache, scope, _, run = indexed
    run()
    run(root=tmp_path / 'another-root')
    run(scope=scope.model_copy(update={'revisions': {ids['kb']: ids['r2']}}))
    other_database = Database(str(database.engine.url))
    try:
        _, same_database_trace = run(database=other_database)
        assert same_database_trace[0]['artifact']['cache_status'] == 'hit'
    finally:
        other_database.engine.dispose()
    assert cache.info()['entries'] == 3
    # An independent persistent DB with identical KB/revision/hash IDs must miss.
    import shutil
    other_path = tmp_path / 'independent.sqlite'
    shutil.copyfile(database.engine.url.database, other_path)
    independent_database = Database(f'sqlite:///{other_path}')
    try:
        _, independent_trace = run(database=independent_database)
        assert independent_trace[0]['artifact']['cache_status'] == 'miss'
    finally:
        independent_database.engine.dispose()
    assert cache.info()['entries'] == 4
    with database.transaction() as db:
        row = db.get(RevisionKnowledge, ids['r1'])
        payload = copy.deepcopy(row.payload); payload['facts'][0]['value'] = 'changed'
        row.payload = payload; row.payload_hash = fingerprint(payload)
        revision = db.get(IndexRevision, ids['r1'])
        revision.manifest = {**revision.manifest, 'knowledge_hash': row.payload_hash}
    hits, trace = run()
    assert trace[0]['artifact']['cache_status'] == 'miss' and cache.info()['entries'] == 5
    assert any(p.get('facts', [{}])[0].get('value') == 'changed' for h in hits for p in h.graph_paths if p.get('facts'))


def test_artifact_cache_corruption_fails_on_cold_load_and_after_eviction(indexed):
    database, ids, cache, _, _, run = indexed
    run()
    with database.transaction() as db:
        row = db.get(RevisionKnowledge, ids['r1'])
        row.payload = {**row.payload, 'entities': []}
    cache.clear()
    with pytest.raises(ValueError, match='artifact_hash_mismatch'):
        run()
    assert cache.info()['entries'] == 0


def test_artifact_cache_local_projection_never_narrows_shared_artifact(indexed):
    _, _, _, _, config, run = indexed
    full, _ = run(query='B')
    local, _ = run(query='B', config=config.model_copy(update={'projection_mode': 'local_seeded'}))
    again, trace = run(query='B')
    assert full == again and trace[0]['artifact']['cache_status'] == 'hit'
    assert {h.chunk_id for h in full} == {'one', 'two'}
    assert {h.chunk_id for h in local} == {'one'}


def test_artifact_cache_rechecks_metadata_after_graph_work(indexed, monkeypatch):
    database, ids, _, _, _, run = indexed
    def changing(*args):
        with database.transaction() as db:
            db.get(RevisionKnowledge, ids['r1']).payload_hash = 'changed-during-retrieval'
        return project(artifact())
    monkeypatch.setattr(adapter, 'load', changing)
    from workbench.graph.projection_cache import ProjectionCache
    monkeypatch.setattr(adapter, 'CACHE', ProjectionCache())
    with pytest.raises(ValueError, match='artifact_hash_mismatch'):
        run()


def test_artifact_cache_synthetic_cpu_resource_probe(capsys):
    """Bounded microbenchmark, not a production-capacity or service-latency gate."""
    import gc
    import json
    import resource
    import statistics
    import time
    import tracemalloc
    base = artifact().model_dump()
    proposition = base['propositions'][0]
    payload = {**base, 'relations': [], 'facts': [], 'propositions': [
        {**proposition, 'id': f'p{i}', 'text': f'Synthetic configuration rule {i} for A and B.'}
        for i in range(2000)]}
    serialized = json.dumps(payload)
    digest = fingerprint(payload)
    cache = ArtifactCache()
    reads = []
    def loader():
        reads.append(1)
        return json.loads(serialized)
    cold = []; warm = []
    for _ in range(5):
        cache.clear()
        start = time.process_time()
        cache.get(('synthetic',), digest, loader)
        cold.append(time.process_time() - start)
    for _ in range(10):
        start = time.process_time()
        cache.get(('synthetic',), digest, loader)
        warm.append(time.process_time() - start)
    gc.collect(); tracemalloc.start()
    cache.clear()
    cache.get(('synthetic',), digest, loader)
    cold_current, cold_peak = tracemalloc.get_traced_memory()
    tracemalloc.reset_peak()
    cache.get(('synthetic',), digest, loader)
    warm_current, warm_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    result = {'propositions': 2000, 'json_bytes': len(serialized.encode()),
              'cold_runs': 5, 'warm_runs': 10,
              'cold_cpu_ms_median': round(statistics.median(cold) * 1000, 3),
              'warm_cpu_ms_median': round(statistics.median(warm) * 1000, 3),
              'retained_accounted_bytes': cache.info()['bytes'],
              'cold_tracemalloc_current_bytes': cold_current, 'cold_tracemalloc_peak_bytes': cold_peak,
              'warm_tracemalloc_current_bytes': warm_current, 'warm_tracemalloc_peak_bytes': warm_peak,
              'process_max_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
    assert len(reads) == 6 and cache.info()['entries'] == 1
    assert cache.info()['bytes'] <= cache.info()['max_bytes']
    with capsys.disabled():
        print('ARTIFACT_CACHE_SYNTHETIC ' + json.dumps(result, sort_keys=True))


def test_artifact_cache_namespace_includes_kb_and_separates_memory_databases(tmp_path):
    from types import SimpleNamespace
    from sqlalchemy import create_engine
    cache = ArtifactCache()
    first = SimpleNamespace(engine=create_engine('sqlite://'))
    second = SimpleNamespace(engine=create_engine('sqlite://'))
    try:
        key = cache.namespace(first, tmp_path, 'kb1', 'revision')
        assert key == cache.namespace(first, tmp_path / '.', 'kb1', 'revision')
        assert key != cache.namespace(first, tmp_path, 'kb2', 'revision')
        assert key != cache.namespace(second, tmp_path, 'kb1', 'revision')
    finally:
        first.engine.dispose(); second.engine.dispose()


def test_artifact_cache_late_scope_revocation_cannot_return_results(indexed, monkeypatch):
    database, ids, _, _, config, run = indexed
    def revoke(*args, **kwargs):
        with database.transaction() as db:
            db.get(Document, ids['doc']).deleted_at = utcnow()
        return [], {}
    monkeypatch.setattr(adapter, 'flow_paths', revoke)
    with pytest.raises(ScopeError):
        run(config=config.model_copy(update={'graph_strategy': 'relational_path'}))


def test_artifact_cache_worker_engine_recreation_keeps_persistent_database_warm(indexed, monkeypatch):
    database, _, cache, _, _, run = indexed
    url = database.engine.url.render_as_string(hide_password=False)
    def query_task():
        # Same lifecycle as run_query_task: each task owns a fresh engine.
        task_database = Database(url)
        try:
            return run(database=task_database)
        finally:
            task_database.engine.dispose()
    cold, cold_trace = query_task()
    assert cold_trace[0]['artifact']['cache_status'] == 'miss'
    monkeypatch.setattr(KnowledgeArtifact, 'model_validate', classmethod(lambda *args, **kw: pytest.fail('recreated engine parsed warm payload')))
    warm, warm_trace = query_task()
    assert warm == cold and warm_trace[0]['artifact']['cache_status'] == 'hit'
    assert cache.info()['entries'] == 1


def test_artifact_cache_persistent_url_namespace_hides_credentials(tmp_path):
    from types import SimpleNamespace
    from sqlalchemy.engine import make_url
    class Engine:
        def __init__(self, url): self.url = make_url(url)
    cache = ArtifactCache()
    url = 'postgresql+psycopg://private-user:private-password@private-host:5432/private-db'
    def key(value):
        return cache.namespace(SimpleNamespace(engine=Engine(value)), tmp_path, 'kb', 'revision')
    first = key(url)
    assert first == key(url)
    assert first != key(url.replace('private-db', 'another-db'))
    assert first != key(url.replace('private-password', 'another-password'))
    assert first != key(url.replace('private-user', 'another-user'))
    assert all(secret not in repr(first) for secret in ('private-user', 'private-password', 'private-host', 'private-db'))


@pytest.mark.parametrize('url', [
    'sqlite://', 'sqlite:///:memory:',
    'sqlite:///file:named?mode=memory&cache=shared&uri=true',
    'sqlite:///file::memory:?cache=shared&uri=true',
])
def test_artifact_cache_engine_recreation_never_shares_memory_database(tmp_path, url):
    first = Database(url); second = Database(url); cache = ArtifactCache()
    try:
        first_key = cache.namespace(first, tmp_path, 'kb', 'revision')
        assert first_key != cache.namespace(second, tmp_path, 'kb', 'revision')
        assert first_key == cache.namespace(first, tmp_path, 'kb', 'revision')
    finally:
        first.engine.dispose(); second.engine.dispose()
