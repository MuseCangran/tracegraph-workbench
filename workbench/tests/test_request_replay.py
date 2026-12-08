"""Exact checkpoints must supersede lossy persisted evidence, never a later draft."""
import json
from types import SimpleNamespace as NS
import pytest
from workbench.evaluation.harness_replay import replay_saved_sample
from workbench.tests.test_specialized import ev
from workbench.retrieval.group_selector import select_groups


def fixture():
    evidence = ev('a', 'Original condition; except DR.', graph_paths=[{
        'evidence_groups': [{'id':'g','items':['fact'], 'alternatives':[['Ea','Eb'],['Ea','Ec']]}]}])
    context = select_groups([evidence], [], 6000, 'task_path_coverage').model_dump()
    draft = {'status':'answered','claims':[{'text':'condition','citations':['Ea']}],'missing':[]}
    state = {'evidence':[evidence.model_dump()], 'context':context, 'draft':draft,
             'answer_parse':{'source_indexes':[2],'item_errors':[]}, 'round':1}
    row = {'case_id':'synthetic','user_input':'condition?', 'source_run':{'context_bundle':context},
           'raw_retrieval':{'evidence':[evidence.model_copy(update={'graph_paths':[]}).model_dump()]}}
    frozen = {'facts':[], 'calls':[], 'request_replay':{'schema':'request-replay-v1',
        'status':'available','run_id':'r','checkpoint_id':'before-verify','source_kind':'checkpoint',
        'state':state,'question':'condition?','diagnostics':{},'received_requests':[]}}
    return row, frozen


def test_checkpoint_structure_survives_export():
    row, frozen = fixture()
    result = replay_saved_sample(row, frozen)
    assert result.get('checkpoint_id') == 'before-verify'
    assert result['exact_state']['evidence'][0]['graph_paths'] == frozen['request_replay']['state']['evidence'][0]['graph_paths']
    assert result['exact_state']['answer_parse']['source_indexes'] == [2]


def test_missing_checkpoint_is_unavailable_not_empty():
    row, frozen = fixture()
    frozen['request_replay'] = {'schema':'request-replay-v1','status':'unavailable','reason':'missing_pre_verify_checkpoint'}
    result = replay_saved_sample(row, frozen)
    assert result.get('exact_request_status') == 'unavailable'
    assert not result['v3_proposed_inputs']


def test_source_export_missing_structure_is_invalid_fixture():
    from workbench.evaluation.request_replay import rebuild_verification_request
    _,frozen=fixture();value=frozen['request_replay']
    value['state']['evidence'][0].pop('graph_paths')
    assert rebuild_verification_request(value,{})['status']=='invalid_fixture'


def test_rebuild_uses_received_wire_before_checkpoint_for_historical_report():
    from workbench.evaluation.request_replay import rebuild_verification_request
    _,frozen=fixture();value=frozen['request_replay']
    actual={'model':'old','messages':[{'role':'user','content':'original request'}],'max_tokens':4096}
    value['received_requests']=[{'purpose':'verification','received':True,'request':actual}]
    result=rebuild_verification_request(value,{'historical':True})
    assert result.get('body')==actual
    assert result['source_kind']=='model_call_request'


def test_capacity_scan_reuses_identical_token_counts(monkeypatch):
    from workbench.ingestion.chunking import ChunkingConfig
    from workbench.domain.knowledge import EvidenceGroup
    calls=[]
    def count(self,text):calls.append(text);return len(text)
    monkeypatch.setattr(ChunkingConfig,'count',count)
    evidence=[ev('a','source a'),ev('b','source b')]
    groups=[EvidenceGroup(id=str(i),items=[str(i)],alternatives=[['Ea']]) for i in range(8)]
    select_groups(evidence,groups,6000,'task_path_coverage')
    assert len(calls)==len(set(calls))

from workbench.tests.test_query_workflow_contract import query_case
from workbench.tests.test_media_contracts import media_platform


def test_export_reads_full_checkpoint_without_mutating_database(query_case):
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.checkpoint.base import empty_checkpoint
    from workbench.evaluation.request_replay import export_replay_input
    c=query_case;c.create();_,frozen=fixture();state=frozen['request_replay']['state']
    store=InMemorySaver();checkpoint=empty_checkpoint()
    checkpoint['channel_values']={**state,'branch:to:verify':None}
    cfg={'configurable':{'thread_id':c.run_id,'checkpoint_ns':''}}
    checkpoint['channel_versions']={k:1 for k in checkpoint['channel_values']}
    store.put(cfg,checkpoint,{'source':'loop','step':0,'parents':{}},checkpoint['channel_versions'])
    exported=export_replay_input(c.database,store,c.run_id)
    assert exported['state']['evidence']==state['evidence']
    assert exported['checkpoint_id']==checkpoint['id']
    assert c.snapshot().run.status=='queued'
    missing=export_replay_input(c.database,InMemorySaver(),c.run_id)
    assert missing['status']=='unavailable' and missing['state'] is None


def test_replay_preflight_rejection_is_not_within_limits(monkeypatch):
    from workbench.evaluation.request_replay import replay_fixture,digest
    import workbench.agent.verification_payload as payloads
    _,frozen=fixture();value=frozen['request_replay']
    value['source_hashes']={e['evidence_id']:digest(e) for e in value['state']['evidence']}
    value['candidate_diagnostics_inputs']={'facts':[],'families':{},'kinds':{}}
    monkeypatch.setattr(payloads,'preflight_evidence_payload',lambda *a,**k:{'allowed':False})
    result=replay_fixture(value)
    assert all(s['status']=='preflight_rejected' for s in result['scans'])
    assert all({v['purpose'] for v in s['stages']}=={'answer','answer_stream','answer_structure','answer_repair'} for s in result['scans'])
    assert result['new_model_calls']==0


def test_export_preserves_source_conditions_named_thinking():
    from workbench.evaluation.request_replay import _public
    assert _public({'conditions':{'thinking':'enabled','reasoning':'required'}})=={'conditions':{'thinking':'enabled','reasoning':'required'}}
    assert _public({'headers':{'authorization':'secret'},'reasoning_content':'hidden'})=={}


def test_selection_cache_rejects_other_fixture():
    from workbench.evaluation.request_replay import replay_fixture,digest
    _,frozen=fixture();value=frozen['request_replay']
    value['source_hashes']={e['evidence_id']:digest(e) for e in value['state']['evidence']}
    value['candidate_diagnostics_inputs']={'facts':[],'families':{},'kinds':{}}
    with pytest.raises(ValueError,match='cache_fixture'):
        replay_fixture(value,selection_cache={'fixture_hash':'other'})


def test_replay_cache_rerenders_identical_context_and_requests():
    from workbench.evaluation.request_replay import replay_fixture,digest
    _,frozen=fixture();value=frozen['request_replay']
    value['source_hashes']={e['evidence_id']:digest(e) for e in value['state']['evidence']}
    value['candidate_diagnostics_inputs']={'facts':[],'families':{},'kinds':{}}
    first=replay_fixture(value);second=replay_fixture(value,selection_cache=first)
    for a,b in zip(first['scans'],second['scans']):
        assert a['rendered_context_hash']==b['rendered_context_hash']
        assert a['stages']==b['stages'] and a['batches']==b['batches']
