"""Real PostgreSQL/Neo4j/Redis tests; synthetic fixtures, zero model calls."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import select

from workbench.domain.contracts import QueryScope, RetrievalConfig
from workbench.domain.evidence import hydrate
from workbench.graph.store import GraphStore
from workbench.ingestion.publication import publish, snapshot
from workbench.integration_tests.test_management import platform as management_platform
from workbench.integration_tests.test_management import upload
from workbench.storage.schema import Chunk, Job, KnowledgeBase
from workbench.workers.ingest import run_ingestion


@pytest.fixture
def platform(tmp_path):
    for value in management_platform.__wrapped__(tmp_path):
        yield (*value[:4], {})


def test_real_postgres_publication_cas_and_neo4j_sources(platform):
    client, database, settings, kb, _ = platform
    first = upload(client, kb)
    run_ingestion(database, settings, first["job_id"])
    second = upload(client, kb, b"# Service A\n\nService A depends on service B.\n")
    run_ingestion(database, settings, second["job_id"])
    with database.transaction() as db:
        k = db.get(KnowledgeBase, kb)
        job = Job(
            id=uuid4().hex,
            kb_id=kb,
            document_version_id=first["version_id"],
            kind="index_service_test",
            status="running",
            lease_token="lease",
        )
        db.add(job)
        db.flush()
        rev = snapshot(db, k, k.created_by, job.id, {"test": "synthetic_no_models"})
        rid = rev.id
        actor = k.created_by
        chunks = db.scalars(select(Chunk).order_by(Chunk.document_version_id)).all()
        c1 = next(c.id for c in chunks if c.document_version_id == first["version_id"])
        c2 = next(c.id for c in chunks if c.document_version_id == second["version_id"])
        rev.text_status = "ready"
        rev.graph_status = "ready"

    # This test validates SQL CAS only, not full product publication with embeddings.
    def attempt(_):
        try:
            with database.transaction() as db:
                publish(db, rid, "lease")
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(attempt, range(4))) == 1
    scope = QueryScope(user_id=actor, revisions={kb: rid}, permission_epochs={kb: 0})
    graph = {
        "entities": [
            {
                "id": uuid4().hex,
                "name": "ACME-7",
                "types": ["PRODUCT"],
                "descriptions": ["synthetic"],
                "sources": [c1],
            },
            {
                "id": uuid4().hex,
                "name": "SERVICE A",
                "types": ["SERVICE"],
                "descriptions": ["synthetic"],
                "sources": [c1, c2],
            },
            {
                "id": uuid4().hex,
                "name": "SERVICE B",
                "types": ["SERVICE"],
                "descriptions": ["synthetic"],
                "sources": [c2],
            },
        ],
        "relations": [
            {
                "id": uuid4().hex,
                "source": "ACME-7",
                "target": "SERVICE A",
                "description": "synthetic dependency",
                "weight": 1.0,
                "sources": [c1],
            },
            {
                "id": uuid4().hex,
                "source": "SERVICE A",
                "target": "SERVICE B",
                "description": "synthetic dependency",
                "weight": 1.0,
                "sources": [c2],
            },
        ],
        "communities": [],
    }
    store = GraphStore()
    other = uuid4().hex
    try:
        store.build(kb, rid, graph)
        store.build(other, rid, graph)
        result = store.search(kb, rid, "ACME-7 dependency")
        assert any(len(path) == 2 for path in result["paths"])
        assert {edge["kb"] for p in result["paths"] for edge in p} == {kb}
        sources = {
            cid for p in result["paths"] for edge in p for cid in edge["sources"]
        }
        assert c2 in sources
        with database.transaction() as db:
            for cid in sources:
                assert hydrate(db, scope, cid, kb, ["graph"]).excerpt
        # Real Redis cache separates revisions and permission epochs.
        from workbench.cache.retrieval import RetrievalCache

        cache = RetrievalCache(settings.redis_url)
        key = cache.key("integration", scope, "ACME-7", RetrievalConfig(), {})
        try:
            cache.put(key, {"synthetic": True})
            assert cache.get(key) == {"synthetic": True}
            changed = scope.model_copy(update={"permission_epochs": {kb: 1}})
            assert (
                cache.key("integration", changed, "ACME-7", RetrievalConfig(), {})
                != key
            )
        finally:
            cache.redis.delete(key)
            cache.close()
    finally:
        store.remove(kb, rid)
        store.remove(other, rid)
        store.close()


def test_postgres_checkpoint_resume_stops_unknown_call_without_resending(platform,monkeypatch,tmp_path):
    """Real PG recovery preserves retrieval and stops an uncertain paid request."""
    from datetime import timedelta

    import httpx
    from sqlalchemy import func, text

    from workbench.agent.checkpoints import saver, setup
    from workbench.agent.workflow import run_query
    from workbench.models.providers import ProviderConfig
    from workbench.retrieval.lance import LanceStore
    from workbench.storage.schema import ModelCall, QueryRun, Turn, utcnow
    client,database,settings,kb,_=platform
    checkpoint_schema='checkpoint_it_'+uuid4().hex
    monkeypatch.setenv('WORKBENCH_CHECKPOINT_SCHEMA',checkpoint_schema)
    for kind in ['CHAT','EMBEDDING']:
        monkeypatch.setenv('WORKBENCH_'+kind+'_BASE_URL','http://synthetic.invalid/v1')
        monkeypatch.setenv('WORKBENCH_'+kind+'_MODEL','contract-only')
    monkeypatch.setenv('WORKBENCH_EMBEDDING_DIMENSIONS','2')
    monkeypatch.setenv('WORKBENCH_INDEX_ROOT',str(tmp_path/'index'))
    item=upload(client,kb);run_ingestion(database,settings,item['job_id'])
    with database.transaction() as db:
        knowledge=db.get(KnowledgeBase,kb)
        job=Job(id=uuid4().hex,kb_id=kb,document_version_id=item['version_id'],kind='index_resume_test',status='running',lease_token='lease')
        db.add(job);db.flush();rev=snapshot(db,knowledge,knowledge.created_by,job.id,{'embedding':ProviderConfig.from_env('embedding').public()})
        chunks=db.scalars(select(Chunk)).all()
        LanceStore(tmp_path/'index').build(rev.id,[{'id':c.id,'kb_id':kb,'revision':rev.id,'text':c.retrieval_text,'vector':[1.,0.]} for c in chunks])
        rev.text_status='ready';rev.graph_status='empty';publish(db,rev.id,'lease')
    submitted=client.post('/api/runs',json={'question':'ACME-7 E100','kb_ids':[kb],'request_key':uuid4().hex,'config':{'mode':'bm25'}})
    assert submitted.status_code==202,submitted.text
    rid=submitted.json()['run_id'];setup(settings)
    original_client=httpx.Client;attempts=[]
    def transport(request):
        attempts.append(1)
        # A worker can die after sending a request, before recording its receipt.
        # No second HTTP request is safe because provider processing is unknown.
        raise SystemExit('synthetic worker interruption')
    monkeypatch.setattr(httpx,'Client',lambda **kw:original_client(transport=httpx.MockTransport(transport),**kw))
    try:
        with saver(settings) as checkpoint:
            with pytest.raises(SystemExit):run_query(database,settings,rid,checkpoint)
        with database.transaction() as db:
            row=db.get(QueryRun,rid);assert row.status=='running';row.lease_expires_at=utcnow()-timedelta(seconds=1)
            calls=db.scalars(select(ModelCall).where(ModelCall.run_id==rid)).all()
            assert len(calls)==1 and calls[0].status=='response_unknown'
            interrupted_call_id=calls[0].id
        with saver(settings) as checkpoint:run_query(database,settings,rid,checkpoint)
        assert attempts==[1]
        with database.transaction() as db:
            run=db.get(QueryRun,rid)
            assert run.status=='tool_error'
            assert run.stop_reason=='prior_request_outcome_unknown'
            assert run.finished_at is not None and run.lease_token is None
            assert db.scalar(select(func.count()).select_from(Turn).where(Turn.run_id==rid))==1
            calls=db.scalars(select(ModelCall).where(ModelCall.run_id==rid)).all()
            assert len(calls)==1 and calls[0].id==interrupted_call_id
            assert calls[0].status=='response_unknown'
            # The provider's finally block records an unknown outcome even for
            # SystemExit; recovery must retain it without manufacturing usage.
            assert calls[0].details['attempts']==1
            assert calls[0].details['usage'] is None
            assert run.usage['unknown_usage_calls']==1
            # Retrieval was checkpointed before the interruption and is not repeated.
            from workbench.storage.schema import RetrievalEvent
            assert db.scalar(select(func.count()).select_from(RetrievalEvent).where(RetrievalEvent.run_id==rid))==1
    finally:
        with database.engine.begin() as conn:conn.execute(text(f'DROP SCHEMA "{checkpoint_schema}" CASCADE'))
