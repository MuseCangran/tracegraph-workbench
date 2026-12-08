import json
import pytest
from workbench.agent.answer_parser import parse_answer_items


def raw(items, **kwargs):
    return json.dumps({'status':'answered','claims':items,'missing':[],**kwargs})


def test_empty_citation_item_keeps_other_valid_claim():
    result=parse_answer_items(raw([{'text':'valid','citations':['E1']},{'text':'bad','citations':[]}]),{'E1'})
    assert [c.text for c in result.answer.claims]==['valid']
    assert result.source_indexes==[0]
    assert result.item_errors[0]['index']==1


@pytest.mark.parametrize('bad',[None,5,{'text':None,'citations':['E1']},{'text':'bad','citations':['E1','foreign']},{'text':'bad','citations':[1]},{'text':'x'*4001,'citations':['E1']}])
def test_foreign_id_drops_whole_affected_claim(bad):
    result=parse_answer_items(raw([bad,{'text':'valid','citations':['E1']}]),{'E1'})
    assert result.source_indexes==[1]
    assert result.answer.claims[0].citations==['E1']


@pytest.mark.parametrize('changes',[{'status':'bogus'},{'status':'refused'},{'claims':[None]*31},{'missing':['x']*13}])
def test_envelope_errors_do_not_become_partial(changes):
    with pytest.raises(ValueError):parse_answer_items(raw([{'text':'ok','citations':['E1']}],**changes),{'E1'})


def test_repair_envelope_and_all_invalid():
    value=raw([{'text':'bad','citations':[]}])
    result=parse_answer_items(json.dumps({'answer':json.loads(value),'issues':{}}),{'E1'},repair_envelope=True)
    assert result.answer.status=='refused' and result.answer.claims==[]
