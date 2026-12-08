"""Fixed V4 launcher: read-only preflight unless --execute is explicit."""
import argparse
import json
import os
from pathlib import Path
import time
from workbench.evaluation import pilot
from workbench.evaluation.files import identity,read_rows,sha

DIAGNOSTICS=['mhr-1506fbc5cf76b0a884155896','telequad-1b3006d1-6434-4aa4-a924-bb7f467a361b',
             'mhr-1df254bb0167a29660a26441','mhr-437b0f99ba67b233bad094bd',
             'telequad-2442883a-7561-4a70-a99e-2aa2f2445678']


def completed_batch(output,plan):
    from workbench.evaluation.ragas_runner import validate_samples
    if len(plan['execution_order'])!=20:raise ValueError('fixed20_required')
    for position,item in enumerate(plan['execution_order']):
        folder=output/'cases'/item['dataset']/sha(item['case_id'])[:32]
        answer=folder/'answers/samples.jsonl';score=folder/'scores/scores.jsonl'
        if not answer.exists() or not score.exists():return False
        rows=read_rows(answer);scores=read_rows(score)
        if len(rows)!=1 or len(scores)!=1 or rows[0].get('case_id')!=item['case_id'] or scores[0].get('case_id')!=item['case_id']:
            raise ValueError('completed_case_set_invalid')
        if rows[0].get('schema')!='ragas-run-v1':raise ValueError('completed_sample_invalid')
        validate_samples(rows)
        library=plan['libraries'][item['dataset']]
        if rows[0]['scope']['revisions']!={library['kb_id']:library['revision_id']}:raise ValueError('completed_revision_invalid')
        if position<5 and not pilot.diagnostic_check(rows,'verification-v3.1')['passed']:raise ValueError('completed_v3_integrity_invalid')
        if position>=5:
            from workbench.evaluation.benchmark import assert_run_integrity
            assert_run_integrity(rows[0]['source_run'])
            pilot.assert_provider_health(rows[0])
            if classify_batch_failure(rows[0],[])['stop']:raise ValueError('completed_shared_failure_requires_review')
        if set(scores[0].get('metrics',{}))!={'faithfulness','reference_alignment','context_precision','context_recall'}:
            raise ValueError('completed_metric_set_invalid')
        manifest=json.loads((folder/'scores/manifest.json').read_text())
        if (scores[0].get('sample_hash')!=identity(rows[0]) or scores[0].get('protocol_hash')!=manifest['protocol_hash']
                or manifest['samples_sha256']!=sha(answer.read_bytes())
                or manifest.get('protocol',{}).get('version')!='harness-eval-v4'):
            raise ValueError('completed_score_provenance_invalid')
    return True


def active_tasks(database):
    from sqlalchemy import select,func,text
    from workbench.storage.schema import Job,QueryRun,RagasTask
    from workbench.agent.runs import TERMINAL as QUERY_TERMINAL
    from workbench.tasks.ragas import TERMINAL as RAGAS_TERMINAL
    terminals={Job:{'succeeded','failed','cancelled'},
               QueryRun:QUERY_TERMINAL, RagasTask:RAGAS_TERMINAL}
    with database.transaction() as db:
        db.execute(text('SET TRANSACTION READ ONLY'))
        return {model.__name__:db.scalar(select(func.count()).select_from(model).where(model.status.not_in(done)))
                for model,done in terminals.items()}


def service_sources_current(root):
    """Read verified owned process birth times; never signal anything here."""
    from workbench.service_control import ServiceController
    controller=ServiceController(root);records=controller.load();states=controller.status()
    if any(states.get(name)!='running' for name in ('api','worker-query','dispatch')):return False
    newest=max(p.stat().st_mtime for directory in ['workbench','scripts'] for p in (root/directory).rglob('*.py'))
    boot=next(int(line.split()[1]) for line in Path('/proc/stat').read_text().splitlines() if line.startswith('btime '))
    ticks=os.sysconf('SC_CLK_TCK')
    return all(boot+int(records[name]['starttime'])/ticks>newest for name in ('api','worker-query','dispatch'))


def ensure_harness_runtime(database):
    """Only invoked after explicit --execute, under the batch lock."""
    while any(active_tasks(database).values()):
        print('本项目任务尚未空闲，等待后再核查；不取消或打断任务。',flush=True);time.sleep(5)
    if not service_sources_current(pilot.ROOT):
        # Controlled entry validates owned PID/starttime/token. No native database,
        # local model or unrelated service is started/rebuilt by this launcher.
        import subprocess
        subprocess.run(['bash','scripts/workbench.sh','restart'],cwd=pilot.ROOT,check=True)
        if not service_sources_current(pilot.ROOT):raise ValueError('services_have_not_loaded_frozen_source')


def classify_batch_failure(row: dict, receipts: list[dict]) -> dict:
    reason=row.get('stop_reason') or (row.get('source_run') or {}).get('stop_reason') or ((row.get('source_run') or {}).get('verification') or {}).get('error') or ''
    calls=(row.get('usage') or {}).get('calls',[])
    if any(c.get('status') in {'started','response_unknown'} for c in calls) or 'unknown' in reason:
        return {'kind':'unknown','stop':True,'reason':reason or 'unknown_model_receipt'}
    immediate=('input_limit','input_size','capacity_exceeded','scope_invalid','source_unavailable','source_outside_scope','hash_mismatch','permission','not_configured')
    if any(word in reason for word in immediate) or row.get('status')=='scope_invalid' or any(c.get('http_status') in {401,403,429} for c in calls):
        return {'kind':'shared','stop':True,'reason':reason or 'provider_authorization_or_rate_limit'}
    failure=any(part in reason for part in ('format','schema','invalid_response','unavailable','connection_failed','transport_error','deadline_exceeded'))
    if row.get('status')=='tool_error' or failure:
        previous=receipts[-1] if receipts else {}
        prior=previous.get('stop_reason') or (previous.get('source_run') or {}).get('stop_reason') or ''
        return {'kind':'shared','stop':bool(reason and reason==prior and (previous.get('status')=='tool_error' or any(part in prior for part in ('format','schema','invalid_response','unavailable','connection_failed','transport_error','deadline_exceeded')))),'reason':reason or 'tool_error'}
    return {'kind':'business','stop':False,'reason':reason or row.get('status','unavailable')}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--user-id')
    args=parser.parse_args(argv)
    from scripts.check_specialized_environment import main as check_environment
    check_environment()
    root=pilot.ROOT
    args.dataset=root/'.local-tmp/rag-evaluation-small100-20261113'
    args.output=root/'.local-tmp/eval20-harness-v4'
    baseline=root/'.local-tmp/eval20-quality-v2'
    revisions=json.loads((root/'.local-tmp/quality-recovery-20261115/revision-map.json').read_text())
    plan=pilot.prepare_rerun(args.dataset,baseline,revisions,'harness-v4',DIAGNOSTICS)
    plan.update(verification_protocol='verification-v3.1',scoring_protocol='harness-eval-v4',context_proxy_tokens=12000,budget_policy='usability-v1',engine='legacy',
        question_http_attempt_limit=24,total_question_http_attempt_limit=480,question_deadline_seconds=600,
        judge_per_case=40,judge_http_attempt_limit=800,judge_input_bytes=196608,wait_seconds=960)
    from workbench.domain.budgets import DEFAULT_POLICY
    plan['request_policy']=DEFAULT_POLICY
    if args.execute:
        pilot.execute_rerun(args,plan);return
    from workbench.configuration.service import ConfigService
    from workbench.storage.database import Database
    service=ConfigService();values,revision=service.startup_snapshot();values={**values,**service.locked}
    database=Database(values['WORKBENCH_DATABASE_URL'])
    try:
        pilot.verify_rerun_sources(database,plan,Path(values.get('WORKBENCH_ASSET_ROOT','workbench-data/enterprise/assets')).resolve())
        counts=active_tasks(database)
        from sqlalchemy import select
        from workbench.storage.schema import User
        from workbench.configuration.runtime import effective_key
        with database.transaction() as db:
            users=list(db.scalars(select(User).where(User.id.in_(service._json('admins.json',[])),User.disabled.is_(False))))
            if args.user_id:users=[u for u in users if u.id==args.user_id]
            if len(users)!=1:raise ValueError('select_one_existing_system_admin_with_--user-id')
            operator_id=users[0].id
        with service._lock():effective=effective_key(service,revision)
        frozen={'plan':plan,'config_revision':revision,'effective_key':effective,
                'source_fingerprint':pilot.source_fingerprint(),'operator_id':operator_id}
        if (args.output/'state.json').exists() and json.loads((args.output/'state.json').read_text())!=frozen:
            raise ValueError('resume_plan_config_source_or_operator_changed')
        pilot.validate_runtime(service)
    finally:database.engine.dispose()
    print(json.dumps({'mode':'preflight_only_zero_model_calls','documents':122,'cases':20,
        'execution_order':plan['execution_order'],'output':str(args.output),'baseline':str(baseline),
        'source_fingerprint':pilot.source_fingerprint(),'plan_fingerprint':identity(plan),'config_revision':revision,
        'operator_fingerprint':sha(operator_id),'active_tasks':counts,'services_current_source':service_sources_current(root),
        'budgets':{'answer_per_case':24,'answer_total':480,'seconds_per_case':600,'context_proxy_tokens':12000,'judge_per_case':40,'judge_total':800},
        'protocols':['verification-v3.1','harness-eval-v4'],
        'execute_behavior':'Reuse revisions. Under lock, wait for idle; controlled project restart only if source stale. No index builds.'},ensure_ascii=False,indent=2))


if __name__=='__main__':main()
