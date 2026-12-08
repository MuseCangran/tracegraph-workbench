"""Read recorded capabilities; this endpoint never probes a model."""
from datetime import timedelta
from sqlalchemy import select
from workbench.models.providers import ProviderConfig,ModelError
from workbench.storage.schema import RuntimeHeartbeat,IndexRevision,Membership,KnowledgeBase,ModelCall,QueryRun,utcnow
from workbench.workers.routing import QUEUES, CONCURRENCY


def snapshot(db,user_id):
    from workbench.runtime.admission import _utc
    now=utcnow();models={}
    for kind in ['chat','extraction','embedding','rerank','vision']:
        config=None
        status='configured_unverified'
        try:config=ProviderConfig.from_env(kind);config.validate_ready();configured=True
        except ModelError as exc:configured=False;status=exc.code
        # Evidence only from this user's existing calls, never infer reachability from config.
        call=db.scalar(select(ModelCall).join(QueryRun,ModelCall.run_id==QueryRun.id).where(
            QueryRun.user_id==user_id,ModelCall.config_fingerprint==config.key,
            ModelCall.status=='received').order_by(ModelCall.created_at.desc()).limit(1)) if configured else None
        models[kind]={'configured':configured,'status':status,'probed':'recorded_success' if call else 'not_run',
            'recorded_at':call.created_at.isoformat() if call else None,'fresh_probe':False}
    heartbeats=db.scalars(select(RuntimeHeartbeat)).all()
    workers=[{'name':h.name,'seen_at':h.seen_at.isoformat(),'fresh':_utc(h.seen_at)>now-timedelta(seconds=90)} for h in heartbeats]
    queues = {role: {'queue': queue, 'concurrency': CONCURRENCY[role],
        'status': 'recorded_fresh' if any(h['fresh'] and h['name'].startswith(f'worker:{role}:') for h in workers) else 'not_observed'}
        for role, queue in QUEUES.items()}
    rows=db.execute(select(KnowledgeBase,IndexRevision).join(Membership,Membership.kb_id==KnowledgeBase.id).outerjoin(
        IndexRevision,IndexRevision.id==KnowledgeBase.active_index_revision_id).where(Membership.user_id==user_id)).all()
    return {'models':models,'workers':workers,'queues':queues,'worker_status':queues['query']['status'],
        'dependencies':{'database':{'status':'connected'},'redis':{'status':'not_probed'},'neo4j':{'status':'not_probed'}},
        'knowledge':[{'kb_id':kb.id,'revision_id':rev.id if rev else None,'status':rev.status if rev else 'unpublished',
            'capabilities':rev.manifest.get('capabilities',[]) if rev else []} for kb,rev in rows],
        'real_model_validation':'not_run_by_diagnostics'}
