from pathlib import Path
import pytest
from workbench.evaluation.pilot import diagnostic_check,rerun_commands


def test_tool_error_cannot_pass_first_five_gate():
    row={'case_id':'case','run_id':'run','status':'tool_error','usage':{'calls':[]},
         'source_run':{'verification':{},'context_bundle':{}},'raw_retrieval':{}}
    result=diagnostic_check([row],'verification-v3.1')
    assert result['passed'] is False


def test_fixed_five_then_fifteen_with_24_600_12000():
    from workbench.evaluation.benchmark import config_for
    # Existing configuration is the baseline, and policy is explicitly requested.
    import inspect
    kwargs={'budget_policy':'usability-v1'} if 'budget_policy' in inspect.signature(config_for).parameters else {}
    config=config_for('Specialized',**kwargs)
    assert (config['context_tokens'],config['max_model_calls'],config['deadline_seconds'])==(12000,24,600)
    assert config['graph_strategy']=='proposition_ppr_beam'
    assert config['verify'] and config['source_verification']


def test_refused_schema_failures_stop_and_cannot_pass_diagnostics():
    from workbench.evaluation.harness_v4_launch import classify_batch_failure
    row={'case_id':'c','status':'refused','source_run':{'stop_reason':'verification_format_error',
         'verification':{'protocol':'verification-v3.1','error':'verification_format_error'}},'usage':{'calls':[]}}
    assert classify_batch_failure(row,[row])['stop']
    assert not diagnostic_check([row],'verification-v3.1')['passed']


def test_v4_stop_persists_blocked_progress(tmp_path,monkeypatch):
    from workbench.evaluation.pilot import run_rerun_cases
    plan={'budget_policy':'usability-v1','execution_order':[{'dataset':'x','case_id':'c'}],
          'diagnostic_case_ids':['c'],'libraries':{'x':{'kb_id':'k','revision_id':'r'}}}
    def failed(*args):raise ValueError('frozen_configuration_changed')
    with pytest.raises(ValueError,match='frozen_configuration_changed'):
        run_rerun_cases(plan,tmp_path,tmp_path,failed,{},frozen_guard=failed)
    import json
    progress=json.loads((tmp_path/'progress.json').read_text())
    assert progress['status']=='blocked' and progress['blocked_reason']=='frozen_configuration_changed'
