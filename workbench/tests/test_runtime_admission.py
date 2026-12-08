"""SQL admission uses independent sessions, bounded leases, and no model calls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import io
import pytest
from sqlalchemy import select
from workbench.runtime.admission import AdmissionPolicy, AdmissionError, admit_request, release_request
from workbench.runtime.uploads import copy_upload
from workbench.storage.schema import utcnow
from workbench.tests.test_media_contracts import media_platform

def test_concurrent_admission_never_exceeds_global_slots(media_platform):
    database=media_platform[0];policy=AdmissionPolicy(global_slots=2,user_slots=2,window_requests=100)
    def attempt(n):
        try:
            with database.transaction() as db:return admit_request(db,'query',str(n),'request-'+str(n),policy)
        except AdmissionError:return None
    with ThreadPoolExecutor(max_workers=6) as pool:results=list(pool.map(attempt,range(12)))
    assert sum(r is not None for r in results)==2

def test_release_keeps_rolling_window_and_fences_old_token(media_platform):
    database=media_platform[0];now=utcnow();policy=AdmissionPolicy(global_slots=2,user_slots=1,window_requests=2,lease_seconds=2)
    with database.transaction() as db:old=admit_request(db,'query','a','one',policy,now)
    with database.transaction() as db:
        with pytest.raises(AdmissionError,match='user_active_limit'):admit_request(db,'query','a','two',policy,now)
    with database.transaction() as db:new=admit_request(db,'query','a','one',policy,now+timedelta(seconds=3))
    assert old!=new
    with database.transaction() as db:
        assert not release_request(db,'query','one',old)
        assert release_request(db,'query','one',new)
    with database.transaction() as db:token=admit_request(db,'query','a','two',policy,now+timedelta(seconds=3));release_request(db,'query','two',token)
    with database.transaction() as db:
        with pytest.raises(AdmissionError,match='request_window_limit'):admit_request(db,'query','a','three',policy,now+timedelta(seconds=3))

class ChunkOnly(io.BytesIO):
    def read(self,n=-1):
        assert 0<n<=65536
        return super().read(n)

def test_upload_hashes_chunks_and_removes_partial_file(tmp_path):
    import hashlib
    target=tmp_path/'ok';data=b'synthetic'*20000
    digest,size=copy_upload(ChunkOnly(data),target,max_bytes=len(data))
    assert digest==hashlib.sha256(data).hexdigest() and size==len(data) and target.read_bytes()==data
    bad=tmp_path/'bad'
    with pytest.raises(ValueError,match='upload_size_limit'):copy_upload(ChunkOnly(data),bad,max_bytes=10)
    assert not bad.exists()

def test_failed_logins_count_and_diagnostics_make_no_model_request(media_platform,monkeypatch):
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from workbench.enterprise import create_enterprise_app
    from workbench.models.providers import Provider
    database,settings,ids,_,_,token,_=media_platform
    settings=replace(settings,login_window_requests=2)
    monkeypatch.setattr(Provider,'chat',lambda *a,**k:pytest.fail('diagnostics cannot probe models'))
    with TestClient(create_enterprise_app(settings,database)) as client:
        headers={'X-Requested-With':'GraphRAG'}
        assert [client.post('/api/session',json={'email':'nobody@example.test','password':'incorrect'},headers=headers).status_code for _ in range(3)]==[401,401,429]
        client.cookies.set('graphrag_session',token)
        response=client.get('/api/runtime/capabilities')
        assert response.status_code==200,response.text
        assert response.json()['worker_status']=='not_observed'
        assert all(v['probed']=='not_run' for v in response.json()['models'].values())

def test_query_submission_enforces_slots_replays_and_releases(media_platform,monkeypatch):
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from workbench.enterprise import create_enterprise_app
    from workbench.storage.schema import QueryRun
    from workbench.agent.runs import complete
    database,settings,ids,_,_,token,_=media_platform
    settings=replace(settings,user_active_slots=1)
    monkeypatch.setenv('WORKBENCH_CHAT_BASE_URL','http://fixture.invalid/v1');monkeypatch.setenv('WORKBENCH_CHAT_MODEL','fixture')
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token)
        body={'question':'Read synthetic','kb_ids':[ids['kb']],'request_key':'request-one','config':{'mode':'bm25','graph':False,'rerank':False,'rewrite':False,'followup':False}}
        first=client.post('/api/runs',json=body,headers={'X-Requested-With':'GraphRAG'})
        assert first.status_code==202,first.text
        duplicate=client.post('/api/runs',json=body,headers={'X-Requested-With':'GraphRAG'})
        assert duplicate.status_code==202 and duplicate.json()['duplicate']
        second={**body,'request_key':'request-two'}
        assert client.post('/api/runs',json=second,headers={'X-Requested-With':'GraphRAG'}).status_code==429
        with database.transaction() as db:complete(db,db.get(QueryRun,first.json()['run_id']),'cancelled')
        assert client.post('/api/runs',json=second,headers={'X-Requested-With':'GraphRAG'}).status_code==202

def test_expired_slot_cannot_start_queued_run(media_platform):
    from workbench.agent.runs import claim_run
    from workbench.domain.contracts import QueryScope,RetrievalConfig
    from workbench.storage.schema import QueryRun,uid
    database,_,ids,*_=media_platform;rid=uid()
    with database.transaction() as db:
        token=admit_request(db,'query',ids['alice'],rid,AdmissionPolicy(lease_seconds=1),utcnow()-timedelta(seconds=10))
        db.add(QueryRun(id=rid,user_id=ids['alice'],conversation_id=ids['conversation'],request_key=rid,question='synthetic',
            scope=QueryScope(user_id=ids['alice'],revisions={},permission_epochs={}).model_dump(),
            config={'retrieval':RetrievalConfig().model_dump(),'admission_token':token}))
    assert claim_run(database,rid) is None
    with database.transaction() as db:
        run=db.get(QueryRun,rid)
        assert run.status=='tool_error' and run.stop_reason=='admission_lease_expired'

def test_worker_heartbeat_is_recorded_not_probed(media_platform):
    from workbench.runtime.admission import heartbeat
    from workbench.runtime.diagnostics import snapshot
    database,_,ids,*_=media_platform
    heartbeat(database,'dispatcher')
    with database.transaction() as db:assert snapshot(db,ids['alice'])['worker_status']=='not_observed'
    heartbeat(database,'worker:synthetic')
    with database.transaction() as db:assert snapshot(db,ids['alice'])['worker_status']=='not_observed'
    heartbeat(database,'worker:query:synthetic')
    with database.transaction() as db:assert snapshot(db,ids['alice'])['worker_status']=='recorded_fresh'
