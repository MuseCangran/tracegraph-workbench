import copy
from workbench.domain.contracts import fingerprint
from workbench.agent.claim_review import claim_hash
from workbench.evaluation.scoring_view import build_scoring_view
from workbench.evaluation.reference_alignment import alignment_record, alignment_prompt


def sample():
    claims=[{'text':'The source lacks detail.','citations':['E1']},{'text':'Feature is not supported.','citations':['E1']}]
    binding={'run_id':'run','context_hash':fingerprint(''),'revisions':{}}
    return {'user_input':'Is feature supported?','reference':'No','response':'raw with gaps',
        'run_id':'run','source_run':{'verification':{'protocol':'verification-v3','binding':binding,'binding_hash':fingerprint(binding),
        'final_claims':claims,'final_claim_reviews':[{'claim_hash':claim_hash(c),'support':'supported','kind':k}
             for c,k in zip(claims,['evidence_gap','domain_fact'])]}}}


def test_gap_inside_claims_excluded_and_original_unchanged():
    row=sample();before=copy.deepcopy(row);view=build_scoring_view(row)
    assert view['factual_response']=='Feature is not supported.'
    assert row==before and view['original_sample_hash'] and view['view_hash']
    prompt=alignment_prompt(view)
    assert 'Is feature supported?' in prompt and 'No' in prompt
    assert 'source lacks detail' not in prompt and 'raw with gaps' not in prompt


def test_old_or_changed_claim_cannot_get_v3_classification():
    row=sample();row['source_run']['verification']['protocol']='verification-v2'
    assert build_scoring_view(row)['availability']=='kind_unavailable'
    row=sample();row['source_run']['verification']['final_claims'][1]['text']='changed'
    assert build_scoring_view(row)['claims']==[]


def test_categorical_alignment_never_assigns_partial_half_score():
    value={'reference_applicability':'applicable','matches':'partial','core_coverage':'partial','reason':'one component'}
    record=alignment_record(value)
    assert record['state']=='assessed' and record['value'] is None and record['kind']=='categorical'
    value['reference_applicability']='mismatched'
    assert alignment_record(value)['state']=='skipped'


def test_categorical_valid_denominator_counts_assessments_without_numeric_average():
    from workbench.evaluation.ragas_runner import summarize
    from workbench.evaluation.comparison import _summary
    record=alignment_record({'reference_applicability':'applicable','matches':'partial','core_coverage':'partial','reason':'one component'})
    rows=[{'status':'partial','expected_status':'answered','metrics':{'reference_alignment':record}}]
    summary=summarize(rows)['metrics']['reference_alignment']
    assert summary['valid']==1 and summary['mean'] is None
    paired_summary=_summary([record])
    assert paired_summary['valid']==1 and paired_summary['mean'] is None


def test_v32_scoring_view_retains_only_bound_supported_domain_claims():
    row=sample();row['source_run']['verification']['protocol']='verification-v3.2'
    view=build_scoring_view(row)
    assert view['availability']=='available'
    assert view['factual_response']=='Feature is not supported.'
