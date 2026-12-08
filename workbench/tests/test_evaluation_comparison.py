import math
import pytest


def test_refusal_with_explicitly_empty_claims_is_inapplicable_only_for_new_protocol():
    from workbench.evaluation.comparison import metric_applicability
    row={'status':'refused','source_run':{'verification':{'final_claims':[]}}}
    assert metric_applicability(row,'faithfulness','ragas-quality-v3')=='no_factual_claims'
    assert metric_applicability(row,'faithfulness','ragas-saved-context-v2-receipt-replay') is None
    assert metric_applicability({'status':'refused'},'faithfulness','ragas-quality-v3') is None


def test_comparison_keeps_failures_and_does_not_pair_different_protocols():
    from workbench.evaluation.comparison import compare_batches
    rows=[{'dataset_id':'d','case_id':str(i),'user_input':'q'+str(i),'reference':'a','status':'answered'} for i in range(20)]
    def scores(protocol):
        return [{**r,'protocol_hash':protocol,'metrics':{'faithfulness':{'state':'scored','value':.5}}} for r in rows]
    old=scores('old');new=scores('new')
    new[0]['metrics']['faithfulness']={'state':'failed','value':None}
    new[1]['metrics']['faithfulness']={'state':'scored','value':float('nan')}
    result=compare_batches(rows,rows,old,new)
    assert len(result['cases'])==20
    m=result['metrics']['faithfulness']
    assert m['new']['valid']==18 and m['new']['failed']==2
    assert m['paired_count']==0 and m['paired_delta'] is None
    assert m['old']['mean']==.5
    with pytest.raises(ValueError,match='fixed_case_set'):
        compare_batches(rows,rows[:-1],old,new)


def test_pair_requires_unchanged_question_reference_and_finite_score():
    from workbench.evaluation.comparison import compare_batches
    row={'dataset_id':'d','case_id':'c','user_input':'q','reference':'yes','status':'answered'}
    a={**row,'protocol_hash':'same','metrics':{'factual_correctness':{'state':'scored','value':.25}}}
    b={**a,'metrics':{'factual_correctness':{'state':'scored','value':.75}}}
    result=compare_batches([row],[row],[a],[b])
    assert result['metrics']['factual_correctness']['paired_delta']==.5
    with pytest.raises(ValueError,match='question_or_reference_changed'):
        compare_batches([row],[{**row,'reference':'no'}],[a],[b])
