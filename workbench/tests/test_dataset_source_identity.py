"""Dataset input scope and source identity are distinct from reference answers."""
import json
from pathlib import Path
from types import SimpleNamespace
import pytest


def test_provided_scope_uses_input_binding_never_gold():
    from workbench.evaluation.source_identity import provided_document_ids
    corpus=[{'doc_id':'input','upload_filename':'input.txt','metadata':{'upstream_doc_id':'215'}},
            {'doc_id':'gold','upload_filename':'gold.txt','metadata':{'upstream_doc_id':'999'}}]
    library={'sources':[{'filename':'input.txt','document_id':'app-input'}, {'filename':'gold.txt','document_id':'app-gold'}]}
    case={'metadata':{'no_answer_scope':'provided_context','source_doc_id':'215'},'gold_doc_ids':['gold']}
    assert provided_document_ids(case,corpus,library)==['app-input']
    assert provided_document_ids({'gold_doc_ids':['input']},corpus,library)==[]
    with pytest.raises(ValueError,match='ambiguous'):
        provided_document_ids(case,corpus+[dict(corpus[0],doc_id='second')],library)


def test_metadata_rendering_preserves_body_identity():
    from workbench.retrieval.context import source_text, original_source_text
    e=SimpleNamespace(source_kind='text',spans=[],excerpt='Scientists made quantum dots.',source_metadata={'source':'Fortune','published_at':'2023-10-04'})
    rendered=source_text(e)
    assert 'Fortune' in rendered and 'not document body' in rendered
    assert original_source_text(e)=='Scientists made quantum dots.'
    assert 'Fortune' not in original_source_text(e)


def test_overlay_is_content_addressed_and_detects_tampering(tmp_path):
    from workbench.domain.source_identity import install_source_manifest, load_source_manifest
    payload={'schema':'source-identity-v1','documents':[]}
    mid=install_source_manifest(payload,tmp_path)
    assert load_source_manifest(mid,tmp_path)==payload
    assert install_source_manifest(payload,tmp_path)==mid
    (tmp_path/'source-identities'/f'{mid}.json').chmod(0o600)
    (tmp_path/'source-identities'/f'{mid}.json').write_text('{}')
    with pytest.raises(ValueError,match='hash'):
        load_source_manifest(mid,tmp_path)
    with pytest.raises(ValueError,match='identifier'):
        load_source_manifest('../escape',tmp_path)


def test_scope_document_filter_is_required_before_vector_limit(tmp_path):
    from workbench.domain.contracts import QueryScope, RetrievalConfig
    from workbench.retrieval.lance import LanceStore
    kb,rid,allowed,other=['a'*32,'b'*32,'c'*32,'d'*32]
    store=LanceStore(tmp_path)
    store.build(rid,[{'id':other,'kb_id':kb,'revision':rid,'text':'irrelevant','vector':[1.,0.]},
                     {'id':allowed,'kb_id':kb,'revision':rid,'text':'provided WiFi context','vector':[0.,1.]}])
    scope=QueryScope(user_id='u',revisions={kb:rid},permission_epochs={kb:0},document_ids=['doc'],allowed_chunk_ids=[allowed])
    hits=store.search(scope,'what is this document about?',RetrievalConfig(mode='dense',top_k=1),[1.,0.])
    assert [h.chunk_id for h in hits]==[allowed]

from workbench.tests.test_media_contracts import media_platform
from workbench.tests.test_query_workflow_contract import query_case


def test_server_scope_binds_metadata_document_version_and_authorization(query_case, monkeypatch):
    from workbench.domain.scope import bind_source_scope, check_scope, ScopeError
    from workbench.domain.contracts import QueryScope
    from workbench.domain.evidence import hydrate
    from workbench.domain.source_identity import install_source_manifest
    c=query_case; ids=c.ids
    monkeypatch.setenv('WORKBENCH_ASSET_ROOT',str(c.settings.asset_root))
    payload={'schema':'source-identity-v1','documents':[{'document_id':ids['doc'],'version_id':ids['v1'],
        'kb_id':ids['kb'],'revision_id':ids['r1'],'sha256':'1'*64,'source_metadata':{'source':'Original outlet'}}]}
    mid=install_source_manifest(payload,c.settings.asset_root)
    scope=QueryScope(user_id=ids['alice'],revisions={ids['kb']:ids['r1']},permission_epochs={ids['kb']:0})
    with c.database.transaction() as db:
        scoped=bind_source_scope(db,scope,[ids['doc']],mid)
        assert scoped.allowed_chunk_ids==[c.evidence_id[1:]]
        e=hydrate(db,scoped,c.evidence_id[1:],ids['kb'],['bm25'])
        assert e.source_metadata=={'source':'Original outlet'} and e.excerpt==c.source
        with pytest.raises(ScopeError):
            bind_source_scope(db,scope,['not-in-revision'],mid)
        with pytest.raises(ScopeError):
            bind_source_scope(db,scope.model_copy(update={'user_id':ids['bob']}),[ids['doc']],mid)
        bad=dict(payload,documents=[dict(payload['documents'][0],version_id=ids['v2'])])
        with pytest.raises(ScopeError):
            bind_source_scope(db,scope,[ids['doc']],install_source_manifest(bad,c.settings.asset_root))
        with pytest.raises(ScopeError):
            check_scope(db,scoped.model_copy(update={'allowed_chunk_ids':['f'*32]}))


def test_document_scope_rejects_image_from_other_document(media_platform):
    from workbench.agent.media_tools import asset_scope
    from workbench.domain.contracts import QueryScope
    from workbench.domain.scope import ScopeError
    database,settings,ids,_,put,_,_=media_platform
    image=put(1)
    scope=QueryScope(user_id=ids['alice'],revisions={ids['kb']:ids['r1']},permission_epochs={ids['kb']:0},document_ids=['other'])
    with database.transaction() as db:
        with pytest.raises(ScopeError,match='source_outside_scope'):
            asset_scope(db,scope,image.asset_id)


def test_scoped_chunks_include_parent_in_same_provided_document(query_case):
    from workbench.domain.scope import bind_source_scope
    from workbench.domain.contracts import QueryScope
    from workbench.storage.schema import Chunk, RevisionChunk, uid
    c=query_case; ids=c.ids
    parent_id=uid()
    with c.database.transaction() as db:
        leaf=db.get(Chunk,c.evidence_id[1:])
        db.add(Chunk(id=parent_id,document_version_id=ids['v1'],content_revision_id=ids['c1'],
             ordinal=1,role='parent',text=c.source,retrieval_text=c.source,source_spans=leaf.source_spans))
        db.flush();db.add(RevisionChunk(revision_id=ids['r1'],chunk_id=parent_id)); db.flush()
        scope=bind_source_scope(db,QueryScope(user_id=ids['alice'],revisions={ids['kb']:ids['r1']},permission_epochs={ids['kb']:0}),[ids['doc']])
        assert set(scope.allowed_chunk_ids)=={parent_id,c.evidence_id[1:]}


def test_document_scope_filters_before_graph_path_embedding(query_case, monkeypatch, tmp_path):
    from workbench.tests.test_specialized import artifact
    from workbench.graph.specialized import project
    from workbench.domain.contracts import QueryScope, RetrievalConfig, fingerprint
    from workbench.domain.scope import bind_source_scope
    from workbench.storage.schema import RevisionKnowledge, IndexRevision
    import workbench.retrieval.specialized as adapter
    c=query_case; ids=c.ids; cid=c.evidence_id[1:]
    a=artifact()
    first=a.propositions[0].model_copy(update={'source_ids':[cid], 'bindings':[b.model_copy(update={'chunk_id':cid}) for b in a.propositions[0].bindings]})
    outside=a.propositions[1].model_copy(update={'text':'OUTSIDE_DOCUMENT_SECRET'})
    extra=first.model_copy(update={'id':'p2','text':'INSIDE_DOCUMENT_DETAIL'})
    a=a.model_copy(update={'propositions':[first,outside,extra], 'facts':[], 'relations':[]})
    projection=project(a)
    with c.database.transaction() as db:
        db.add(RevisionKnowledge(revision_id=ids['r1'],payload=a.model_dump(),payload_hash=fingerprint(a.model_dump())))
        db.get(IndexRevision,ids['r1']).manifest={'knowledge_hash':fingerprint(a.model_dump()),'projection_hash':fingerprint(projection),'knowledge_index_ids':['p0','p1','p2']}
        scope=bind_source_scope(db,QueryScope(user_id=ids['alice'],revisions={ids['kb']:ids['r1']},permission_epochs={ids['kb']:0}),[ids['doc']])
    class Store:
        def close(self): pass
    monkeypatch.setattr(adapter,'GraphStore',Store)
    monkeypatch.setattr(adapter,'load',lambda *args:projection)
    monkeypatch.setattr(adapter,'entrance_search',lambda *args,**kwargs:([{'record_id':p.id,'rank':1,'kind':'proposition','entrance':'dense'} for p in a.propositions],{}))
    fetched=[]
    def vectors(root,rid,kb,wanted):
        fetched.extend(wanted);return {pid:[1.,0.] for pid in wanted}
    monkeypatch.setattr(adapter,'fetch_vectors',vectors)
    sent=[]
    def embed(texts):
        sent.extend(texts);return [[1.,0.] for _ in texts]
    config=RetrievalConfig(profile='standard',graph_strategy='proposition_ppr_beam',selection_strategy='task_path_coverage')
    hits,trace=adapter.search(c.database,tmp_path,scope,'A B',config,[],[1.,0.],1,embed)
    assert sent and all('OUTSIDE_DOCUMENT_SECRET' not in text for text in sent)
    assert 'p1' not in fetched
    assert all(h.chunk_id==cid for h in hits)
    assert {r['record_id'] for r in trace[0]['entrances']}=={'p0','p2'}


def test_scoped_diagnostics_exclude_fact_with_outside_joint_premise():
    from workbench.agent.source_verifier import semantic_diagnostics
    from workbench.tests.test_specialized import artifact, ev
    f=artifact().facts[0].model_copy(update={'source_ids':['one','outside'],'value':'OUTSIDE_DOCUMENT_SECRET'})
    result=semantic_diagnostics([f],[ev('one')],allowed_source_ids=['one','two'])
    assert 'OUTSIDE_DOCUMENT_SECRET' not in json.dumps(result)
    # A real missing in-scope joint premise remains a diagnostic, not complete support.
    f=f.model_copy(update={'source_ids':['one','two'],'value':'scoped AND conclusion'})
    result=semantic_diagnostics([f],[ev('one')],allowed_source_ids=['one','two'])
    assert result['partial_structured_facts'][0]['missing_source_ids']==['two']
