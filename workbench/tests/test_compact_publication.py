"""Publication regression using synthetic HTTP/graph and real local Lance/SQLite."""
import json

import httpx
import pytest
from httpx._client import Client as HTTPClient
from sqlalchemy import select

from workbench.domain.contracts import fingerprint
from workbench.ingestion.extraction_v2 import SCHEMA
from workbench.ingestion.publication import build_config, run_build
from workbench.models.providers import Provider, ProviderConfig, ModelError
from workbench.storage.schema import IndexRevision, KnowledgeBase, ModelCall, RevisionKnowledge
from workbench.tests.test_indexing_speed import platform, build_env, new_build, assert_ready


def compact_transport(monkeypatch, requests, failure=None):
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if request.url.path.endswith('embeddings'):
            return httpx.Response(200,json={'data':[{'index':i,'embedding':[1,.5]} for i,_ in enumerate(body['input'])]})
        payload = json.loads(body['messages'][-1]['content'])
        propositions = []
        for block in payload['blocks']:
            entities, facts, relations = [], [], []
            if 'ACME-7' in block['text']:
                entities = [{'ref':{'block':block['id'],'quote':name},'type':kind}
                            for name,kind in [('ACME-7','product'),('E100','error')]]
                qualifiers = dict(unit='',polarity='positive',business_version='',conditions={},exceptions=[])
                facts = [dict(subject=0,predicate='definition',value='E100',**qualifiers)]
                relations = [dict(source=0,target=1,predicate='supports',**qualifiers)]
            propositions.append(dict(blocks=[block['id']],entities=entities,facts=facts,relations=relations))
        result = {'schema':SCHEMA,'propositions':propositions}
        if failure == 'empty': result['propositions'] = []
        if failure == 'source':
            for p in propositions:
                if p['entities']: p['entities'][0]['ref']['quote'] = 'invented'
        if failure == 'format':
            return httpx.Response(200,json={'choices':[{'message':{'content':'invalid json'}}]})
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(result)}}]})
    monkeypatch.setattr(httpx,'Client',lambda **kw: HTTPClient(transport=httpx.MockTransport(respond),**kw))


def test_v1_v2_cache_isolation_rebinding_and_complete_publication(platform,build_env,monkeypatch):
    rid, job, item, old_requests, _ = build_env
    db, settings = platform[1:3]
    run_build(db,settings,job,'lease')
    assert_ready(db,rid)
    monkeypatch.setenv('WORKBENCH_SPECIALIZED_PROTOCOL','compact_v2')
    monkeypatch.setenv('WORKBENCH_INDEX_POLICY','full')
    requests = []
    compact_transport(monkeypatch,requests)
    new, new_job = new_build(platform,item['version_id'])
    run_build(db,settings,new_job,'lease')
    manifest = assert_ready(db,new)
    assert any('messages' in r for r in requests), 'V1 response must not hit V2 cache'
    assert manifest['knowledge_counts']['facts'] > 0
    assert manifest['knowledge_counts']['relations'] > 0
    assert manifest['index_policy']['selected'] == manifest['index_policy']['total']
    count = len(requests)
    warm, warm_job = new_build(platform,item['version_id'])
    run_build(db,settings,warm_job,'lease')
    assert_ready(db,warm)
    assert len(requests) == count
    with db.transaction() as session:
        calls = session.scalars(select(ModelCall).where(ModelCall.revision_id == new,
                                      ModelCall.purpose == 'specialized_extraction_v2')).all()
        assert calls and all(c.details['validation']['status'] == 'source_validated_semantics_unreviewed' for c in calls)
        artifact = session.get(RevisionKnowledge,new)
        assert artifact.payload['facts'][0]['value'] == 'E100'
        assert session.get(KnowledgeBase,platform[3]).active_index_revision_id == warm


@pytest.mark.parametrize('failure', ['empty','source','format'])
def test_bad_compact_draft_publishes_source_only_with_visible_quality_warning(platform,build_env,monkeypatch,failure):
    rid, job, item, _, _ = build_env
    db, settings = platform[1:3]
    run_build(db,settings,job,'lease')
    assert_ready(db,rid)
    monkeypatch.setenv('WORKBENCH_SPECIALIZED_PROTOCOL','compact_v2')
    monkeypatch.setenv('WORKBENCH_INDEX_POLICY','full')
    requests = []
    compact_transport(monkeypatch,requests,failure)
    new, new_job = new_build(platform,item['version_id'])
    run_build(db,settings,new_job,'lease')
    with db.transaction() as session:
        revision = session.get(IndexRevision,new)
        assert revision.status == 'ready'
        assert revision.manifest['extraction_quality']['status']=='degraded'
        assert revision.manifest['extraction_quality']['fallback_chunks']
        assert session.get(KnowledgeBase,platform[3]).active_index_revision_id == new
        artifact=session.get(RevisionKnowledge,new).payload
        assert artifact['propositions'] and not artifact['facts'] and not artifact['entities']
        assert session.get(RevisionKnowledge,rid).payload['facts']  # Prior result is retained.
        calls = session.scalars(select(ModelCall).where(ModelCall.revision_id == new,
                                      ModelCall.purpose == 'specialized_extraction_v2')).all()
        assert any(c.details['validation']['status'] == 'source_only_fallback' for c in calls)
    before=len(requests)
    warm,warm_job=new_build(platform,item['version_id'])
    run_build(db,settings,warm_job,'lease')
    assert assert_ready(db,warm)['extraction_quality']['status']=='degraded'
    assert len(requests)==before


def test_unknown_outcome_blocks_repeat_with_cache_disabled(platform,build_env,monkeypatch):
    rid, _, _, _, _ = build_env
    db = platform[1]
    with db.transaction() as session:
        row = session.get(IndexRevision,rid)
        config = row.manifest['config']
        config['build']['cache'] = False
        row.manifest = {**row.manifest,'config':config}
    attempts = []
    def timeout(request):
        attempts.append(request)
        raise httpx.ReadTimeout('synthetic',request=request)
    monkeypatch.setattr(httpx,'Client',lambda **kw: HTTPClient(transport=httpx.MockTransport(timeout),**kw))
    provider = Provider(ProviderConfig.from_env('extraction'),db,revision_id=rid)
    messages = [{'role':'user','content':'synthetic private input'}]
    with pytest.raises(ModelError,match='response_unknown'): provider.chat(messages)
    with pytest.raises(ModelError,match='prior_request_outcome_unknown'): provider.chat(messages)
    assert len(attempts) == 1
