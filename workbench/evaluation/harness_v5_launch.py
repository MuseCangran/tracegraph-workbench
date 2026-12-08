"""One fixed development regression with real agent-v1; default is zero-model preflight."""
import argparse
import json
from pathlib import Path
from workbench.evaluation import pilot
from workbench.evaluation.files import identity, read_rows, sha
from workbench.evaluation.harness_v4_launch import (
    DIAGNOSTICS, active_tasks, service_sources_current, ensure_harness_runtime,
)
from workbench.evaluation.benchmark import agent_config_for, assert_engine_identity, assert_agent_trace, assert_input_scope


def configure_agent_plan(plan):
    if len(plan['execution_order'])!=20:
        raise ValueError('fixed20_required')
    from workbench.domain.budgets import DEFAULT_POLICY
    return {**plan,'verification_protocol':'verification-v3.2','scoring_protocol':'harness-eval-v4',
        'context_proxy_tokens':12000,'budget_policy':'usability-v1','engine':'agent-v1',
        'agent_config':agent_config_for('agent-v1','standard','usability-v1',24,600),
        'question_http_attempt_limit':24,'total_question_http_attempt_limit':480,
        'question_deadline_seconds':600,'judge_per_case':40,'judge_http_attempt_limit':800,
        'judge_input_bytes':196608,'wait_seconds':960,'request_policy':DEFAULT_POLICY,
        'comparison_policy':'Historical baselines only: engine, verification and data protocol changed; not a single-factor comparison.'}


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
        assert_input_scope(rows[0]['source_run'],{**plan,'document_ids':plan.get('provided_document_ids',{}).get(item['dataset'],{}).get(item['case_id'],[])})
        assert_engine_identity(rows[0]['source_run'],plan)
        assert_agent_trace(rows[0]['source_run'],rows[0]['raw_retrieval'])
        library=plan['libraries'][item['dataset']]
        if rows[0]['scope']['revisions']!={library['kb_id']:library['revision_id']}:raise ValueError('completed_revision_invalid')
        if position<5 and not pilot.diagnostic_check(rows,'verification-v3.2')['passed']:raise ValueError('completed_v3_integrity_invalid')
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


from workbench.evaluation.harness_v4_launch import classify_batch_failure


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--user-id')
    args=parser.parse_args(argv)
    from scripts.check_specialized_environment import main as check_environment
    check_environment()
    root=pilot.ROOT
    args.dataset=root/'.local-tmp/rag-evaluation-small100-20261113'
    args.output=root/'.local-tmp/eval20-agent-v5'
    baseline=root/'.local-tmp/eval20-harness-v4'
    revisions=json.loads((root/'.local-tmp/quality-recovery-20261115/revision-map.json').read_text())
    plan=pilot.prepare_rerun(args.dataset,baseline,revisions,'agent-v5',DIAGNOSTICS)
    plan=configure_agent_plan(plan)
    from workbench.evaluation.source_identity import build_source_manifest,provided_document_ids
    from workbench.domain.contracts import fingerprint
    metadata=build_source_manifest(args.dataset,plan['libraries'])
    plan['source_manifest_id']=fingerprint(metadata)
    plan['source_metadata_policy']='source-identity-v1: immutable overlay, all 122 sources, zero model calls or index rebuilds'
    plan['provided_document_ids']={}
    for kind,library in plan['libraries'].items():
        _,cases,corpus=pilot.load_dataset(args.dataset/kind)
        selected={item['case_id'] for item in plan['execution_order'] if item['dataset']==kind}
        plan['provided_document_ids'][kind]={case['case_id']:provided_document_ids(case,corpus,library) for case in cases if case['case_id'] in selected}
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
        'engine':plan['engine'],'agent_config':plan['agent_config'],
        'source_manifest_id':plan['source_manifest_id'],'provided_document_ids':plan['provided_document_ids'],
        'protocols':['verification-v3.2','harness-eval-v4'],
        'execute_behavior':'Install immutable all-source metadata overlay (zero models), reuse frozen revisions. Under lock, wait for idle; controlled project restart only if source stale. No index builds.'},ensure_ascii=False,indent=2))


if __name__=='__main__':main()
