"""Offline indexing contracts: synthetic HTTP/Neo4j, real SQLite and LanceDB."""
import json
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from workbench.domain.contracts import fingerprint
from workbench.graph.specialized import project
from workbench.ingestion.publication import build_config, run_build, snapshot
from workbench.models.providers import ModelError, Provider, ProviderConfig
from workbench.storage.schema import (
    BuildArtifact, BuildStageRun, IndexRevision, Job, KnowledgeBase, ModelCall, RevisionKnowledge,
)
from workbench.tests.test_enterprise import platform as enterprise_platform
from workbench.tests.test_rag_contracts import prepared_revision
from workbench.workers.ingest import run_ingestion


@pytest.fixture
def platform(tmp_path):
    yield from enterprise_platform.__wrapped__(tmp_path)


@pytest.fixture
def build_env(platform, monkeypatch, tmp_path):
    for kind in ["CHAT", "EXTRACTION", "EMBEDDING"]:
        for key, value in {"BASE_URL":"http://synthetic.invalid/v1", "MODEL":"synthetic",
                           "MODEL_REVISION":"fixture-v1"}.items():
            monkeypatch.setenv(f"WORKBENCH_{kind}_{key}", value)
    monkeypatch.setenv("WORKBENCH_EMBEDDING_DIMENSIONS", "2")
    monkeypatch.setenv("WORKBENCH_SPECIALIZED", "true")
    monkeypatch.setenv("WORKBENCH_BUILD_PROFILE", "budgeted_index")
    monkeypatch.setenv("WORKBENCH_BUILD_CACHE", "true")
    monkeypatch.setenv("WORKBENCH_BUILD_MAX_MODEL_CALLS", "0")
    monkeypatch.setenv("WORKBENCH_INDEX_ROOT", str(tmp_path/"indexes"))
    monkeypatch.setenv("WORKBENCH_WRITE_BATCH_ROWS", "2")
    rid, job, item = prepared_revision(platform)
    database = platform[1]
    with database.transaction() as db:
        revision = db.get(IndexRevision, rid)
        config = build_config()
        revision.manifest = {**revision.manifest, "config":config}
        revision.config_fingerprint = fingerprint(config)
    projections = {}
    class Graph:
        def close(self): pass
        def build(self, *args):
            raise AssertionError("unified build must not write name-based legacy graph")
    def build_projection(store, kb, rid, artifact):
        projections[rid] = project(artifact)
        return fingerprint(projections[rid])
    monkeypatch.setattr("workbench.graph.store.GraphStore", Graph)
    monkeypatch.setattr("workbench.graph.specialized.build", build_projection)
    real_client = httpx.Client
    requests = []
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if request.url.path.endswith("embeddings"):
            return httpx.Response(200, json={"data":[
                {"index":i,"embedding":[1.0, (len(t)%17+1)/20]}
                for i,t in enumerate(body["input"])]})
        assert body["messages"][0]["content"].startswith("Extract self-contained")
        blocks = json.loads(body["messages"][-1]["content"])["blocks"]
        text = next((b["text"] for b in blocks if "ACME-7" in b["text"]), blocks[0]["text"])
        result = {"propositions":[{"text":text,"quotes":[text],
            "entities":[{"name":"ACME-7","type":"product"},{"name":"E100","type":"error"}],
            "facts":[{"subject":"ACME-7","predicate":"definition","value":"E100"}],
            "relations":[{"source":"ACME-7","target":"E100","predicate":"supports"}]}]}
        return httpx.Response(200,json={"choices":[{"message":{"content":json.dumps(result)},"finish_reason":"stop"}]})
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw))
    return rid, job, item, requests, projections


def new_build(platform, version_id):
    _, database, _, kb = platform
    with database.transaction() as db:
        knowledge = db.get(KnowledgeBase, kb)
        job = Job(id=uuid4().hex, kb_id=kb, document_version_id=version_id,
                  kind="index_"+uuid4().hex, status="running", lease_token="lease", attempt_count=1)
        db.add(job)
        db.flush()
        revision = snapshot(db, knowledge, knowledge.created_by, job.id, build_config())
        return revision.id, job.id


def assert_ready(database, rid):
    with database.transaction() as db:
        row = db.get(IndexRevision, rid)
        assert row.status == "ready", (row.status, row.error_code)
        return dict(row.manifest)


def test_warm_build_no_http_and_current_source_rebinding(platform, build_env):
    client, database, settings, kb = platform
    rid, job, item, requests, _ = build_env
    run_build(database, settings, job, "lease")
    manifest = assert_ready(database, rid)
    assert "legacy_graph" not in manifest["capabilities"]
    assert "community_reports" not in manifest["capabilities"]
    assert "grounded_relations" in manifest["capabilities"]
    calls = len(requests)
    warm, warm_job = new_build(platform, item["version_id"])
    run_build(database, settings, warm_job, "lease")
    assert_ready(database, warm)
    assert len(requests) == calls
    # Moving line locations changes source IDs, but not semantic extraction input.
    uploaded = client.post(f"/api/documents/{item['document_id']}/versions",
        files={"file":("guide.md", "\n\n# 产品说明\n\n型号 ACME-7 支持错误码 E100。\n".encode())}).json()
    run_ingestion(database, settings, uploaded["job_id"])
    changed, changed_job = new_build(platform, uploaded["version_id"])
    run_build(database, settings, changed_job, "lease")
    assert_ready(database, changed)
    assert len(requests) == calls, "Moving sources must not rerun unchanged semantic computation"
    with database.transaction() as db:
        old = db.get(RevisionKnowledge, rid).payload
        new = db.get(RevisionKnowledge, changed).payload
        assert old["propositions"][0]["source_ids"] != new["propositions"][0]["source_ids"]
        assert all(b["document_version_id"] == uploaded["version_id"]
                   for p in new["propositions"] for b in p["bindings"])
        assert old["entities"][0]["id"] != new["entities"][0]["id"]
    index_response = client.get(f"/api/knowledge-bases/{kb}/indexes").json()
    assert index_response["items"][0]["build_profile"] == "budgeted_index"
    assert index_response["items"][0]["build_stages"]
    assert client.get("/api/rag/graph", params={"kb_id":kb}).status_code == 409
    assert client.get("/api/rag/knowledge", params={"kb_id":kb}).json()["facts"]
    rejected = client.post("/api/runs", json={"question":"ACME", "kb_ids":[kb],
        "request_key":uuid4().hex, "config":{"graph":True}})
    assert rejected.status_code == 409
    from workbench.evaluation.indexing_benchmark import report
    with database.transaction() as db:
        measurement = report(db, changed)
    assert measurement["model_requests_including_prior_attempts"] == 0
    assert measurement["timing_seconds"]["logical_build_to_publish"] is not None
    assert measurement["quality_evaluation"] == "not_measured"
    assert all(s["status"] == "succeeded" for s in measurement["build_stages"])
    client.delete(f"/api/documents/{item['document_id']}").raise_for_status()
    with database.transaction() as db:
        assert not db.scalars(select(BuildArtifact).where(BuildArtifact.kb_id == kb)).all()
        assert all("replay_response" not in c.details for c in db.scalars(select(ModelCall)))


def test_new_content_and_model_revision_invalidate_only_needed_inputs(platform, build_env, monkeypatch):
    client, database, settings, _ = platform
    rid, job, item, requests, _ = build_env
    run_build(database, settings, job, "lease")
    assert_ready(database, rid)
    before = len(requests)
    monkeypatch.setenv("WORKBENCH_EMBEDDING_BATCH_SIZE", "1")
    warm, warm_job = new_build(platform, item["version_id"])
    run_build(database, settings, warm_job, "lease")
    assert_ready(database, warm)
    assert len(requests) == before, "batch size must not invalidate semantic cache"
    monkeypatch.setenv("WORKBENCH_EMBEDDING_MODEL_REVISION", "fixture-v2")
    fresh, fresh_job = new_build(platform, item["version_id"])
    run_build(database, settings, fresh_job, "lease")
    assert_ready(database, fresh)
    assert len(requests) > before
    assert all("input" in r for r in requests[before:]), "embedding revision must not rerun extraction"
    before = len(requests)
    changed = client.post(f"/api/documents/{item['document_id']}/versions",
        files={"file":("guide.md", "# 产品说明\n\n型号 ACME-7 支持错误码 E100，仅当模式开启。\n".encode())}).json()
    run_ingestion(database, settings, changed["job_id"])
    new, new_job = new_build(platform, changed["version_id"])
    run_build(database, settings, new_job, "lease")
    assert_ready(database, new)
    assert any("messages" in r for r in requests[before:]), "conditions must invalidate extraction"
    before = len(requests)
    import workbench.ingestion.specialized as extraction
    original_config = extraction.configuration
    monkeypatch.setattr(extraction, 'configuration', lambda: {
        **original_config(), 'schema_version':'specialized-test-v2'})
    upgraded, upgraded_job = new_build(platform, changed['version_id'])
    run_build(database, settings, upgraded_job, 'lease')
    assert_ready(database, upgraded)
    assert any('messages' in r for r in requests[before:]), 'schema version must invalidate drafts'


@pytest.mark.parametrize('role', ['EMBEDDING', 'EXTRACTION'])
def test_unpinned_model_does_not_reuse_across_jobs(platform, build_env, monkeypatch, role):
    _, database, settings, _ = platform
    rid, job, item, requests, _ = build_env
    monkeypatch.setenv(f"WORKBENCH_{role}_MODEL_REVISION", "")
    with database.transaction() as db:
        row = db.get(IndexRevision, rid)
        row.manifest = {**row.manifest, "config":build_config()}
    run_build(database, settings, job, "lease")
    assert_ready(database, rid)
    before = len(requests)
    other, other_job = new_build(platform, item["version_id"])
    run_build(database, settings, other_job, "lease")
    assert_ready(database, other)
    field = 'input' if role == 'EMBEDDING' else 'messages'
    assert any(field in r for r in requests[before:])


def test_artifact_corruption_and_cache_writer_fencing(platform, build_env):
    _, database, settings, kb = platform
    rid, job, _, _, _ = build_env
    provider = Provider(ProviderConfig.from_env("embedding"), database, revision_id=rid)
    cache = provider.build_cache()
    cache.put("embedding", "x", {"vector":[1,0]})
    with database.transaction() as db:
        row = db.get(BuildArtifact, (kb, cache.key("embedding", "x")))
        row.payload = {"vector":[0,1]}
    with pytest.raises(ValueError, match="hash_mismatch"):
        provider.embed(["x"])
    with database.transaction() as db:
        db.get(Job, job).lease_token = "replacement"
    with pytest.raises(Exception, match="fenced"):
        cache.put("embedding", "y", {"vector":[1,0]})


def test_same_job_recovery_replays_receipts_and_preserves_budget(platform, build_env, monkeypatch):
    _, database, _, kb = platform
    rid, job, _, requests, _ = build_env
    provider = Provider(ProviderConfig.from_env("embedding"), database, revision_id=rid)
    provider.embed(["first"])
    with database.transaction() as db:
        # Simulate receipt committed but artifact cache lost before worker restart.
        from sqlalchemy import delete
        db.execute(delete(BuildArtifact).where(BuildArtifact.kb_id == kb))
        original = db.get(IndexRevision, rid)
        original.status = "failed"
        db.get(Job, job).lease_token = "retry"
        replacement = snapshot(db, db.get(KnowledgeBase,kb), original.manifest["requested_by"], job, build_config())
        retry_id = replacement.id
    monkeypatch.setenv("WORKBENCH_BUILD_MAX_MODEL_CALLS", "1")
    retry = Provider(provider.config, database, revision_id=retry_id)
    before = len(requests)
    assert retry.embed(["first"])
    assert len(requests) == before
    with pytest.raises(ModelError, match="budget_exceeded"):
        retry.embed(["second"])


def test_unknown_request_blocks_retry_before_http(platform, build_env):
    _, database, _, _ = platform
    rid, _, _, requests, _ = build_env
    config = ProviderConfig.from_env("embedding")
    body = {"model":config.model,"input":["unknown"],"encoding_format":"float"}
    with database.transaction() as db:
        db.add(ModelCall(revision_id=rid, purpose="embedding",config_fingerprint=config.key,
                         request_hash=fingerprint(body),status="response_unknown",details={}))
    before = len(requests)
    with pytest.raises(ModelError,match="outcome_unknown"):
        Provider(config,database,revision_id=rid).embed(["unknown"])
    assert len(requests) == before


def test_bounded_selection_preserves_critical_clauses_and_limits_work():
    from workbench.ingestion.index_policy import select_heavy
    chunks = [{"id":str(i).zfill(4),"text":("不得禁用校验 E100" if i==73 else "ordinary words "+str(i))} for i in range(200)]
    chosen, trace = select_heavy(chunks,"tiered_bounded",.3,{c['id']:[1.0,0.0] for c in chunks},candidate_limit=16)
    assert any(c['id']=='0073' for c in chosen)
    assert trace['candidate_comparisons'] <= len(chunks)*16
    assert trace['selected_tokens'] <= trace['target_tokens']
    assert select_heavy(list(reversed(chunks)),"tiered_bounded",.3,candidate_limit=16)[1]['selected_tokens'] == trace['selected_tokens']
    with pytest.raises(ValueError,match="protected_content"):
        select_heavy(chunks,"tiered_bounded",.3,token_budget=1)


def test_token_batches_restore_order_and_enforce_single_item_limit(monkeypatch):
    from workbench.ingestion.chunking import ChunkingConfig
    cfg = ProviderConfig(kind="embedding",base_url="http://synthetic.invalid/v1",model="synthetic",
                         dimensions=2,batch_tokens=15,tokenizer_path=ChunkingConfig().tokenizer_path)
    provider = Provider(cfg)
    sent = []
    def post(route,body,purpose):
        sent.append(body['input'])
        return {'data':[{'index':i,'embedding':[1,len(t)]} for i,t in enumerate(body['input'])]}
    monkeypatch.setattr(provider,'_post',post)
    texts=['long words '*4,'短','another text','短']
    assert provider.embed(texts)==[[1,len(t)] for t in texts]
    count=ChunkingConfig().count
    assert all(sum(count(t) for t in batch)<=15 for batch in sent)
    with pytest.raises(ModelError,match='single_item_token_limit'):
        provider.embed(['words '*100])


def test_graph_batches_are_bounded_and_specialized_edges_are_idempotent(monkeypatch):
    from workbench.ingestion.batching import batches
    from workbench.graph.specialized import build
    from workbench.tests.test_specialized import artifact
    monkeypatch.setenv('WORKBENCH_WRITE_BATCH_ROWS','2')
    calls=[]
    class Sink:
        def query(self,query,**kwargs): calls.append((query,kwargs));return []
    expected=project(artifact())
    monkeypatch.setattr('workbench.graph.specialized.load',lambda *a:expected)
    build(Sink(),'k','r',artifact())
    writes=[(q,k) for q,k in calls if 'UNWIND' in q]
    assert writes and all(len(k['rows'])<=2 for _,k in writes)
    assert all('MERGE' in q and 'CREATE (a)' not in q for q,_ in writes)
    with pytest.raises(ValueError,match='single_write_row'):
        list(batches([{'text':'x'*2000}],max_bytes=1024))


def test_stage_failure_is_recorded(platform, build_env):
    from workbench.ingestion.metrics import stage
    _, database, _, _ = platform
    rid, job, *_ = build_env
    with pytest.raises(RuntimeError):
        with stage(database,job,'fault_injection',rid):
            raise RuntimeError('synthetic')
    with database.transaction() as db:
        span=db.scalar(select(BuildStageRun).where(BuildStageRun.stage=='fault_injection'))
        assert span.status=='failed' and span.details['error_code']=='RuntimeError'
        assert span.details['wall_ms'] >= 0


def test_parse_cache_checks_original_and_parser_version(platform, monkeypatch):
    from workbench.tests.test_enterprise import upload
    from workbench.workers.ingest import claim
    from workbench.ingestion import parse_cache
    client, database, settings, kb = platform
    item = upload(client, kb)
    token, asset, media, _ = claim(database, item['job_id'], settings)
    path = settings.asset_root / asset
    blocks, hit = parse_cache.parse(database, item['job_id'], token, path, media, True)
    assert blocks and not hit
    actual_parser = parse_cache.parse_text
    def forbidden(*args, **kwargs):
        raise AssertionError('parser ran after cache hit')
    monkeypatch.setattr(parse_cache, 'parse_text', forbidden)
    cached, hit = parse_cache.parse(database, item['job_id'], token, path, media, True)
    assert hit and cached == blocks
    monkeypatch.setattr(parse_cache, 'parse_text', actual_parser)
    monkeypatch.setattr(parse_cache, 'parser_version', lambda media: 'synthetic-new-parser')
    assert not parse_cache.parse(database, item['job_id'], token, path, media, True)[1]
    path.write_text('tampered fixture')
    with pytest.raises(ValueError, match='original_hash_mismatch'):
        parse_cache.parse(database, item['job_id'], token, path, media, True)


def test_embedding_cache_isolated_between_knowledge_bases(platform, build_env):
    client, database, settings, _ = platform
    rid, _, _, requests, _ = build_env
    first = Provider(ProviderConfig.from_env('embedding'), database, revision_id=rid)
    try:
        first.embed(['same private input'])
    finally:
        first.close()
    before = len(requests)
    other_kb = client.post('/api/knowledge-bases', json={'name':'other'}).json()['id']
    other, _, _ = prepared_revision((client, database, settings, other_kb))
    with database.transaction() as db:
        revision = db.get(IndexRevision, other)
        revision.manifest = {**revision.manifest, 'config':build_config()}
    second = Provider(ProviderConfig.from_env('embedding'), database, revision_id=other)
    try:
        second.embed(['same private input'])
    finally:
        second.close()
    assert len(requests) == before + 1


def test_build_retry_reuses_computation_and_preserves_old_publication(platform, build_env, monkeypatch):
    _, database, settings, kb = platform
    rid, job, item, requests, _ = build_env
    run_build(database, settings, job, 'lease')
    assert_ready(database, rid)
    retry_rid, retry_job = new_build(platform, item['version_id'])
    import workbench.graph.specialized as graph
    actual_build = graph.build
    def fail_write(*args):
        raise RuntimeError('synthetic write failure')
    monkeypatch.setattr(graph, 'build', fail_write)
    before = len(requests)
    run_build(database, settings, retry_job, 'lease')
    with database.transaction() as db:
        assert db.get(IndexRevision, retry_rid).status == 'failed'
        assert db.get(KnowledgeBase, kb).active_index_revision_id == rid
        current = db.get(Job, retry_job)
        current.status, current.lease_token, current.attempt_count = 'running', 'retry', 2
    monkeypatch.setattr(graph, 'build', actual_build)
    run_build(database, settings, retry_job, 'retry')
    with database.transaction() as db:
        active = db.get(KnowledgeBase, kb).active_index_revision_id
        assert active not in {rid, retry_rid}
        assert db.get(IndexRevision, active).status == 'ready'
        assert db.get(Job, retry_job).status == 'succeeded'
    assert len(requests) == before


def test_legacy_graph_and_reports_cache_exact_inputs_and_rebind_sources(platform, monkeypatch):
    # Import upstream SDK classes before replacing the httpx Client transport.
    from workbench.ingestion.graph_adapter import extract_graph
    _, database, _, _ = platform
    rid, _, _ = prepared_revision(platform)
    with database.transaction() as db:
        revision = db.get(IndexRevision, rid)
        revision.manifest = {**revision.manifest, 'config':{'build':{'cache':True}}}
    requests = []
    real_client = httpx.Client
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        content = (json.dumps({'title':'Dependency', 'summary':'A connects B.',
            'findings':[{'summary':'Dependency','explanation':'Synthetic source.'}],
            'rating':1, 'rating_explanation':'Fixture, not a quality score'})
            if 'response_format' in body else
            '("entity"<|>A<|>SERVICE<|>Synthetic A)##("entity"<|>B<|>SERVICE<|>Synthetic B)##("relationship"<|>A<|>B<|>Synthetic dependency<|>1)##<|COMPLETE|>')
        return httpx.Response(200,json={'choices':[{'message':{'content':content},'finish_reason':'stop'}]})
    monkeypatch.setattr(httpx, 'Client', lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw))
    provider = Provider(ProviderConfig(kind='extraction', base_url='http://synthetic.invalid/v1',
        model='synthetic', model_revision='fixture-v1'), database, revision_id=rid)
    try:
        chunks = [{'id':'old-source', 'text':'Synthetic A connects B.'}]
        first = extract_graph(chunks, provider)
        assert first['communities'] and len(requests) == 2
        assert extract_graph(chunks, provider) == first
        assert len(requests) == 2
        changed = extract_graph([{'id':'new-source', 'text':chunks[0]['text']}], provider)
        assert all(e['sources'] == ['new-source'] for e in changed['entities'])
        assert changed['communities'][0]['sources'] == ['new-source']
        # The report consumes source IDs too, so only extraction can be reused.
        assert len(requests) == 3
    finally:
        provider.close()


def test_new_migration_upgrade_downgrade_matches_schema(platform):
    import importlib
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect
    _, database, _, kb = platform
    migration = importlib.import_module('migrations.versions.c826f014f502_build_artifacts')
    with database.engine.begin() as connection:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            migration.downgrade()
            assert 'build_artifacts' not in inspect(connection).get_table_names()
            migration.upgrade()
        for table in [BuildArtifact.__table__, BuildStageRun.__table__]:
            columns = {c['name']:c for c in inspect(connection).get_columns(table.name)}
            assert set(columns) == set(table.columns.keys())
            assert all(columns[c.name]['nullable'] == c.nullable for c in table.columns)
            actual_indexes = {i['name'] for i in inspect(connection).get_indexes(table.name)}
            assert actual_indexes == {i.name for i in table.indexes}
    with database.transaction() as db:
        assert db.get(KnowledgeBase, kb) is not None


def test_zero_heavy_chunks_have_valid_empty_knowledge_index(tmp_path):
    from workbench.domain.knowledge import KnowledgeArtifact
    from workbench.retrieval.knowledge_index import build, search
    from workbench.retrieval.lance import LanceStore
    rid, kb = uuid4().hex, uuid4().hex
    store = LanceStore(tmp_path/'empty-index')
    store.build(rid, [{'id':uuid4().hex, 'kb_id':kb, 'revision':rid,
                       'text':'ordinary source', 'vector':[1.0,0.0]}])
    provider = Provider(ProviderConfig(kind='embedding', dimensions=2))
    assert build(store, rid, kb, KnowledgeArtifact(), provider) == []
    assert search(store.root, rid, kb, 'ordinary', [1.0,0.0], 5) == ([], {})
