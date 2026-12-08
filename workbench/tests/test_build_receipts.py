"""Build recovery must not depend on the optional cross-build cache."""
import json

import httpx
import pytest
from sqlalchemy import select

from workbench.models.providers import ModelError, Provider, ProviderConfig
from workbench.storage.schema import IndexRevision, KnowledgeBase, ModelCall
from workbench.tests.test_rag_contracts import platform, prepared_revision


def test_cache_disabled_receipt_replays_across_physical_revisions(platform, monkeypatch):
    from workbench.ingestion.publication import snapshot
    _,database,_,kb=platform
    rid,job,_=prepared_revision(platform)
    cfg=ProviderConfig(kind='extraction',model='synthetic',base_url='http://synthetic.invalid/v1')
    requests=[];real=httpx.Client
    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200,json={'choices':[{'message':{'content':'saved result',
            'reasoning_content':'private reasoning'},'finish_reason':'stop'}]})
    monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(respond),**kw))
    with database.transaction() as db:
        rev=db.get(IndexRevision,rid)
        rev.manifest={**rev.manifest,'config':{**rev.manifest['config'],'build':{'cache':False}}}
    messages=[{'role':'user','content':'synthetic source'}]
    assert Provider(cfg,database,revision_id=rid).chat(messages,'specialized_extraction')=='saved result'
    with database.transaction() as db:
        rev=db.get(IndexRevision,rid);knowledge=db.get(KnowledgeBase,kb)
        next_id=snapshot(db,knowledge,knowledge.created_by,job,rev.manifest['config']).id
    assert Provider(cfg,database,revision_id=next_id).chat(messages,'specialized_extraction')=='saved result'
    assert len(requests)==1
    with database.transaction() as db:
        receipt=db.scalar(select(ModelCall).where(ModelCall.revision_id==rid))
        assert 'private reasoning' not in json.dumps(receipt.details)
        assert receipt.details['replay_response']['choices'][0]['message']['content']=='saved result'
        receipt.details={**receipt.details,'replay_hash':'tampered'}
    with pytest.raises(ModelError,match='build_replay_hash_mismatch'):
        Provider(cfg,database,revision_id=next_id).chat(messages,'specialized_extraction')
    assert len(requests)==1


def test_embedding_batches_record_actual_items_and_return_every_vector(monkeypatch):
    real=httpx.Client
    def respond(request):
        rows=json.loads(request.content)['input']
        return httpx.Response(200,json={'data':[{'index':i,'embedding':[float(int(t)+1),1.]}
            for i,t in enumerate(rows)]})
    monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(respond),**kw))
    p=Provider(ProviderConfig(kind='embedding',model='synthetic',base_url='http://synthetic.invalid/v1',
                              dimensions=2,batch_size=16))
    result=p.embed([str(i) for i in range(52)])
    assert [v[0] for v in result]==list(range(1,53))
    assert [c['input_items'] for c in p.calls]==[16,16,16,4]


def test_failed_source_validation_precedes_generic_graph_spend(platform, monkeypatch):
    import workbench.ingestion.graph_adapter  # Import SDK types before HTTP transport substitution.
    from workbench.domain.contracts import fingerprint
    from workbench.ingestion.extraction_v2 import ExtractionError
    from workbench.ingestion.publication import build_config, run_build
    from workbench.storage.schema import BuildStageRun
    _,database,settings,_=platform
    monkeypatch.setenv('WORKBENCH_SPECIALIZED','true')
    for kind in ('CHAT','EMBEDDING'):
        monkeypatch.setenv('WORKBENCH_'+kind+'_MODEL','synthetic')
        monkeypatch.setenv('WORKBENCH_'+kind+'_BASE_URL','http://synthetic.invalid/v1')
    monkeypatch.setenv('WORKBENCH_EMBEDDING_DIMENSIONS','2')
    rid,job,_=prepared_revision(platform)
    with database.transaction() as db:
        rev=db.get(IndexRevision,rid);cfg=build_config()
        rev.manifest={**rev.manifest,'config':cfg};rev.config_fingerprint=fingerprint(cfg)
    real=httpx.Client
    def respond(request):
        rows=json.loads(request.content)['input']
        return httpx.Response(200,json={'data':[{'index':i,'embedding':[1.,1.]} for i,_ in enumerate(rows)]})
    monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(respond),**kw))
    def fail(*args):
        raise ExtractionError('source_error',[{'index':2,'code':'fact_subject_outside_proposition'}])
    monkeypatch.setattr('workbench.ingestion.specialized.extract_revision',fail)
    generic=[]
    def expensive(*args,**kwargs):
        generic.append(True)
        return {'entities':[],'relations':[],'communities':[],'status':'empty'}
    monkeypatch.setattr('workbench.ingestion.graph_adapter.extract_graph',expensive)
    run_build(database,settings,job,'lease')
    with database.transaction() as db:
        assert db.get(IndexRevision,rid).error_code=='extraction_source_error'
        stage=db.scalar(select(BuildStageRun).where(BuildStageRun.revision_id==rid,
            BuildStageRun.stage=='specialized_extract'))
        assert stage.details['errors']==[{'index':2,'code':'fact_subject_outside_proposition'}]
    assert not generic
