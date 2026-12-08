"""Atomic SQL admission for every actual HTTP attempt, including retries/batches."""
import os
from sqlalchemy import func, select
from workbench.storage.schema import ModelCall, QueryRun, IndexRevision, Job
from workbench.models.providers import ModelError

FINAL_PURPOSES={'answer_stream','answer_structure','answer','verification','answer_repair','model_fact_alignment','model_self_facts'}


def reserve_attempt(db, run_id, revision_id, call, build_token=None, ingestion_token=None, run_token=None):
    if run_id:
        run=db.scalar(select(QueryRun).where(QueryRun.id==run_id).with_for_update())
        if run_token is not None and (not run or run.lease_token != run_token):
            raise ModelError('lease_lost')
        if not run or run.cancel_requested or run.status!='running':
            raise ModelError('run_not_active')
        duplicate=db.scalar(select(ModelCall).where(ModelCall.run_id==run_id,
            ModelCall.request_hash==call.request_hash, ModelCall.purpose==call.purpose,
            ModelCall.status.in_(['started','response_unknown'])))
        if duplicate: raise ModelError('prior_request_outcome_unknown')
        config=run.config.get('agent_config') or run.config['retrieval']
        maximum=config.get('max_model_calls',6)
        spent=db.scalar(select(func.count()).select_from(ModelCall).where(ModelCall.run_id==run_id))
        reservation=run.config.get('finalization_reservation')
        if reservation is None and (not run.config.get('stream_answer') or run.config['retrieval'].get('budget_policy')) and config.get('profile','legacy')!='legacy':
            reservation=finalization_reservation(run.config['retrieval'])
            if run.config.get('stream_answer'):
                reservation.pop('answer',None);reservation.update(answer_stream=1,answer_structure=1)
        policy=run.config['retrieval'].get('budget_policy')=='usability-v1'
        operation=call.details.get('operation_id') or call.purpose+':'+call.request_hash
        consumed=list(run.config.get('consumed_operations',[]))
        reserve=0
        if reservation is not None:
            reservation=dict(reservation)
            if reservation.get(call.purpose,0) and (not policy or operation not in consumed):
                reservation[call.purpose]-=1
            reserve=sum(reservation.values())
        elif call.purpose not in FINAL_PURPOSES and (config.get('profile','legacy')!='legacy' or run.config.get('stream_answer')):
            reserve=1+int(run.config['retrieval'].get('verify',False))+int(run.config.get('stream_answer',False))
        if spent+1+reserve>maximum:
            raise ModelError('model_call_budget_exceeded')
        if reservation is not None:
            run.config={**run.config,'finalization_reservation':reservation,
                        **({'consumed_operations':list(dict.fromkeys([*consumed,operation]))} if policy else {})}
    elif revision_id:
        revision=db.get(IndexRevision, revision_id)
        job=db.scalar(select(Job).where(Job.id==revision.job_id).with_for_update())
        if not job or job.status!='running' or job.cancel_requested or (
                build_token is not None and job.lease_token != build_token):
            raise ModelError('build_not_active')
        maximum=int(os.getenv('WORKBENCH_BUILD_MAX_MODEL_CALLS','0'))
        if maximum < 0: raise ModelError('invalid_build_model_budget')
        revisions=select(IndexRevision.id).where(IndexRevision.job_id==job.id)
        spent=db.scalar(select(func.count()).select_from(ModelCall).where(ModelCall.revision_id.in_(revisions)))
        if maximum and spent>=maximum: raise ModelError('build_model_budget_exceeded')
        if revision.manifest.get('config',{}).get('build',{}).get('cache'):
            duplicate=db.scalar(select(ModelCall.id).where(ModelCall.revision_id.in_(revisions),
                ModelCall.request_hash==call.request_hash,
                ModelCall.config_fingerprint==call.config_fingerprint,
                ModelCall.purpose==call.purpose,
                ModelCall.status.in_(['started','response_unknown'])).limit(1))
            if duplicate: raise ModelError('prior_request_outcome_unknown')
    elif call.ingestion_job_id:
        job=db.scalar(select(Job).where(Job.id==call.ingestion_job_id).with_for_update())
        if (not job or job.status!='running' or job.cancel_requested
                or not ingestion_token or job.lease_token != ingestion_token):
            raise ModelError('ingestion_not_active')
        maximum=int(os.getenv('WORKBENCH_INGESTION_MAX_MODEL_CALLS','4'))
        if maximum < 1: raise ModelError('invalid_ingestion_model_budget')
        spent=db.scalar(select(func.count()).select_from(ModelCall).where(ModelCall.ingestion_job_id==job.id))
        duplicate=db.scalar(select(ModelCall.id).where(ModelCall.ingestion_job_id==job.id,
            ModelCall.request_hash==call.request_hash, ModelCall.purpose==call.purpose,
            ModelCall.config_fingerprint==call.config_fingerprint,
            ModelCall.status.in_(['started','response_unknown'])).limit(1))
        if duplicate: raise ModelError('prior_request_outcome_unknown')
        if spent>=maximum: raise ModelError('ingestion_model_budget_exceeded')
    db.add(call)
    db.flush()


def reserve_finalization(database, run_id, token):
    """Reserve generation + structure + optional verification under the run row lock."""
    from workbench.agent.runs import require_run
    with database.transaction() as db:
        db.scalar(select(QueryRun).where(QueryRun.id==run_id).with_for_update())
        run=require_run(db,run_id,token)
        if 'finalization_reservation' in run.config: return
        config=run.config.get('agent_config') or run.config['retrieval']
        if run.config['retrieval'].get('budget_policy')=='usability-v1':
            reservation=finalization_reservation(run.config['retrieval'])
            reservation.pop('answer',None)
            reservation.update(answer_stream=1,answer_structure=1)
        else:
            reservation={'answer_stream':1,'answer_structure':1,'verification':int(run.config['retrieval'].get('verify',False))}
        used=db.scalar(select(func.count()).select_from(ModelCall).where(ModelCall.run_id==run_id))
        if used+sum(reservation.values())>config.get('max_model_calls',6):
            raise ModelError('finalization_budget_exceeded')
        run.config={**run.config,'finalization_reservation':reservation}


def finalization_reservation(config):
    verify=bool(config.get('verify'))
    return {'answer':1,'verification':(8 if config.get('budget_policy')=='usability-v1' and config.get('profile')!='fast' else 2) if verify else 0,'answer_repair':int(verify),'rerank':int(bool(config.get('rerank')))}



def has_finalization_room(db, run, search_model_calls):
    """Check the committed model ledger while leaving the current finish reserve intact."""
    config = run.config.get('agent_config') or run.config['retrieval']
    reserve = run.config.get('finalization_reservation')
    if reserve is None:
        reserve = finalization_reservation(run.config['retrieval'])
        if run.config.get('stream_answer'):
            reserve.pop('answer', None)
            reserve.update(answer_stream=1, answer_structure=1)
    spent = db.scalar(select(func.count()).select_from(ModelCall).where(ModelCall.run_id == run.id))
    return spent + sum(reserve.values()) + search_model_calls <= config['max_model_calls']
