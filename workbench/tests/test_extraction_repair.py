"""Opt-in bounded repair contracts; synthetic responses only."""
import copy
import json
import pytest
from workbench.domain.knowledge import Ontology
from workbench.domain.contracts import fingerprint
from workbench.ingestion.extraction_v2 import SCHEMA, ExtractionError, extract
from workbench.ingestion.specialized import configuration
from workbench.tests.test_extraction_protocol import compact_fixture, DraftProvider

def test_local_repair_retains_good_items_and_rechecks_all_dependencies():
    payload, value = compact_fixture()
    value['propositions'].append(copy.deepcopy(value['propositions'][0]))
    original = copy.deepcopy(value['propositions'][1])
    value['propositions'][1]['facts'][0]['subject'] = 7
    provider = DraftProvider(value, {'schema':SCHEMA,'repairs':[{'index':1,'proposition':original}]})
    result = extract(provider,payload,Ontology(),repairs=1)
    assert len(result.propositions) == 2
    repair = json.loads(provider.calls[1][0][-1]['content'])
    assert [x['index'] for x in repair['items']] == [1]
    assert repair['blocks'] == payload['blocks']
    assert len(provider.calls) == 2
    assert result.propositions[0] == result.propositions[1]


@pytest.mark.parametrize('kind', ['drop_fact','drop_item','extra_item','wrong_block','still_bad'])
def test_repair_cannot_mark_omission_or_invalid_items_complete(kind):
    payload, value = compact_fixture()
    original = copy.deepcopy(value['propositions'][0])
    value['propositions'][0]['facts'][0]['subject'] = 7
    repair = {'schema':SCHEMA,'repairs':[{'index':0,'proposition':original}]}
    if kind == 'drop_fact': original['facts'] = []
    if kind == 'drop_item': repair['repairs'] = []
    if kind == 'extra_item': repair['repairs'].append({'index':1,'proposition':original})
    if kind == 'wrong_block': original['blocks'] = ['b1']
    if kind == 'still_bad': original['facts'][0]['subject'] = 7
    provider = DraftProvider(value,repair)
    with pytest.raises(ExtractionError): extract(provider,payload,Ontology(),repairs=1)
    assert len(provider.calls) == 2
    assert provider.validations[-1]['status'] == 'invalid'


def test_missing_coverage_and_unmapped_items_never_trigger_local_repair():
    payload, value = compact_fixture()
    value['propositions'][0]['facts'][0]['predicate'] = 'new-semantic-predicate'
    provider = DraftProvider(value)
    with pytest.raises(ExtractionError,match='mapping_error'):
        extract(provider,payload,Ontology(),repairs=1)
    assert len(provider.calls) == 1
    payload['blocks'].append(dict(id='b1',text='不能遗漏。'))
    provider = DraftProvider(value)
    with pytest.raises(ExtractionError,match='coverage_error'):
        extract(provider,payload,Ontology(),repairs=1)
    assert len(provider.calls) == 1


def test_repair_policy_is_independently_versioned(monkeypatch):
    monkeypatch.setenv('WORKBENCH_SPECIALIZED_PROTOCOL','compact_v2')
    monkeypatch.setenv('WORKBENCH_SPECIALIZED_LOCAL_REPAIRS','0')
    original = configuration()
    monkeypatch.setenv('WORKBENCH_SPECIALIZED_LOCAL_REPAIRS','1')
    assert configuration()['repair_prompt_hash']
    assert fingerprint(original) != fingerprint(configuration())
    monkeypatch.setenv('WORKBENCH_SPECIALIZED_LOCAL_REPAIRS','2')
    with pytest.raises(ValueError,match='invalid_extraction_local_repairs'): configuration()
    monkeypatch.setenv('WORKBENCH_SPECIALIZED_LOCAL_REPAIRS','1')
    monkeypatch.setenv('WORKBENCH_SPECIALIZED_PROTOCOL','legacy_v1')
    with pytest.raises(ValueError,match='invalid_extraction_local_repairs'): configuration()


def test_repair_cannot_drop_a_nested_condition_even_when_other_conditions_remain():
    payload, value = compact_fixture()
    original = copy.deepcopy(value['propositions'][0])
    value['propositions'][0]['facts'][0]['conditions']['另一个限定'] = '3.2'
    original['facts'][0]['conditions']['另一个限定'] = '3.2'
    value['propositions'][0]['facts'][0]['subject'] = 7
    del original['facts'][0]['conditions']['另一个限定']
    provider = DraftProvider(value, {'schema':SCHEMA,'repairs':[{'index':0,'proposition':original}]})
    with pytest.raises(ExtractionError,match='repair_incomplete'):
        extract(provider,payload,Ontology(),repairs=1)
    assert provider.validations[-1]['effective_items'] == 0
