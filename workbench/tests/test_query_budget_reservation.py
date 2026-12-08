import pytest
from workbench.agent.budget import reserve_attempt
from workbench.models.providers import ModelError
from workbench.storage.schema import QueryRun,ModelCall,uid
from workbench.tests.test_agent_streaming import tool_context
from workbench.tests.test_media_contracts import media_platform


def test_retrieval_cannot_spend_repair_or_rerank_allowance(tool_context):
    with tool_context.database.transaction() as db:
        run=db.get(QueryRun,tool_context.run_id)
        run.config={**run.config,'stream_answer':False,'retrieval':{**run.config['retrieval'],'profile':'standard','verify':True,'rerank':True,'max_model_calls':14}}
    def call(purpose):
        with tool_context.database.transaction() as db:
            reserve_attempt(db,tool_context.run_id,None,ModelCall(id=uid(),run_id=tool_context.run_id,purpose=purpose,config_fingerprint='test',request_hash=uid(),status='received',details={}))
    for _ in range(9):call('embedding')
    with pytest.raises(ModelError,match='model_call_budget_exceeded'):call('embedding')
    for purpose in ['rerank','answer','verification','answer_repair','verification']:call(purpose)
    with pytest.raises(ModelError,match='model_call_budget_exceeded'):call('answer')


def test_known_rerank_failure_retains_fusion_order():
    from types import SimpleNamespace as NS
    from workbench.agent.context import QueryContext
    from workbench.tests.test_specialized import ev
    def failed(*args):raise ModelError('rerank_batch_mismatch')
    provider=NS(config=NS(max_input_bytes=24000),rerank=failed)
    run=NS(spec=NS(config=NS(rerank=True,verify=True)),room_for=lambda n:True,provider=lambda role:provider,emit=lambda *a:None)
    evidence=[ev('a'),ev('b')]
    assert QueryContext(run,None).rerank('query',evidence)==evidence


def test_unknown_rerank_outcome_is_not_retried_or_hidden():
    from types import SimpleNamespace as NS
    from workbench.agent.context import QueryContext
    from workbench.tests.test_specialized import ev
    def failed(*args):raise ModelError('model_timeout_response_unknown')
    provider=NS(config=NS(max_input_bytes=24000),rerank=failed)
    run=NS(spec=NS(config=NS(rerank=True,verify=True)),room_for=lambda n:True,provider=lambda role:provider,emit=lambda *a:None)
    with pytest.raises(ModelError,match='response_unknown'):QueryContext(run,None).rerank('query',[ev('a')])


def test_retry_preserves_future_operation_slots(tool_context):
    with tool_context.database.transaction() as db:
        run=db.get(QueryRun,tool_context.run_id)
        run.config={**run.config,'retrieval':{**run.config['retrieval'],'budget_policy':'usability-v1','profile':'standard','max_model_calls':3},
                    'finalization_reservation':{'verification':2}}
    def attempt(op,status='connection_failed'):
        with tool_context.database.transaction() as db:
            reserve_attempt(db,tool_context.run_id,None,ModelCall(id=uid(),run_id=tool_context.run_id,purpose='verification',config_fingerprint='test',request_hash=uid(),status=status,details={'operation_id':op}))
    attempt('shard-1')
    attempt('shard-1')
    with pytest.raises(ModelError,match='model_call_budget_exceeded'):attempt('shard-1')
    attempt('shard-2','received')
