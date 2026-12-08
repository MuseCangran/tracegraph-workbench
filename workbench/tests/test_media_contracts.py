"""Real SQLite/filesystem and in-process API; no database service or model."""
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from workbench.domain.media import KnowledgeAssetScope, SessionAssetScope, SourceLocator, rotate_point
from workbench.media.store import get_asset, put_asset, read_asset_bytes
from workbench.enterprise import create_enterprise_app
from workbench.security import new_session
from workbench.settings import Settings
from workbench.storage.database import Database
from workbench.storage.schema import (
    Base, User, KnowledgeBase, Membership, Document, DocumentVersion, ContentRevision,
    IndexRevision, RevisionDocument, Conversation, Job, ModelCall, MediaAsset, uid, utcnow,
)


def test_pdf_bounds_and_clockwise_rotation():
    adapter = TypeAdapter(SourceLocator)
    value = dict(kind='pdf', page=1, page_width=200, page_height=100,
                 bbox=[10, 20, 40, 60], rotation=90)
    assert adapter.validate_python(value).page == 1
    assert rotate_point(10, 20, 200, 100, 90) == (80, 10)
    assert rotate_point(80, 10, 100, 200, 270) == (10, 20)
    for bbox in [[-1, 0, 4, 4], [0, 0, 201, 30], [40, 60, 10, 20]]:
        with pytest.raises(ValidationError):
            adapter.validate_python({**value, 'bbox': bbox})
    with pytest.raises(ValidationError):
        adapter.validate_python(dict(kind='docx', element_id='paragraph-3', ordinal=3, page=1))


@pytest.fixture
def media_platform(tmp_path):
    settings = Settings(database_url=f'sqlite:///{tmp_path / "media.sqlite"}', asset_root=tmp_path / 'assets')
    database = Database(settings.database_url)
    Base.metadata.create_all(database.engine)
    yield seed_media_platform(database, settings)
    database.engine.dispose()


def seed_media_platform(database, settings):
    """Populate a new test database with versioned sources and an authorized session."""
    ids = {key: uid() for key in ('alice', 'bob', 'kb', 'doc', 'v1', 'v2', 'c1', 'c2', 'r1', 'r2', 'conversation', 'other_conversation', 'job')}
    with database.transaction() as db:
        db.add_all([User(id=ids[u], email=u+'@example.test', password_hash='unused') for u in ('alice', 'bob')]); db.flush()
        db.add(KnowledgeBase(id=ids['kb'], name='synthetic', created_by=ids['alice'])); db.flush()
        db.add(Membership(kb_id=ids['kb'], user_id=ids['alice'], role='admin'))
        db.add(Document(id=ids['doc'], kb_id=ids['kb'], name='synthetic.pdf')); db.flush()
        for n in (1,2):
            db.add(DocumentVersion(id=ids[f'v{n}'], document_id=ids['doc'], kb_id=ids['kb'], number=n, sha256=str(n)*64, asset_path='source', byte_size=1, media_type='application/pdf'))
        db.flush()
        for n in (1,2):
            db.add(ContentRevision(id=ids[f'c{n}'], document_version_id=ids[f'v{n}'], config_fingerprint=str(n)*64, parser_config={}, content_hash=str(n)*64))
            db.add(IndexRevision(id=ids[f'r{n}'], kb_id=ids['kb'], source_generation=0, status='ready', text_status='ready', graph_status='ready', manifest={}, config_fingerprint=str(n)*64, storage_path='unused'))
        db.flush()
        for n in (1,2):
            db.add(RevisionDocument(revision_id=ids[f'r{n}'], document_id=ids['doc'], document_version_id=ids[f'v{n}'], content_revision_id=ids[f'c{n}']))
        db.add_all([Conversation(id=ids[c],user_id=ids['alice'],title=c) for c in ('conversation','other_conversation')])
        db.add(Job(id=ids['job'],kb_id=ids['kb'],document_version_id=ids['v1']))
        db.flush()
        db.get(KnowledgeBase,ids['kb']).active_index_revision_id=ids['r2']
        token=new_session(db,db.get(User,ids['alice']),1)
    image=io.BytesIO(); Image.new('RGB',(10,20),'blue').save(image,format='PNG')
    def scope(n=1, user='alice'):
        return KnowledgeAssetScope(user_id=ids[user],kb_id=ids['kb'],revision_id=ids[f'r{n}'],permission_epoch=0)
    def put(n=1, db=None, **extra):
        metadata=dict(document_version_id=ids[f'v{n}'],content_revision_id=ids[f'c{n}'],media_type='image/png',width=10,height=20,
                      locator={'kind':'pdf','page':1,'page_width':200,'page_height':100,'bbox':[0,0,200,100]},parser_fingerprint='parser-v1',**extra)
        if db is not None:
            db.info['asset_root']=settings.asset_root
            return put_asset(db,scope(n),image.getvalue(),metadata)
        with database.transaction() as db:
            db.info['asset_root']=settings.asset_root
            return put_asset(db,scope(n),image.getvalue(),metadata)
    return database,settings,ids,scope,put,token,image.getvalue()


def test_same_image_keeps_version_identity_and_rechecks_permissions(media_platform):
    database,settings,ids,scope,put,_,image=media_platform
    first,second=put(1),put(2)
    assert first.asset_id != second.asset_id and first.sha256 == second.sha256
    with database.transaction() as db:
        db.info['asset_root']=settings.asset_root
        assert get_asset(db,scope(1),first.asset_id).document_version_id == ids['v1']
        assert read_asset_bytes(db,scope(1),first.asset_id) == image
        for bad in [scope(2),scope(1,'bob')]:
            with pytest.raises(ValueError): get_asset(db,bad,first.asset_id)
        db.get(KnowledgeBase,ids['kb']).permission_epoch=1; db.flush()
        with pytest.raises(ValueError): get_asset(db,scope(1),first.asset_id)


def test_asset_api_returns_bytes_and_never_bypasses_revocation(media_platform):
    database,settings,ids,scope,put,token,image=media_platform
    first=put(1)
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token)
        url=f'/api/media/{first.asset_id}?revision_id={ids["r1"]}'
        response=client.get(url)
        assert response.status_code == 200 and response.content == image
        assert response.headers['cache-control']=='no-store'
        preview=client.get(f'/api/media/{first.asset_id}/preview?revision_id={ids["r1"]}')
        assert preview.status_code == 200
        assert Image.open(io.BytesIO(preview.content)).size == (10,20)
        assert client.get(f'/api/media/{first.asset_id}?revision_id={ids["r2"]}').status_code == 404
        with database.transaction() as db:
            db.delete(db.get(Membership,(ids['kb'],ids['alice'])))
        assert client.get(url).status_code == 404


def test_rollback_removes_new_asset_bytes(media_platform):
    database,settings,_,_,put,_,_=media_platform
    with pytest.raises(RuntimeError):
        with database.transaction() as db:
            put(db=db)
            raise RuntimeError('simulated failure')
    assert not [p for p in settings.asset_root.rglob('*') if p.is_file()]
    with database.transaction() as db:
        assert db.scalar(select(MediaAsset.id)) is None


def test_session_assets_do_not_cross_conversations(media_platform):
    database,settings,ids,_,_,_,image=media_platform
    scope=SessionAssetScope(user_id=ids['alice'],conversation_id=ids['conversation'])
    with database.transaction() as db:
        db.info['asset_root']=settings.asset_root
        asset=put_asset(db,scope,image,dict(media_type='image/png',width=10,height=20,
            locator={'kind':'image','width':10,'height':20,'bbox':[0,0,10,20]},parser_fingerprint='upload-v1'))
        assert get_asset(db,scope,asset.asset_id).conversation_id==ids['conversation']
        with pytest.raises(ValueError):
            get_asset(db,SessionAssetScope(user_id=ids['alice'],conversation_id=ids['other_conversation']),asset.asset_id)


def test_model_call_has_exactly_one_owner(media_platform):
    database,_,ids,_,_,_,_=media_platform
    common=dict(purpose='vision',config_fingerprint='x',request_hash='x',status='started',details={})
    with database.transaction() as db:
        db.add(ModelCall(ingestion_job_id=ids['job'],**common))
    for owners in [{},dict(revision_id=ids['r1'],ingestion_job_id=ids['job'])]:
        with pytest.raises(IntegrityError):
            with database.transaction() as db:
                db.add(ModelCall(**owners,**common));db.flush()


def test_deleted_document_and_tampered_bytes_are_unavailable(media_platform):
    database,settings,ids,scope,put,_,_=media_platform
    first=put(1)
    with database.transaction() as db:
        db.info['asset_root']=settings.asset_root
        path=settings.asset_root / db.get(MediaAsset,first.asset_id).storage_key
        original=path.read_bytes(); path.write_bytes(b'tampered')
        with pytest.raises(ValueError,match='integrity'): read_asset_bytes(db,scope(1),first.asset_id)
        path.write_bytes(original)
        db.get(Document,ids['doc']).deleted_at=utcnow();db.flush()
        with pytest.raises(ValueError): get_asset(db,scope(1),first.asset_id)


def test_cleanup_retains_historical_reference_then_removes_deleted_document(media_platform):
    from workbench.ingestion.cleanup import cleanup_media_version
    database,settings,ids,_,put,_,_=media_platform
    first=put(1)
    with database.transaction() as db:
        db.info['asset_root']=settings.asset_root
        path=settings.asset_root / db.get(MediaAsset,first.asset_id).storage_key
        assert cleanup_media_version(db,ids['v1']) == 0
        assert path.exists()
        db.get(Document,ids['doc']).deleted_at=utcnow(); db.flush()
        assert cleanup_media_version(db,ids['v1']) == 1
        assert db.get(MediaAsset,first.asset_id).deleted_at is not None
    assert not path.exists()


def test_crop_transform_cannot_reference_another_version_or_outside_parent(media_platform):
    database,settings,ids,_,put,_,_=media_platform
    parent=put(1)
    with pytest.raises(ValueError):
        put(2,parent_asset_id=parent.asset_id,parent_transform=[1,0,0,1,0,0])
    with pytest.raises(ValueError):
        put(1,parent_asset_id=parent.asset_id,parent_transform=[1,0,0,1,1000,0])
    with pytest.raises(ValueError):
        put(1,parent_asset_id=parent.asset_id,parent_transform=[0,0,0,0,0,0])


def test_source_media_refs_are_checked_against_pinned_revision(media_platform):
    from workbench.domain.contracts import QueryScope, SourceSpan
    from workbench.domain.evidence import media_references
    database,_,ids,_,put,_,_=media_platform
    first=put(1)
    span=SourceSpan(block_id='synthetic',start=0,end=3,kind='image',locator={'asset_id':first.asset_id})
    with database.transaction() as db:
        pinned=QueryScope(user_id=ids['alice'],revisions={ids['kb']:ids['r1']},permission_epochs={ids['kb']:0})
        assert media_references(db,pinned,ids['kb'],[span]) == ([first.asset_id],[])
        bad=pinned.model_copy(update={'revisions':{ids['kb']:ids['r2']}})
        with pytest.raises(ValueError): media_references(db,bad,ids['kb'],[span])


def test_media_bytes_are_private_on_local_filesystem(media_platform):
    database,settings,_,_,put,_,_=media_platform
    ref=put(1)
    with database.transaction() as db:
        path=settings.asset_root/db.get(MediaAsset,ref.asset_id).storage_key
        assert path.stat().st_mode & 0o077 == 0
