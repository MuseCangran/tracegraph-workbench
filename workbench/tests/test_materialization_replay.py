"""Cross-job migration of known receipts; synthetic SQL only, no model transport."""
import copy
import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from workbench.domain.contracts import fingerprint
from workbench.domain.knowledge import Ontology
from workbench.ingestion.specialized import PROMPT, configuration, extraction_payload
from workbench.storage.schema import (
    BuildArtifact, Chunk, ContentBlock, IndexRevision, Job, KnowledgeBase, ModelCall, RevisionKnowledge,
)
from workbench.tests.test_rag_contracts import platform, prepared_revision


@pytest.fixture
def recorded(platform):
    _, database, _, kb = platform
    rid, job, _ = prepared_revision(platform)
    config = {'specialized': configuration({}),
              'chat': {'kind':'extraction','model':'saved-model','endpoint':'https://synthetic.invalid/v1',
                       'max_output_tokens':1200},
              'embedding': {'kind':'embedding','model':'saved-embedding','endpoint':'https://synthetic.invalid/v1',
                            'dimensions':2}, 'build': {'cache':False, 'extraction':'unified', 'community_reports':'off'}}
    with database.transaction() as db:
        rev = db.get(IndexRevision,rid)
        rev.manifest = {**rev.manifest,'config':config}
        rev.config_fingerprint = fingerprint(config)
        rev.status='ready'
        for cid in rev.manifest['extraction_chunk_ids']:
            chunk=db.get(Chunk,cid)
            blocks={s['block_id']:db.get(ContentBlock,s['block_id']) for s in chunk.source_spans}
            payload=extraction_payload(chunk,blocks,Ontology(),config['specialized'])
            raw=json.dumps({'propositions':[{'text':chunk.text,'entities':[],
                                            'quotes':[blocks[s['block_id']].text[s['start']:s['end']]
                                                      for s in chunk.source_spans]}]})
            request={'model':'saved-model','messages':[{'role':'system','content':PROMPT},
                {'role':'user','content':json.dumps(payload,ensure_ascii=False)}],
                'max_tokens':1200,'temperature':0.0,'response_format':{'type':'json_object'}}
            response={'choices':[{'message':{'content':raw},'finish_reason':'stop'}]}
            db.add(ModelCall(id=uuid4().hex,revision_id=rid,purpose='specialized_extraction',
                   config_fingerprint=fingerprint(config['chat']), request_hash=fingerprint(request),status='received',
                   details={'replay_response':response,'replay_hash':fingerprint(response),
                            'response_hash':'original-full-response-hash'}))
    return database,rid,job,kb,config


def exported(recorded,tmp_path):
    from workbench.ingestion.materialization_replay import export_receipts
    database,rid,*_=recorded
    output=tmp_path/'receipts.json'
    bundle=export_receipts(database,rid,output)
    assert json.loads(output.read_text())==bundle
    return bundle


def target(recorded):
    from workbench.ingestion.publication import snapshot
    database,rid,_,kb,config=recorded
    with database.transaction() as db:
        knowledge=db.get(KnowledgeBase,kb)
        old=db.get(IndexRevision,rid)
        previous=db.get(Job,old.job_id)
        job=Job(id=uuid4().hex,kb_id=kb,document_version_id=previous.document_version_id,
                kind='index_migration_test',status='running',lease_token='lease')
        db.add(job);db.flush()
        rev=snapshot(db,knowledge,knowledge.created_by,job.id,config)
        return rev.id


def test_cross_job_import_materializes_without_provider_or_fabricated_calls(recorded,tmp_path):
    from workbench.ingestion.materialization_replay import import_receipts
    from workbench.ingestion.specialized import extract_revision
    bundle=exported(recorded,tmp_path)
    assert len(bundle['receipts'])==1 and bundle['unavailable']==[]
    rid=target(recorded)
    database,old,old_job,kb,_=recorded
    artifact,keys=import_receipts(database,bundle,rid)
    assert artifact.propositions and keys
    with database.transaction() as db:
        assert db.get(RevisionKnowledge,rid) is None  # Created only at normal publication.
        assert db.get(BuildArtifact,(kb,keys[0])).payload['artifact']==artifact.model_dump()
        assert list(db.scalars(select(ModelCall).where(ModelCall.revision_id==rid)))==[]
        manifest=db.get(IndexRevision,rid).manifest
        assert manifest['materialization_import']['source_job_id']==old_job
    class NoProvider:
        def __getattr__(self,name): raise AssertionError('Provider must not be accessed: '+name)
    result,loaded=extract_revision(database,rid,kb,[{'id':bundle['receipts'][0]['sources']['chunk']['id']}],
                                  NoProvider(),recorded[-1]['specialized'],lambda:None)
    assert result==artifact and loaded==keys


@pytest.mark.parametrize('mutation',['response','request','source','model','protocol'])
def test_offline_materialization_rejects_tampering_and_semantic_mismatch(recorded,tmp_path,mutation):
    from workbench.ingestion.materialization_replay import materialize_receipt
    receipt=copy.deepcopy(exported(recorded,tmp_path)['receipts'][0])
    sources=copy.deepcopy(receipt['sources'])
    policy={'support_policy':'paragraph-qualified-v1','model_semantic':receipt['model_semantic']}
    if mutation=='response':receipt['response']['choices'][0]['message']['content']='{}'
    if mutation=='request':receipt['request']['model']='another-model'
    if mutation=='source':sources['blocks'][0]['text']+=' altered'
    if mutation=='model':policy['model_semantic']={**policy['model_semantic'],'model':'different'}
    if mutation=='protocol':receipt['extraction_config']['prompt_hash']='different'
    with pytest.raises(ValueError):materialize_receipt(receipt,sources,policy)


def test_unknown_or_missing_receipt_is_unavailable_and_cannot_import(recorded,tmp_path):
    from workbench.ingestion.materialization_replay import import_receipts
    database,*_=recorded
    with database.transaction() as db:
        call=db.scalar(select(ModelCall))
        call.status='response_unknown'
    bundle=exported(recorded,tmp_path)
    assert bundle['receipts']==[]
    assert bundle['unavailable'][0]['reason']=='response_unknown'
    with pytest.raises(ValueError,match='unavailable'):
        import_receipts(database,bundle,target(recorded))


def test_import_rechecks_target_sources_before_any_artifact_write(recorded,tmp_path):
    from workbench.ingestion.materialization_replay import import_receipts
    bundle=exported(recorded,tmp_path);rid=target(recorded)
    database,*_=recorded
    with database.transaction() as db:
        block=db.scalar(select(ContentBlock))
        block.text+=' changed'
    with pytest.raises(ValueError):import_receipts(database,bundle,rid)
    with database.transaction() as db:
        assert db.get(RevisionKnowledge,rid) is None


def test_export_rejects_saved_response_hash_corruption(recorded,tmp_path):
    from workbench.ingestion.materialization_replay import export_receipts
    database,rid,*_=recorded
    with database.transaction() as db:
        call=db.scalar(select(ModelCall));call.details={**call.details,'replay_hash':'bad'}
    with pytest.raises(ValueError,match='response_hash'):
        export_receipts(database,rid,tmp_path/'must-not-exist.json')
    assert not (tmp_path/'must-not-exist.json').exists()


def test_missing_receipts_can_be_explicitly_imported_as_source_only(recorded,tmp_path):
    from workbench.ingestion.materialization_replay import import_receipts
    database,*_=recorded
    with database.transaction() as db:
        db.scalar(select(ModelCall)).status='response_unknown'
    bundle=exported(recorded,tmp_path)
    artifact,_=import_receipts(database,bundle,target(recorded),allow_source_only=True)
    assert artifact.propositions and not artifact.facts and not artifact.entities
    assert artifact.quality['errors'][0]['code']=='migration_response_unknown_source_only'
    with database.session() as db:
        assert len(list(db.scalars(select(ModelCall))))==1
        assert db.scalar(select(ModelCall)).status=='response_unknown'


def test_verified_embedding_receipts_reuse_only_exact_text_and_delegate_new_inputs(recorded,tmp_path,monkeypatch):
    monkeypatch.setenv('WORKBENCH_BUILD_MAX_MODEL_CALLS', '10')
    from workbench.ingestion.materialization_replay import ReplayedEmbeddings
    from workbench.models.providers import ProviderConfig
    database,rid,_,_,config=recorded
    model=ProviderConfig(kind='embedding',model='saved-embedding',base_url='https://synthetic.invalid/v1',dimensions=2)
    with database.transaction() as db:
        rev=db.get(IndexRevision,rid)
        config=copy.deepcopy(config);config['embedding']=model.public()
        config['embedding_semantic']=model.semantic()
        rev.manifest={**rev.manifest,'config':config};rev.config_fingerprint=fingerprint(config)
        chunks=db.scalars(select(Chunk).where(Chunk.id.in_(rev.manifest['retrieval_chunk_ids'])).order_by(Chunk.id)).all()
        texts=[c.retrieval_text for c in chunks]
        request={'model':model.model,'input':texts,'encoding_format':'float'}
        response={'data':[{'index':i,'embedding':[1.,float(i+1)]} for i in range(len(texts))]}
        db.add(ModelCall(id=uuid4().hex,revision_id=rid,purpose='embedding',status='received',
                        request_hash=fingerprint(request),config_fingerprint=model.key,
                        details={'replay_response':response,'replay_hash':fingerprint(response)}))
    bundle=exported((database,rid,*recorded[2:]),tmp_path)
    assert bundle['vectors'][0]['text']==texts[0]
    class NewEmbedding:
        config=model
        def embed(self, values):
            # External boundary only: the saved exact input must never be sent.
            assert values==['new text']
            return [[8.,9.]]
    replay=ReplayedEmbeddings(NewEmbedding(),bundle)
    assert replay.embed([texts[0],'new text',texts[0]])==[[1.,1.],[8.,9.],[1.,1.]]
    assert replay.embed(['new text'])==[[8.,9.]]


def test_atomic_queue_keeps_old_active_and_prepares_import_before_outbox(recorded,tmp_path):
    from workbench.ingestion.materialization_replay import queue_materialization
    from workbench.storage.schema import OutboxEvent
    database,rid,job,kb,config=recorded
    bundle=exported(recorded,tmp_path)
    with database.transaction() as db:
        db.get(Job,job).status='succeeded'
        knowledge=db.get(KnowledgeBase,kb)
        knowledge.active_index_revision_id=rid
        actor=knowledge.created_by
    result=queue_materialization(database,kb,actor,bundle,config)
    with database.session() as db:
        assert db.get(KnowledgeBase,kb).active_index_revision_id==rid
        new=db.get(IndexRevision,result['revision_id'])
        assert new.expected_active_id==rid and new.manifest['materialization_import']
        assert db.get(Job,result['job_id']).status=='queued'
        assert db.scalar(select(OutboxEvent).where(OutboxEvent.job_id==result['job_id'])) is not None
    assert queue_materialization(database,kb,actor,bundle,config)==result


@pytest.mark.parametrize('retry',[False,True])
def test_normal_build_consumes_import_and_saved_vectors_before_any_http(recorded,platform,tmp_path,monkeypatch,retry):
    """Real build/Lance pipeline, only external Neo4j replaced; no HTTP is allowed."""
    from workbench.models.providers import ProviderConfig
    from workbench.ingestion.materialization_replay import export_receipts, import_receipts
    from workbench.ingestion.publication import run_build
    from workbench.graph.specialized import project
    import httpx
    database,rid,_,kb,config=recorded
    for kind,model in [('EXTRACTION','saved-model'),('EMBEDDING','saved-embedding')]:
        monkeypatch.setenv('WORKBENCH_'+kind+'_MODEL',model)
        monkeypatch.setenv('WORKBENCH_'+kind+'_BASE_URL','https://synthetic.invalid/v1')
    monkeypatch.setenv('WORKBENCH_EMBEDDING_DIMENSIONS','2')
    monkeypatch.setenv('WORKBENCH_INDEX_ROOT',str(tmp_path/'index'))
    config=copy.deepcopy(config)
    config['chat']=ProviderConfig.from_env('extraction').public()
    config['embedding']=ProviderConfig.from_env('embedding').public()
    config['embedding_semantic']=ProviderConfig.from_env('embedding').semantic()
    config['build'].update(extraction='unified',community_reports='off')
    with database.transaction() as db:
        rev=db.get(IndexRevision,rid)
        rev.manifest={**rev.manifest,'config':config};rev.config_fingerprint=fingerprint(config)
        extraction=db.scalar(select(ModelCall))
        extraction.config_fingerprint=fingerprint(config['chat'])
        chunks=db.scalars(select(Chunk).where(Chunk.id.in_(rev.manifest['retrieval_chunk_ids'])).order_by(Chunk.id)).all()
        # Source-only fixture uses exact raw text for both entrances.
        for c in chunks: c.retrieval_text=c.text
        texts=[c.retrieval_text for c in chunks]
        for batch in [texts,[c.text for c in chunks]]:
            req={'model':'saved-embedding','input':batch,'encoding_format':'float'}
            response={'data':[{'index':i,'embedding':[1.,1.]} for i in range(len(batch))]}
            db.add(ModelCall(id=uuid4().hex,revision_id=rid,purpose='embedding',status='received',
                config_fingerprint=fingerprint(config['embedding']),request_hash=fingerprint(req),
                details={'replay_response':response,'replay_hash':fingerprint(response)}))
    bundle=export_receipts(database,rid)
    current=(database,rid,recorded[2],kb,config)
    new=target(current)
    import_receipts(database,bundle,new)
    with database.transaction() as db:
        rev=db.get(IndexRevision,new);job=rev.job_id
        db.get(Job,job).attempt_count=2 if retry else 1
    monkeypatch.setattr('workbench.ingestion.publication.build_config',lambda:config)
    class Graph:
        def close(self):pass
    monkeypatch.setattr('workbench.graph.store.GraphStore',Graph)
    monkeypatch.setattr('workbench.graph.specialized.build',lambda store,kb,rid,a:fingerprint(project(a)))
    def forbidden(*args,**kwargs):raise AssertionError('unexpected HTTP during fully reusable build')
    monkeypatch.setattr(httpx.Client,'post',forbidden)
    run_build(database,platform[2],job,'lease')
    with database.session() as db:
        revisions=list(db.scalars(select(IndexRevision).where(IndexRevision.job_id==job).order_by(IndexRevision.created_at)))
        latest=revisions[-1]
        assert latest.status=='ready',(latest.status,latest.error_code)
        assert latest.manifest['materialization_import']['source_revision']==rid
        assert db.get(KnowledgeBase,kb).active_index_revision_id==latest.id
        assert not list(db.scalars(select(ModelCall).where(ModelCall.revision_id==latest.id)))


def test_export_recovers_exact_receipt_from_earlier_job_and_preserves_its_provenance(recorded,tmp_path):
    from workbench.ingestion.materialization_replay import export_receipts
    database,rid,job,kb,config=recorded
    new=target(recorded)
    with database.transaction() as db:
        db.get(IndexRevision,new).status='ready'
    bundle=export_receipts(database,new)
    assert len(bundle['receipts'])==1
    assert bundle['source_revision']==new
    assert bundle['receipts'][0]['source_revision']==rid
    assert bundle['receipts'][0]['source_job_id']==job


def test_migration_requires_explicit_budget_before_new_embedding_spend(monkeypatch):
    from workbench.ingestion.materialization_replay import ReplayedEmbeddings
    from workbench.models.providers import ProviderConfig
    model=ProviderConfig(kind='embedding',model='saved',base_url='https://synthetic.invalid/v1',dimensions=2)
    class NoSpend:
        config=model
        def embed(self,values):raise AssertionError('unbounded model spend')
    monkeypatch.delenv('WORKBENCH_BUILD_MAX_MODEL_CALLS',raising=False)
    replay=ReplayedEmbeddings(NoSpend(),{'embedding_semantic':model.semantic(),'vectors':[]})
    with pytest.raises(ValueError,match='embedding_budget_required'):
        replay.embed(['new text'])


def test_preview_counts_missing_unique_inputs_without_model_calls(recorded,tmp_path):
    from workbench.ingestion.materialization_replay import preview_materialization
    bundle=exported(recorded,tmp_path)
    artifact,plan=preview_materialization(bundle,recorded[-1])
    assert artifact.propositions
    assert plan['reusable_unique_inputs']==0
    assert plan['new_unique_embedding_inputs']>0
    assert plan['new_extraction_calls']==0
    assert plan['minimum_embedding_http_calls']>0
    assert plan['old_extraction_protocols']==[bundle['receipts'][0]['extraction_config_hash']]


def test_import_rejects_generic_graph_build_before_any_artifact_write(recorded,tmp_path):
    from workbench.ingestion.materialization_replay import import_receipts
    bundle=exported(recorded,tmp_path);rid=target(recorded)
    database,_,_,kb,_=recorded
    with database.transaction() as db:
        revision=db.get(IndexRevision,rid)
        config=copy.deepcopy(revision.manifest['config'])
        config['build']['extraction']='legacy_dual'
        revision.manifest={**revision.manifest,'config':config}
        revision.config_fingerprint=fingerprint(config)
    with pytest.raises(ValueError,match='unified'):
        import_receipts(database,bundle,rid)
    with database.session() as db:
        assert db.get(IndexRevision,rid).manifest.get('materialization_import') is None


def test_unknown_embedding_batch_cannot_be_reissued_by_cross_job_import(recorded,tmp_path):
    from workbench.ingestion.materialization_replay import import_receipts, ReplayedEmbeddings
    from workbench.models.providers import ProviderConfig
    database,rid,_,kb,config=recorded
    with database.transaction() as db:
        revision=db.get(IndexRevision,rid)
        chunks=db.scalars(select(Chunk).where(Chunk.id.in_(revision.manifest['retrieval_chunk_ids'])).order_by(Chunk.id)).all()
        request={'model':'saved-embedding','input':[c.retrieval_text for c in chunks],'encoding_format':'float'}
        db.add(ModelCall(id=uuid4().hex,revision_id=rid,purpose='embedding',status='response_unknown',
                config_fingerprint=fingerprint(config['embedding']),request_hash=fingerprint(request),details={}))
    bundle=exported(recorded,tmp_path)
    assert bundle['inventory']['unavailable_embedding_batches'][0]['reason']=='response_unknown'
    with pytest.raises(ValueError,match='embedding_outcome_unknown'):
        import_receipts(database,bundle,target(recorded))
