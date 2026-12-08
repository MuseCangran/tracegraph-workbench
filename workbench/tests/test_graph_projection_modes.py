"""Projection boundaries and scoped caches with synthetic graph transport."""
import pytest
from workbench.graph.projection_cache import ProjectionCache
from workbench.graph.specialized import load_local
from workbench.domain.contracts import fingerprint

def projection():return {'nodes':[{'id':'a','kind':'entity','name':'A'}],'edges':[]}

def test_cache_validates_hash_and_scope_and_returns_isolated_copies():
    cache=ProjectionCache(max_entries=2);calls=[]
    def load():calls.append(1);return projection()
    first=cache.get(('u','epoch0','r1'),fingerprint(projection()),load)
    first.nodes.clear()
    second=cache.get(('u','epoch0','r1'),fingerprint(projection()),load)
    assert len(second.nodes)==1 and second.cache_status=='hit' and len(calls)==1
    cache.get(('u','epoch1','r1'),fingerprint(projection()),load)
    cache.get(('u','epoch1','r2'),fingerprint(projection()),load)
    assert len(calls)==3
    with pytest.raises(ValueError,match='projection_hash_mismatch'):
        cache.get(('u','epoch0','r1'),'bad',load)

class Star:
    def __init__(self,n):self.n=n;self.returned=0
    def query(self,query,**params):
        if 'properties(r)' not in query:return [{'id':'root','kind':'entity','name':'Root'}]
        rows=[{'node':{'id':str(i),'kind':'entity','name':str(i)},'edge':{'id':str(i),'source':'root','target':str(i),'kind':'RELATION'}} for i in range(min(self.n,params['limit']))]
        self.returned+=len(rows);return rows

def test_local_graph_is_bounded_and_explicitly_truncated():
    store=Star(100000)
    result=load_local(store,'kb','r',['root'],max_nodes=8,max_edges=10)
    assert len(result['nodes'])<=8 and len(result['edges'])<=10
    assert result['truncated'] and store.returned<=11
    assert result['mode']=='local_seeded'

def test_empty_seeds_do_not_fall_back_to_full_graph():
    class Never:
        def query(self,*a,**k):pytest.fail('no full scan allowed')
    result=load_local(Never(),'kb','r',[],max_nodes=8,max_edges=10)
    assert result['nodes']==[] and result['fallback']=='no_valid_seeds'

from workbench.tests.test_media_contracts import media_platform

@pytest.mark.parametrize('mode',['full_cached','local_seeded'])
def test_current_adapter_cache_preserves_results_and_rechecks_revocation(media_platform,monkeypatch,tmp_path,mode):
    from workbench.tests.test_specialized import artifact
    from workbench.graph.specialized import project
    from workbench.domain.contracts import QueryScope,RetrievalConfig
    from workbench.domain.scope import ScopeError
    from workbench.storage.schema import RevisionKnowledge,IndexRevision,KnowledgeBase
    import workbench.retrieval.specialized as adapter
    database,_,ids,*_=media_platform;a=artifact();p=project(a);calls=[]
    with database.transaction() as db:
        db.add(RevisionKnowledge(revision_id=ids['r1'],payload=a.model_dump(),payload_hash=fingerprint(a.model_dump())))
        db.get(IndexRevision,ids['r1']).manifest={'knowledge_hash':fingerprint(a.model_dump()),'projection_hash':fingerprint(p)}
    class Store:
        def close(self):pass
    monkeypatch.setattr(adapter,'GraphStore',Store)
    monkeypatch.setattr(adapter,'load',lambda *args:(calls.append(1) or p))
    monkeypatch.setattr(adapter,'load_local',lambda *args:(calls.append(1) or {**p,'mode':'local_seeded','truncated':False}))
    scope=QueryScope(user_id=ids['alice'],revisions={ids['kb']:ids['r1']},permission_epochs={ids['kb']:0})
    config=RetrievalConfig(mode='bm25',graph_strategy='og_domain',selection_strategy='og_budgeted',projection_mode=mode)
    cold,trace=adapter.search(database,tmp_path,scope,'A',config,[],None,1)
    hot,trace=adapter.search(database,tmp_path,scope,'A',config,[],None,1)
    assert cold==hot and len(calls)==1 and trace[0]['projection']['cache_status']=='hit'
    assert cold
    with database.transaction() as db:db.get(KnowledgeBase,ids['kb']).permission_epoch=1
    with pytest.raises(ScopeError):adapter.search(database,tmp_path,scope,'A',config,[],None,1)
    assert len(calls)==1

def test_candidate_vector_backfill_is_scoped_and_exact(tmp_path):
    from types import SimpleNamespace
    from workbench.retrieval.knowledge_index import build,fetch_vectors,search
    from workbench.retrieval.lance import LanceStore
    from workbench.tests.test_specialized import artifact
    store=LanceStore(tmp_path);rid='1'*32;kb='2'*32
    embed=SimpleNamespace(config=SimpleNamespace(dimensions=2),embed=lambda rows:[[1.,0.] for _ in rows])
    build(store,rid,kb,artifact(),embed)
    raw,vectors=search(tmp_path,rid,kb,'A',None,10,include_vectors=False)
    assert vectors=={}
    assert set(fetch_vectors(tmp_path,rid,kb,['p0']))=={'p0'}
    assert fetch_vectors(tmp_path,rid,'3'*32,['p0'])=={}
