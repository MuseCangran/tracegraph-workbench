import pytest
from workbench.domain.contracts import RetrievalConfig, AgentConfig
from workbench.agent.budget import finalization_reservation


def test_standard_capacity_is_explicit():
    cfg=RetrievalConfig(budget_policy='usability-v1',profile='standard')
    assert (cfg.context_tokens,cfg.max_model_calls,cfg.max_tool_calls,cfg.max_rounds,cfg.deadline_seconds)==(12000,24,16,4,600)
    agent=AgentConfig(budget_policy='usability-v1',profile='standard')
    assert (agent.max_actions,agent.max_search_rounds)==(12,4)


@pytest.mark.parametrize('profile,expected',[
    ('fast',(6000,8,8,2,180)),('deep',(20000,32,24,6,900))])
def test_fast_deep_and_override_ceilings(profile,expected):
    cfg=RetrievalConfig(budget_policy='usability-v1',profile=profile)
    assert (cfg.context_tokens,cfg.max_model_calls,cfg.max_tool_calls,cfg.max_rounds,cfg.deadline_seconds)==expected
    with pytest.raises(ValueError):RetrievalConfig(budget_policy='usability-v1',profile=profile,context_tokens=32001)
    with pytest.raises(ValueError):RetrievalConfig(budget_policy='usability-v1',profile='standard',max_model_calls=25)


def test_old_run_policy_is_not_reinterpreted():
    cfg=RetrievalConfig(profile='standard')
    assert (cfg.context_tokens,cfg.max_model_calls,cfg.deadline_seconds)==(6000,14,180)
    assert AgentConfig().max_actions==8


def test_finalization_reserves_all_shards_and_stream_structure():
    cfg={'budget_policy':'usability-v1','profile':'standard','verify':True,'rerank':True}
    assert sum(finalization_reservation(cfg).values())==11


def test_stage_output_and_reasoning_are_distinct():
    from workbench.domain.budgets import purpose_limits
    assert purpose_limits({},'answer')['max_output_tokens']==4096
    for purpose in ['verification','answer_structure']:
        limits=purpose_limits({},purpose)
        assert limits['max_output_tokens']==8192
        assert limits['thinking_budget'] is None
        assert limits['thinking_availability']=='unenforced'
    assert purpose_limits({'profile':'deep'},'answer')['max_output_tokens']==8192
