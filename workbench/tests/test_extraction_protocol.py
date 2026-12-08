"""Synthetic source/protocol contracts; no real model or service calls."""
import json
from types import SimpleNamespace as NS

from workbench.domain.knowledge import Ontology
from workbench.ingestion.specialized import configuration, extraction_payload


def test_input_once_preserves_table_heading_and_cross_sentence_context():
    text = '| 型号 | 限制 |\n|---|---|\n| A | 10 ms |\n仅当版本 3.2；不得用于灾备。例外另见下一句。'
    blocks = {'table': NS(text=text, kind='table', heading_path=['完整标题', '限制'])}
    chunk = NS(source_spans=[{'block_id':'table', 'start':0, 'end':len(text)}],
               retrieval_text='[标题路径] 完整标题 > 限制\n'+text)
    payload = extraction_payload(chunk, blocks, Ontology(), configuration())
    assert 'retrieval_context' not in payload
    assert payload['blocks'][0]['text'] == text
    assert payload['blocks'][0]['heading_path'] == ['完整标题', '限制']
    old = {k:v for k,v in payload.items() if k != 'input_version'}
    old['retrieval_context'] = chunk.retrieval_text
    assert len(json.dumps(payload, ensure_ascii=False).encode()) < len(json.dumps(old, ensure_ascii=False).encode())
    assert chunk.retrieval_text.endswith(text)


def test_identical_text_at_distinct_locations_is_not_removed():
    blocks = {k:NS(text='不得开启。', kind='paragraph', heading_path=[]) for k in ['x','y']}
    chunk = NS(source_spans=[{'block_id':k,'start':0,'end':5} for k in blocks])
    payload = extraction_payload(chunk, blocks, Ontology(), configuration())
    assert [b['id'] for b in payload['blocks']] == ['b0','b1']
    assert len(payload['blocks']) == 2

import copy
import pytest
from workbench.domain.contracts import fingerprint
from workbench.ingestion.extraction_v2 import (
    SCHEMA, ExtractionError, SourceRef, extract, resolve_ref, PROMPT as V2_PROMPT,
)
from workbench.ingestion.specialized import materialize, PROMPT


def compact_fixture():
    text = '版本 3.2 的 ACME-7 仅当双机开启，不得超过 10 ms；例外是灾备。'
    payload = {'blocks':[{'id':'b0','text':text,'kind':'paragraph','heading_path':['限制']}]}
    qualifiers = dict(unit='ms', polarity='negative', business_version='3.2',
                      conditions={'模式':'双机开启'}, exceptions=['灾备'])
    item = dict(blocks=['b0'], entities=[{'ref':{'block':'b0','quote':'ACME-7'},'type':'product'}],
                facts=[dict(subject=0,predicate='limit',value='10',**qualifiers)],relations=[])
    return payload, {'schema':SCHEMA,'propositions':[item]}


class DraftProvider:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.validations = []
    def chat(self, messages, purpose, json_mode):
        self.calls.append((messages,purpose))
        value = self.responses.pop(0)
        return value if isinstance(value,str) else json.dumps(value,ensure_ascii=False)
    def record_validation(self, metadata):
        self.validations.append(metadata)


def test_compact_materializes_source_and_qualifiers_with_stable_ids():
    payload, value = compact_fixture()
    provider = DraftProvider(value)
    draft = extract(provider, payload, Ontology())
    text = payload['blocks'][0]['text']
    assert draft.propositions[0].text == text
    assert draft.propositions[0].quotes == [text]
    block = NS(id='block',text=text)
    parent = NS(id='parent',text=text, source_spans=[dict(block_id='block',start=0,end=len(text))])
    leaf = NS(id='leaf',document_version_id='v',content_revision_id='c',source_spans=parent.source_spans)
    artifact = materialize(draft,parent,[leaf],{'block':block},'document',Ontology(),'hash')
    again = materialize(draft,parent,[leaf],{'block':block},'document',Ontology(),'hash')
    assert artifact == again
    assert artifact.facts[0].polarity == 'negative'
    assert artifact.facts[0].unit == 'ms'
    assert artifact.facts[0].business_version == '3.2'
    assert artifact.facts[0].conditions == {'模式':'双机开启'}
    assert artifact.facts[0].exceptions == ['灾备']
    assert artifact.propositions[0].bindings[0].quote == text
    moved = materialize(draft,NS(**{**vars(parent),'id':'new-parent'}),
                        [NS(**{**vars(leaf),'id':'new-leaf','document_version_id':'v2'})],
                        {'block':block},'document',Ontology(),'hash2')
    assert moved.entities[0].id != artifact.entities[0].id
    assert moved.propositions[0].bindings[0].document_version_id == 'v2'
    assert provider.validations[-1]['status'] == 'source_validated_semantics_unreviewed'
    assert provider.validations[-1]['effective_items'] is None


def test_reference_duplicate_text_requires_unique_context_not_first_match():
    blocks = {'b0':{'text':'A 启用。A 禁用。'}, 'b1':{'text':'A 禁用。'}}
    with pytest.raises(ExtractionError, match='source_error'):
        resolve_ref(SourceRef(block='b0',quote='A'),blocks,['b0'])
    assert resolve_ref(SourceRef(block='b0',quote='A',context='A 禁用。'),blocks,['b0']) == ('A',5,6)
    assert resolve_ref(SourceRef(block='b1',quote='A'),blocks,['b1']) == ('A',0,1)
    with pytest.raises(ExtractionError):
        resolve_ref(SourceRef(block='b1',quote='A'),blocks,['b0'])
    with pytest.raises(ExtractionError):
        resolve_ref(SourceRef(block='b0',quote='A',context='A 启用。A 禁用。'),blocks,['b0'])
    with pytest.raises(ExtractionError):
        resolve_ref(SourceRef(block='b0',quote='AA'),{'b0':{'text':'AAA'}},['b0'])


@pytest.mark.parametrize('field,bad', [('polarity','positive'),('unit',''),('business_version',''),('conditions',{}),('exceptions',[])])
def test_qualifier_omission_is_failure(field,bad):
    payload, value = compact_fixture()
    value['propositions'][0]['facts'][0][field] = bad
    with pytest.raises(ExtractionError,match='semantic_error'):
        extract(DraftProvider(value),payload,Ontology())


@pytest.mark.parametrize('mutation,category', [
    ('malformed','format_error'),('empty','format_error'),('coverage','coverage_error'),
    ('entity','source_error'),('index','item_error'),('unknown','mapping_error'),('rewrite','semantic_error')])
def test_failure_categories_no_silent_drop(mutation,category):
    payload, value = compact_fixture()
    item = value['propositions'][0]
    if mutation == 'malformed': value = 'not JSON'
    if mutation == 'empty': value['propositions'] = []
    if mutation == 'coverage': payload['blocks'].append(dict(id='b1',text='其他必要条件。'))
    if mutation == 'entity': item['entities'][0]['ref']['quote'] = 'made up'
    if mutation == 'index': item['facts'][0]['subject'] = 9
    if mutation == 'unknown': item['facts'][0]['predicate'] = 'unknown-predicate'
    if mutation == 'rewrite': item['text'] = 'ACME-7 的限制为 10。'
    provider = DraftProvider(value)
    with pytest.raises(ExtractionError,match=category):
        extract(provider,payload,Ontology())
    assert len(provider.calls) == 1
    assert provider.validations[-1]['effective_items'] == 0








def test_protocol_schema_prompt_and_cache_keys_are_isolated(monkeypatch):
    monkeypatch.setenv('WORKBENCH_SPECIALIZED_PROTOCOL','legacy_v1')
    monkeypatch.setenv('WORKBENCH_SPECIALIZED_LOCAL_REPAIRS','0')
    old = configuration()
    monkeypatch.setenv('WORKBENCH_SPECIALIZED_PROTOCOL','compact_v2')
    new = configuration()
    assert old['prompt_hash'] == fingerprint(PROMPT)
    assert new['prompt_hash'] == fingerprint(V2_PROMPT)
    assert old['draft_schema'] != new['draft_schema']
    assert fingerprint(old) != fingerprint(new)
    with pytest.raises(ExtractionError,match='format_error'):
        extract(DraftProvider({'propositions':[]}),compact_fixture()[0],Ontology())


def test_relation_qualifiers_survive_graph_and_negative_is_not_positive_path():
    from workbench.graph.specialized import project
    from workbench.graph.algorithms import flow_paths
    from workbench.tests.test_specialized import artifact
    a = artifact()
    negative = a.relations[0].model_copy(update={'polarity':'negative','unit':'ms','exceptions':['DR']})
    a = a.model_copy(update={'relations':[negative]})
    graph = project(a)
    edge = next(e for e in graph['edges'] if e['kind'] == 'RELATION')
    assert edge['polarity'] == 'negative' and edge['unit'] == 'ms'
    assert json.loads(edge['exceptions_json']) == ['DR']
    assert not flow_paths(graph, {'A','B'})[0]


def test_protocol_switch_does_not_accidentally_enable_separate_provider(monkeypatch):
    import os
    from workbench.models.providers import ProviderConfig
    for key in list(os.environ):
        if key.startswith('WORKBENCH_EXTRACTION_'): monkeypatch.delenv(key)
    monkeypatch.setenv('WORKBENCH_CHAT_MODEL','shared-chat-model')
    monkeypatch.setenv('WORKBENCH_CHAT_BASE_URL','http://synthetic.invalid/v1')
    monkeypatch.setenv('WORKBENCH_SPECIALIZED_PROTOCOL','compact_v2')
    monkeypatch.setenv('WORKBENCH_SPECIALIZED_LOCAL_REPAIRS','1')
    assert ProviderConfig.from_env('extraction').model == 'shared-chat-model'


def test_workload_examples_restore_full_semantic_contract():
    from workbench.evaluation.extraction_workload import fixture
    for count in (1,4,8):
        b1,a1,a2,legacy,compact = fixture(count)
        draft = extract(DraftProvider(compact),a2,Ontology())
        assert draft.model_dump() == legacy
        assert len(draft.propositions) == count
        assert 'retrieval_context' in b1 and 'retrieval_context' not in a1


def test_resolved_entity_binding_keeps_selected_occurrence_across_leaf_boundary():
    text = 'ACME 正常。ACME 异常。'
    payload = {'blocks':[{'id':'b0','text':text}]}
    value = {'schema':SCHEMA,'propositions':[{'blocks':['b0'],
             'entities':[{'ref':{'block':'b0','quote':'ACME','context':'ACME 异常。'},'type':'product'}],
             'facts':[],'relations':[]}]}
    draft = extract(DraftProvider(value),payload,Ontology())
    parent = NS(id='p',text=text,source_spans=[dict(block_id='b',start=0,end=len(text))])
    leaves = [NS(id=str(i),document_version_id='v',content_revision_id='c',
                 source_spans=[dict(block_id='b',start=a,end=b)]) for i,(a,b) in enumerate([(0,10),(10,len(text))])]
    artifact = materialize(draft,parent,leaves,{'b':NS(id='b',text=text)},'d',Ontology(),'h')
    bindings = artifact.entities[0].name_bindings
    assert ''.join(b.quote for b in bindings) == 'ACME'
    assert min(b.start for b in bindings) == text.rfind('ACME')
    assert [b.chunk_id for b in bindings] == ['0','1']
    assert artifact.propositions[0].source_ids == ['0','1']
