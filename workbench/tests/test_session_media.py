"""Durable conversation attachments; SQLite/in-process API, no model requests."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func,select

from workbench.enterprise import create_enterprise_app
from workbench.storage.schema import Document,DocumentVersion,MediaAsset,QueryRun
from workbench.tests.test_media_contracts import media_platform


@pytest.fixture
def session_client(media_platform,monkeypatch):
    database,settings,ids,_,_,token,_=media_platform
    for role in ['CHAT','VISION']:
        monkeypatch.setenv('WORKBENCH_'+role+'_BASE_URL','http://synthetic.invalid/v1')
        monkeypatch.setenv('WORKBENCH_'+role+'_MODEL','fixture')
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token)
        client.headers['X-Requested-With']='GraphRAG'
        yield client


def attach(client,platform):
    return client.post(f'/api/conversations/{platform[2]["conversation"]}/attachments',
        files={'file':('image.png',platform[-1],'image/png')})


def submit(client,ids,asset,**extra):
    return client.post('/api/runs',json={'question':'Describe this image','kb_ids':[],
        'attachment_ids':[asset],'conversation_id':ids['conversation'],'request_key':'image-request-001',**extra})


def test_image_only_submission_is_session_scoped_and_idempotent(session_client,media_platform):
    client=session_client;database,_,ids,_,_,_,_=media_platform
    response=attach(client,media_platform)
    assert response.status_code==201,response.text
    asset=response.json()['asset_id']
    run=submit(client,ids,asset)
    assert run.status_code==202,run.text
    assert submit(client,ids,asset).json()['run_id']==run.json()['run_id']
    with database.transaction() as db:
        record=db.get(QueryRun,run.json()['run_id'])
        assert record.scope['revisions']=={}
        assert record.scope['attachment_ids']==[asset]
        assert record.scope['conversation_id']==ids['conversation']
        assert db.scalar(select(func.count()).select_from(Document))==1
    different=attach(client,media_platform).json()['asset_id']
    assert submit(client,ids,different).status_code==409


def test_cross_conversation_attachment_and_empty_scope_are_rejected(session_client,media_platform):
    ids=media_platform[2];asset=attach(session_client,media_platform).json()['asset_id']
    assert submit(session_client,ids,asset,conversation_id=ids['other_conversation']).status_code==409
    assert submit(session_client,ids,asset,attachment_ids=[]).status_code==422


def test_attachment_survives_app_restart_and_delete_invalidates_run(session_client,media_platform):
    database,settings,ids,_,_,token,image=media_platform
    asset=attach(session_client,media_platform).json()['asset_id']
    run=submit(session_client,ids,asset).json()['run_id']
    with TestClient(create_enterprise_app(settings,database)) as restarted:
        restarted.cookies.set('graphrag_session',token)
        assert restarted.get('/api/media/'+asset).content==image
    url=f'/api/conversations/{ids["conversation"]}/attachments/{asset}'
    assert session_client.delete(url).status_code==202
    assert session_client.get('/api/media/'+asset).status_code==404
    assert session_client.get('/api/runs/'+run).status_code==410
    assert submit(session_client,ids,asset,request_key='image-request-002').status_code==409
    from workbench.ingestion.cleanup import cleanup_session_assets
    assert cleanup_session_assets(database,settings)==1
    assert cleanup_session_assets(database,settings)==0
    with database.transaction() as db:
        assert not (settings.asset_root/db.get(MediaAsset,asset).storage_key).exists()


def test_explicit_import_creates_independent_document_identity(session_client,media_platform):
    database,settings,ids,_,_,_,_=media_platform
    asset=attach(session_client,media_platform).json()['asset_id']
    response=session_client.post(f'/api/conversations/{ids["conversation"]}/attachments/{asset}/import',json={'kb_id':ids['kb']})
    assert response.status_code==202,response.text
    version_id=response.json()['version_id']
    with database.transaction() as db:
        original=db.get(MediaAsset,asset)
        version=db.get(DocumentVersion,version_id)
        assert original.document_version_id is None and version.id!=asset
        assert version.sha256==original.sha256
        path=settings.asset_root/version.asset_path
        assert path.read_bytes()==media_platform[-1]
    session_client.delete(f'/api/conversations/{ids["conversation"]}/attachments/{asset}')
    from workbench.ingestion.cleanup import cleanup_session_assets
    cleanup_session_assets(database,settings)
    assert path.exists()


def test_other_user_cannot_read_or_import_attachment(session_client,media_platform):
    from workbench.security import new_session
    from workbench.storage.schema import User
    database,_,ids,_,_,_,_=media_platform
    asset=attach(session_client,media_platform).json()['asset_id']
    with database.transaction() as db: token=new_session(db,db.get(User,ids['bob']),1)
    session_client.cookies.set('graphrag_session',token)
    assert session_client.get('/api/media/'+asset).status_code==404
    assert session_client.post(f'/api/conversations/{ids["conversation"]}/attachments/{asset}/import',json={'kb_id':ids['kb']}).status_code==404
