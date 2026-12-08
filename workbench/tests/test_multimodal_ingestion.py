"""Offline media ingestion: synthetic source bytes and recorded HTTP only."""
import base64
import json

import httpx
import pytest
from sqlalchemy import select

from workbench.models.providers import ModelError, Provider, ProviderConfig
from workbench.models.workload import request_measurement
from workbench.storage.schema import Job, ModelCall
from workbench.tests.test_media_contracts import media_platform
from workbench.tests.test_model_providers import mock_http


def test_image_base64_is_not_text_token_input():
    def payload(data):
        return {'messages':[{'role':'user','content':[{'type':'text','text':'Read the diagram'},
            {'type':'image_url','image_url':{'url':'data:image/png;base64,'+base64.b64encode(data).decode()}}]}]}
    small=request_measurement(payload(b'x'))
    large=request_measurement(payload(b'x'*10000))
    assert large['image_input_bytes'] == 10000
    assert small['text_input_bytes'] == large['text_input_bytes']
    assert large['utf8_bytes'] > small['utf8_bytes']
    assert large['provider_image_tokens'] is None


def test_ingestion_retries_and_new_provider_share_one_job_budget(media_platform,monkeypatch):
    database,_,ids,_,_,_,_=media_platform
    with database.transaction() as db:
        job=db.get(Job,ids['job']);job.status='running';job.lease_token='current'
    monkeypatch.setenv('WORKBENCH_INGESTION_MAX_MODEL_CALLS','2')
    requests=[]
    def response(request):
        requests.append(request)
        if len(requests)==1: return httpx.Response(429,headers={'Retry-After':'0'})
        return httpx.Response(200,json={'choices':[{'message':{'content':'synthetic OCR'}}]})
    mock_http(monkeypatch,response)
    config=ProviderConfig('vision','http://synthetic.invalid/v1','fixture',rate_limit_retries=1)
    provider=Provider(config,database,ingestion_job_id=ids['job'],ingestion_token='current')
    assert provider.chat([{'role':'user','content':'read image'}],purpose='ingestion_vision')=='synthetic OCR'
    restarted=Provider(config,database,ingestion_job_id=ids['job'],ingestion_token='current')
    with pytest.raises(ModelError,match='ingestion_model_budget_exceeded'):
        restarted.chat([{'role':'user','content':'read another image'}],purpose='ingestion_vision')
    assert len(requests)==2
    with database.transaction() as db:
        rows=db.scalars(select(ModelCall).where(ModelCall.ingestion_job_id==ids['job']).order_by(ModelCall.created_at)).all()
        assert [r.status for r in rows]==['rejected','received']
        assert all(r.run_id is None and r.revision_id is None for r in rows)
        assert rows[-1].details['usage'] is None
        assert all('request' not in r.details for r in rows)


def test_ingestion_stale_lease_and_unknown_response_cannot_spend_again(media_platform,monkeypatch):
    database,_,ids,_,_,_,_=media_platform
    with database.transaction() as db:
        job=db.get(Job,ids['job']);job.status='running';job.lease_token='current'
    def timeout(request): raise httpx.ReadTimeout('synthetic',request=request)
    mock_http(monkeypatch,timeout)
    config=ProviderConfig('vision','http://synthetic.invalid/v1','fixture')
    stale=Provider(config,database,ingestion_job_id=ids['job'],ingestion_token='old')
    with pytest.raises(ModelError,match='ingestion_not_active'):
        stale.chat([{'role':'user','content':'read'}],purpose='ingestion_vision')
    current=Provider(config,database,ingestion_job_id=ids['job'],ingestion_token='current')
    with pytest.raises(ModelError): current.chat([{'role':'user','content':'read'}],purpose='ingestion_vision')
    with pytest.raises(ModelError,match='prior_request_outcome_unknown'):
        current.chat([{'role':'user','content':'read'}],purpose='ingestion_vision')
    with database.transaction() as db:
        assert len(db.scalars(select(ModelCall).where(ModelCall.ingestion_job_id==ids['job'])).all())==1


def test_mixed_pdf_retains_image_even_when_native_text_is_sufficient():
    from workbench.ingestion.media_parser import ParseContext, parse_media
    # A real one-page vector PDF: the blue rectangle remains a visual asset.
    stream=b'BT /F1 12 Tf 20 150 Td (Synthetic manual has enough native text.) Tj ET 0 0 1 rg 20 20 80 60 re f'
    data=make_pdf(stream)
    result=parse_media(data,'application/pdf',ParseContext(document_version_id='v1'))
    assert result.status=='complete'
    assert any('Synthetic manual' in b.text for b in result.blocks)
    assert len(result.assets)==1
    assert result.assets[0].locator.page==1
    assert result.asset_data[result.assets[0].asset_id].startswith(b'\x89PNG')
    assert any(b.extraction_method=='visual_proxy' for b in result.blocks)


def make_pdf(stream,rotation=0):
    objects=[b'<< /Type /Catalog /Pages 2 0 R >>',b'<< /Type /Pages /Kids [5 0 R] /Count 1 >>',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
        b'<< /Length '+str(len(stream)).encode()+b' >>\nstream\n'+stream+b'\nendstream',
        f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Rotate {rotation} /Resources << /Font << /F1 3 0 R >> >> /Contents 4 0 R >>'.encode()]
    data=b'%PDF-1.4\n';offsets=[]
    for i,obj in enumerate(objects,1):
        offsets.append(len(data));data+=f'{i} 0 obj\n'.encode()+obj+b'\nendobj\n'
    start=len(data)
    data+=b'xref\n0 6\n0000000000 65535 f \n'+b''.join(f'{offset:010} 00000 n \n'.encode() for offset in offsets)
    return data+f'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF'.encode()


def test_scanned_page_without_ocr_is_partial_and_config_changes_identity():
    from workbench.ingestion.media_parser import ParseContext, ParseConfig, parse_media
    config=ParseConfig(ocr_command='definitely-no-ocr-binary')
    ctx=ParseContext(document_version_id='v1',config=config)
    result=parse_media(make_pdf(b'0 0 1 rg 20 20 80 60 re f',90),'application/pdf',ctx)
    assert result.status=='partial'
    assert 'ocr_unavailable' in result.warnings
    assert result.assets[0].locator.rotation==90
    assert ctx.fingerprint != ParseContext(document_version_id='v1',config=ParseConfig(render_scale=1)).fingerprint


def test_docx_preserves_paragraph_picture_table_order(media_platform):
    import io
    from docx import Document
    from workbench.ingestion.office import parse_office
    from workbench.ingestion.media_parser import ParseContext
    document=Document();document.add_paragraph('Before picture')
    document.add_picture(io.BytesIO(media_platform[-1]))
    table=document.add_table(rows=2,cols=2)
    table.cell(0,0).text='delay';table.cell(0,1).text='unit'
    table.cell(1,0).text='10';table.cell(1,1).text='ms'
    document.add_paragraph('After table')
    output=io.BytesIO();document.save(output)
    result=parse_office(output.getvalue(),'application/vnd.openxmlformats-officedocument.wordprocessingml.document',ParseContext(document_version_id='v1'))
    assert [b.kind for b in result.blocks]==['paragraph','image','table','paragraph']
    assert len(result.assets)==1 and len(result.tables)==1
    assert all('page' not in b.source_locator for b in result.blocks)
    assert result.tables[0].cells[2].value=='10'


def test_vision_request_contains_actual_image_bytes_and_keeps_observation_type(media_platform,monkeypatch):
    from workbench.models.vision import VisionImage, VisionRequest, inspect_images
    data=media_platform[-1]
    requests=[]
    def respond(request):
        body=json.loads(request.content);requests.append(body)
        blocks=body['messages'][-1]['content']
        images=[part for part in blocks if part['type']=='image_url']
        assert len(images)==2
        assert base64.b64decode(images[0]['image_url']['url'].split(',')[1])==data
        assert body['model']=='fixture-vision'
        answer={'observations':[{'asset_id':key,'text':'blue rectangle','uncertainty':'high'} for key in ['a','b']]}
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(answer)}}]})
    mock_http(monkeypatch,respond)
    provider=Provider(ProviderConfig('vision','http://synthetic.invalid/v1','fixture-vision'))
    observations=inspect_images(provider,VisionRequest(images=[VisionImage('a',data),VisionImage('b',data)],question='Compare colors'))
    assert [o.asset_id for o in observations]==['a','b']
    assert all(o.method=='vision' and o.uncertainty=='high' for o in observations)
    assert provider.calls[0]['usage'] is None
    assert len(requests)==1


def test_docx_upload_ingestion_persists_images_tables_and_source_links(tmp_path):
    import io
    from docx import Document as OfficeDocument
    from PIL import Image
    from workbench.tests.test_enterprise import platform as fixture
    from workbench.workers.ingest import run_ingestion
    from workbench.storage.schema import MediaAsset,MediaObservation,TableRecord,ContentBlock,DocumentVersion
    fixture_run=fixture.__wrapped__(tmp_path)
    client,database,settings,kb=next(fixture_run)
    try:
        image=io.BytesIO();Image.new('RGB',(10,10),'blue').save(image,format='PNG')
        document=OfficeDocument();document.add_paragraph('Synthetic pump diagram')
        document.add_picture(io.BytesIO(image.getvalue()))
        document.add_table(rows=1,cols=1).cell(0,0).text='10 ms'
        data=io.BytesIO();document.save(data)
        response=client.post(f'/api/knowledge-bases/{kb}/documents',files={'file':('synthetic.docx',data.getvalue(),
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document')})
        assert response.status_code==202,response.text
        item=response.json();run_ingestion(database,settings,item['job_id'])
        with database.transaction() as db:
            version=db.get(DocumentVersion,item['version_id'])
            assert version.status=='parsed'
            image=db.scalar(select(MediaAsset).where(MediaAsset.document_version_id==version.id))
            assert image and image.content_revision_id==version.content_revision_id
            assert (settings.asset_root/image.storage_key).read_bytes().startswith(b'\x89PNG')
            blocks=db.scalars(select(ContentBlock).where(ContentBlock.content_revision_id==version.content_revision_id)).all()
            assert any(b.locator.get('asset_id')==image.id for b in blocks)
            assert db.scalar(select(TableRecord).where(TableRecord.content_revision_id==version.content_revision_id))
        from workbench.ingestion.content import rechunk_knowledge_base
        assert rechunk_knowledge_base(database,settings,kb)['rechunked']==0
    finally:
        fixture_run.close()


def test_missing_ocr_cannot_publish_image_as_completely_parsed(tmp_path,monkeypatch):
    import io
    from PIL import Image
    from workbench.tests.test_enterprise import platform as fixture
    from workbench.workers.ingest import run_ingestion
    from workbench.storage.schema import DocumentVersion,ContentRevision,MediaAsset
    monkeypatch.setenv('WORKBENCH_OCR_COMMAND','no-such-ocr')
    fixture_run=fixture.__wrapped__(tmp_path)
    client,database,settings,kb=next(fixture_run)
    try:
        image=io.BytesIO();Image.new('RGB',(10,10),'blue').save(image,format='PNG')
        response=client.post(f'/api/knowledge-bases/{kb}/documents',files={'file':('scan.png',image.getvalue(),'image/png')})
        assert response.status_code==202,response.text
        item=response.json();run_ingestion(database,settings,item['job_id'])
        with database.transaction() as db:
            version=db.get(DocumentVersion,item['version_id'])
            assert version.status=='parse_partial'
            assert db.get(ContentRevision,version.content_revision_id).status=='partial'
            assert db.get(Job,item['job_id']).status=='failed'
            assert db.scalar(select(MediaAsset.id).where(MediaAsset.document_version_id==version.id))
    finally:
        fixture_run.close()


def test_ocr_configuration_change_bypasses_completed_parse_cache(media_platform,monkeypatch,tmp_path):
    import hashlib
    from dataclasses import replace
    from workbench.ingestion import parse_cache
    from workbench.ingestion.media_parser import ParseConfig
    from workbench.storage.schema import DocumentVersion
    database,_,ids,_,_,_,_=media_platform
    data=make_pdf(b'BT /F1 12 Tf 20 150 Td (Native text.) Tj ET 0 0 1 rg 20 20 80 60 re f')
    path=tmp_path/'source.pdf';path.write_bytes(data)
    with database.transaction() as db:
        job=db.get(Job,ids['job']);job.status='running';job.lease_token='current'
        db.get(DocumentVersion,ids['v1']).sha256=hashlib.sha256(data).hexdigest()
    first,hit=parse_cache.parse(database,ids['job'],'current',path,'application/pdf',True)
    assert not hit
    second,hit=parse_cache.parse(database,ids['job'],'current',path,'application/pdf',True)
    assert hit and first.asset_data==second.asset_data
    monkeypatch.setattr(ParseConfig,'from_env',classmethod(lambda cls: cls(render_scale=2)))
    third,hit=parse_cache.parse(database,ids['job'],'current',path,'application/pdf',True)
    assert not hit and third.assets[0].width!=first.assets[0].width


def test_ingestion_job_api_reports_usage_without_private_source(media_platform):
    from fastapi.testclient import TestClient
    from workbench.enterprise import create_enterprise_app
    database,settings,ids,_,_,token,_=media_platform
    with database.transaction() as db:
        db.add(ModelCall(ingestion_job_id=ids['job'],purpose='ingestion_vision',config_fingerprint='x',request_hash='x',
            status='received',details={'usage':{'prompt_tokens':12},'request':'private-image-body'}))
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token)
        response=client.get('/api/jobs/'+ids['job'])
        assert response.status_code==200
        report=response.json()['model_usage']
        assert report['tokens']['input_tokens']['known_total']==12
        assert report['tokens']['output_tokens']['known_total'] is None
        assert 'private-image-body' not in response.text


def test_rotated_pdf_locator_uses_original_page_dimensions():
    from workbench.ingestion.media_parser import ParseContext,ParseConfig,parse_media
    data=make_pdf(b'0 0 1 rg 20 20 50 40 re f',90).replace(b'/MediaBox [0 0 200 200]',b'/MediaBox [0 0 200 100]')
    result=parse_media(data,'application/pdf',ParseContext(document_version_id='v1',config=ParseConfig(ocr_command='no-ocr')))
    asset=result.assets[0]
    assert (asset.locator.page_width,asset.locator.page_height)==(200,100)
    assert (asset.width,asset.height)==(150,300)


def test_completed_retry_replaces_partial_revision_without_mutating_history(tmp_path,monkeypatch):
    import io
    from PIL import Image
    from workbench.tests.test_enterprise import platform as fixture
    from workbench.workers.ingest import run_ingestion
    from workbench.storage.schema import DocumentVersion,ContentRevision
    from workbench.ingestion import media_parser
    monkeypatch.setattr(media_parser,'_ocr',lambda *args: ('','ocr_failed'))
    fixture_run=fixture.__wrapped__(tmp_path)
    client,database,settings,kb=next(fixture_run)
    try:
        image=io.BytesIO();Image.new('RGB',(10,10),'blue').save(image,format='PNG')
        item=client.post(f'/api/knowledge-bases/{kb}/documents',files={'file':('scan.png',image.getvalue(),'image/png')}).json()
        run_ingestion(database,settings,item['job_id'])
        with database.transaction() as db: old=db.get(DocumentVersion,item['version_id']).content_revision_id
        monkeypatch.setattr(media_parser,'_ocr',lambda *args: ('Synthetic readable text',None))
        assert client.post(f'/api/jobs/{item["job_id"]}/retry').status_code==200
        run_ingestion(database,settings,item['job_id'])
        with database.transaction() as db:
            version=db.get(DocumentVersion,item['version_id'])
            assert version.content_revision_id!=old
            assert db.get(ContentRevision,old).status=='partial'
            assert db.get(ContentRevision,version.content_revision_id).status=='ready'
    finally: fixture_run.close()


def test_deleted_media_removes_derived_observations_and_cached_image_payloads(media_platform):
    from workbench.ingestion.cleanup import cleanup_media_version
    from workbench.storage.schema import Document,MediaObservation,BuildArtifact,utcnow
    database,settings,ids,_,put,_,_=media_platform
    asset=put(1)
    with database.transaction() as db:
        db.add(MediaObservation(asset_id=asset.asset_id,payload={'text':'private derived text'}))
        db.add(BuildArtifact(kb_id=ids['kb'],cache_key='x',kind='parse',payload={'asset_data':'private'},payload_hash='x'))
        db.get(Document,ids['doc']).deleted_at=utcnow();db.flush()
        db.info['asset_root']=settings.asset_root
        cleanup_media_version(db,ids['v1'])
        assert db.scalar(select(MediaObservation.id).where(MediaObservation.asset_id==asset.asset_id)) is None
        assert db.get(BuildArtifact,(ids['kb'],'x')) is None
