"""Opt-in real PostgreSQL/Neo4j checks; CPU only, zero model requests.

Run only after explicitly provisioning target services. Never auto-start services.
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
import pytest
from sqlalchemy import select,func


@pytest.fixture
def specialized_platform(tmp_path):
    from scripts.check_specialized_environment import main
    main()
    from workbench.integration_tests.test_management import platform
    yield from platform.__wrapped__(tmp_path)


def test_neo4j_specialized_projection_is_revision_scoped(specialized_platform):
    from workbench.tests.test_specialized import artifact
    from workbench.graph.store import GraphStore
    from workbench.graph.specialized import build,load,project
    from workbench.domain.contracts import fingerprint
    kb,rid,other=uuid4().hex,uuid4().hex,uuid4().hex
    store=GraphStore()
    try:
        expected=project(artifact())
        assert build(store,kb,rid,artifact())==fingerprint(expected)
        assert load(store,kb,rid)==expected
        assert load(store,kb,other)=={'nodes':[],'edges':[]}
    finally:
        store.remove(kb,rid);store.close()


def test_postgres_concurrent_attempts_cannot_overspend(specialized_platform,monkeypatch):
    from workbench.tests.test_rag_contracts import prepared_revision
    from workbench.ingestion.publication import publish
    from workbench.agent.runs import claim_run
    from workbench.agent.budget import reserve_attempt
    from workbench.storage.schema import IndexRevision,ModelCall
    from workbench.models.providers import ModelError
    client,database,settings,kb,_=specialized_platform
    rid,_,_=prepared_revision((client,database,settings,kb))
    with database.transaction() as db:
        r=db.get(IndexRevision,rid);r.text_status='ready';r.graph_status='empty';publish(db,rid,'lease')
    monkeypatch.setenv('WORKBENCH_CHAT_BASE_URL','http://unused.invalid/v1')
    monkeypatch.setenv('WORKBENCH_CHAT_MODEL','no-inference')
    response=client.post('/api/runs',json={'question':'concurrency contract','kb_ids':[kb],
        'request_key':uuid4().hex,'config':{'mode':'bm25','max_model_calls':1}})
    response.raise_for_status();run_id=response.json()['run_id'];assert claim_run(database,run_id)
    barrier=Barrier(2)
    def attempt(i):
        barrier.wait()
        try:
            with database.transaction() as db:
                reserve_attempt(db,run_id,None,ModelCall(id=uuid4().hex,run_id=run_id,purpose='answer',
                    config_fingerprint='f'*64,request_hash=str(i)*64,status='started',details={}))
            return True
        except ModelError:return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt,[1,2]))==[False,True]
    with database.transaction() as db:
        assert db.scalar(select(func.count()).select_from(ModelCall).where(ModelCall.run_id==run_id))==1
