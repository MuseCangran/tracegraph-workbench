from workbench.tests.test_specialized import ev
from workbench.retrieval.group_selector import select_groups
from workbench.evaluation.harness_replay import replay_saved_sample


def test_replay_uses_original_candidates_and_never_old_verdict_as_v3(monkeypatch):
    import socket
    monkeypatch.setattr(socket,'socket',lambda *a,**k:(_ for _ in ()).throw(AssertionError('network forbidden')))
    evidence=ev('a','answer')
    context=select_groups([evidence],[],100,'task_path_coverage',budget_unit='utf8_bytes').model_dump()
    row={'case_id':'synthetic','user_input':'question','raw_retrieval':{'evidence':[evidence.model_dump()]},
         'source_run':{'context_bundle':context,'verification':{'protocol':'verification-v2'}},'gold_evidence':[]}
    frozen={'calls':[{'purpose':'answer','response':{'choices':[{'message':{'content':'{"status":"answered","claims":[{"text":"valid","citations":["Ea"]},{"text":"bad","citations":[]}],"missing":[]}'}}]}}],'facts':[]}
    result=replay_saved_sample(row,frozen)
    assert result['parser'][0]['valid_claims']==1
    assert result['v3_authorized'] is False
    assert result['new_context']['evidence_ids']==['Ea']
