"""Plan or execute the agreed 122-document / 20-question remote-model pilot.

No GPU libraries, process signalling, service restarts or model-server launch.
Execution requires this project's running API/workers and applied private config.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from workbench.evaluation.benchmark import load_dataset
from workbench.evaluation.files import sha, identity, read_rows

ROOT = Path(__file__).resolve().parents[2]
COUNTS = (('telequad', 7), ('multihop', 7), ('techqa', 6))
SILICONFLOW_URL = 'https://api.siliconflow.cn/v1'
SILICONFLOW_FLASH = 'deepseek-ai/DeepSeek-V4.1-Flash'
PILOT_GENERATORS = {
    SILICONFLOW_URL: SILICONFLOW_FLASH,
    'https://ark.cn-beijing.volces.com/api/plan/v3': 'deepseek-v4-1-flash-261017',
}


def save(path, value):
    from workbench.configuration.service import _atomic
    _atomic(path, json.dumps(value, ensure_ascii=False, indent=2)+'\n')


def make_plan(root):
    datasets = []
    for kind, limit in COUNTS:
        path = root / kind
        manifest, cases, corpus = load_dataset(path)
        selected = sorted((c for c in cases if c['split']=='evaluation'), key=lambda c:c['case_id'])[:limit]
        if len(selected)!=limit:
            raise ValueError('insufficient_questions:'+kind)
        names = set()
        for doc in corpus:
            name = doc['upload_filename']
            if Path(name).name!=name or name in names:
                raise ValueError('unsafe_or_duplicate_document_name')
            names.add(name)
            if sha((path/'documents'/name).read_bytes()) != doc.get('upload_body_sha256',doc['body_sha256']):
                raise ValueError('document_hash_mismatch:'+name)
        datasets.append({'dataset':kind,'dataset_id':manifest['dataset_id'],
                         'manifest_sha256':sha((path/'manifest.json').read_bytes()),
                         'documents':len(corpus),'limit':limit,'case_ids':[c['case_id'] for c in selected]})
    if sum(d['documents'] for d in datasets)!=122:
        raise ValueError('expected_exactly_122_documents_do_not_silently_change_scope')
    return {'schema':'remote-pilot20-v1','datasets':datasets,'documents':122,'questions':20,
            'strategy':'Specialized','model':os.environ.get('WORKBENCH_CHAT_MODEL') or SILICONFLOW_FLASH,
            'answer_enable_thinking':True,'extraction_enable_thinking':False,'judge_enable_thinking':True,
            'question_http_attempt_limit':14,'total_question_http_attempt_limit':280,
            'judge_http_attempt_limit':800,'judge_output_tokens_per_call':4096,
            'question_deadline_seconds':300,'gpu':'disabled','selection':'sorted case_id, fixed 7/7/6; development pilot'}


def validate_runtime(service):
    from workbench.models.providers import ProviderConfig
    values, revision = service.startup_snapshot()
    values = {**values, **service.locked}
    snap = service.snapshot()
    if snap.get('apply_status')!='applied' or snap.get('effective_revision')!=revision:
        raise ValueError('apply_saved_config_first: '+str(snap.get('reload_command')))
    chat = ProviderConfig.from_env('chat', values)
    generator_model = PILOT_GENERATORS.get(chat.base_url)
    if generator_model is None:
        raise ValueError('pilot_generator_endpoint_unsupported:chat')
    for role in ('chat','extraction','embedding','rerank','vision'):
        config = chat if role == 'chat' else ProviderConfig.from_env(role, values)
        config.validate_ready()
        if role in ('embedding', 'rerank'):
            if config.base_url != SILICONFLOW_URL:
                raise ValueError('pilot_requires_siliconflow:'+role)
            continue
        if config.base_url != chat.base_url:
            raise ValueError('pilot_generator_configuration_mismatch:'+role)
        if role in ('chat','extraction') and (
            config.model != generator_model or config.enable_thinking != (role == 'chat')
        ):
            raise ValueError('pilot_thinking_configuration_mismatch:'+role)
    required={'WORKBENCH_SPECIALIZED':'true','WORKBENCH_INDEX_POLICY':'full',
              'WORKBENCH_BUILD_MAX_MODEL_CALLS':'600',
              'RAGAS_JUDGE_BASE_URL':chat.base_url,
              'RAGAS_JUDGE_MODEL':generator_model}
    profile=(values.get('WORKBENCH_BUILD_PROFILE'),values.get('WORKBENCH_COMMUNITY_REPORTS'))
    if (any(values.get(k)!=v for k,v in required.items()) or not values.get('RAGAS_JUDGE_API_KEY','').strip()
            or profile not in {('reference_full','on'),('budgeted_index','off')}):
        raise ValueError('pilot_build_or_judge_configuration_incomplete')
    return values, revision


def execution_plan(plan, smoke_one=False):
    if not smoke_one:
        return plan
    first=plan['datasets'][0]
    return {**plan,'schema':'remote-smoke1-v1','documents':first['documents'],'questions':1,
            'datasets':[{**first,'limit':1,'case_ids':first['case_ids'][:1]}],
            'total_question_http_attempt_limit':14,'judge_http_attempt_limit':40,
            'selection':'first sorted TeleQuAD case; complete TeleQuAD library; pipeline smoke only'}


def result_paths(output, smoke_one, attempt=1):
    if not smoke_one:
        if attempt != 1:raise ValueError('smoke_attempt_requires_smoke_one')
        return output,'summary'
    if not 1 <= attempt <= 10:raise ValueError('invalid_smoke_attempt')
    return (output/('smoke-one' if attempt==1 else f'smoke-one-attempt-{attempt}'),
            'smoke_summary' if attempt==1 else f'smoke_summary_{attempt}')


def recover_build(request, kb, current, reviewed_job_id):
    """Resume exactly one reviewed extraction failure, preserving run history."""
    old = current.get('build')
    if not old or not reviewed_job_id or old['job_id'] != reviewed_job_id:
        return
    job = request('GET', '/api/jobs/'+reviewed_job_id)
    if job['status'] != 'failed':
        return  # A lost response or repeated CLI invocation must not retry twice.
    reviewed_quality_codes={'graph_output_incomplete','graph_output_unparseable','graph_empty_entity',
        'graph_relationship_missing_entity','community_report_invalid','community_report_schema_invalid',
        'chat_output_truncated','chat_empty_output','chat_invalid_response','model_invalid_json'}
    if not (str(job.get('error_code', '')).startswith('extraction_')
            or job.get('error_code') in reviewed_quality_codes):
        raise ValueError('job_requires_review:'+reviewed_job_id+':'+str(job.get('error_code')))
    # A changed extraction protocol gets a new build/config snapshot; unchanged
    # configuration reuses the logical job and its durable model receipts.
    replacement = request('POST', f'/api/knowledge-bases/{kb}/indexes')
    if replacement['job_id'] == reviewed_job_id:
        retried = request('POST', '/api/jobs/'+reviewed_job_id+'/retry')
        replacement = {**replacement, 'status':retried['status']}
    current.setdefault('build_history', []).append(dict(old))
    current['build'] = replacement


def published_build(index, job_id):
    active = next((r for r in index['items'] if r['id'] == index['active_revision']), None)
    if not active or active['job_id'] != job_id or active['status'] != 'ready':
        raise ValueError('expected_index_not_published')
    return active['id']


def load_baseline_snapshot(path: Path) -> dict:
    """Read either saved layout in place; never synthesize state or rerun outputs."""
    original=json.loads((path/'state.json').read_text())
    plan=original['plan'];rows=[];scores=[]
    libraries=plan.get('libraries',{})
    datasets=original.get('datasets',{})
    for item in plan['datasets']:
        kind=item['dataset']
        if libraries:
            folders=sorted((path/'cases'/kind).glob('*/answers'))
        else:folders=[path/kind/'answers']
        saved=[]
        for folder in folders:
            current=read_rows(folder/'samples.jsonl') if (folder/'samples.jsonl').exists() else [json.loads(p.read_text()) for p in sorted((folder/'rows').glob('*.json'))]
            saved.extend(current)
            score_folder=folder.parent/'scores'
            scores.extend(read_rows(score_folder/'scores.jsonl') if (score_folder/'scores.jsonl').exists() else
                          [json.loads(p.read_text()) for p in sorted((score_folder/'rows').glob('*.json'))])
        if len(saved)!=len(item['case_ids']) or {r['case_id'] for r in saved}!=set(item['case_ids']):
            raise ValueError('baseline_fixed_case_set_incomplete:'+kind)
        if any(r['dataset_id']!=item['dataset_id'] for r in saved):raise ValueError('baseline_dataset_id_mismatch')
        from workbench.evaluation.ragas_runner import validate_samples
        for row in saved:
            if row.get('schema')=='ragas-run-v1':validate_samples([row])
        rows.extend(saved)
    if libraries and (set(libraries)!={i['dataset'] for i in plan['datasets']} or sum(len(l['sources']) for l in libraries.values())!=122):
        raise ValueError('baseline_source_inventory_mismatch')
    return {'state':original,'datasets':datasets,'libraries':libraries,'rows':rows,'scores':scores}


def baseline_rows(baseline, kind):
    snapshot=load_baseline_snapshot(baseline)
    dataset_id=next(i['dataset_id'] for i in snapshot['state']['plan']['datasets'] if i['dataset']==kind)
    return [r for r in snapshot['rows'] if r['dataset_id']==dataset_id]


def prepare_rerun(dataset, baseline, revisions, label, diagnostic_case_ids=None):
    import re
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}',label):raise ValueError('invalid_run_label')
    snapshot=load_baseline_snapshot(baseline)
    original=snapshot['state']
    current=make_plan(dataset)
    if current['datasets']!=original['plan']['datasets']:raise ValueError('baseline_dataset_changed')
    if set(revisions)!={k for k,_ in COUNTS} or any(not isinstance(r,str) or not r for r in revisions.values()):
        raise ValueError('explicit_revision_mapping_required_for_all_libraries')
    libraries={};selected=[];rows=[]
    for item in current['datasets']:
        kind=item['dataset'];previous=snapshot['datasets'].get(kind)
        _,cases,corpus=load_dataset(dataset/kind)
        by_id={c['case_id']:c for c in cases}
        saved=[r for r in snapshot['rows'] if r['dataset_id']==item['dataset_id']]
        saved_by_id={r['case_id']:r for r in saved}
        if len(saved_by_id)!=len(saved) or set(saved_by_id)!=set(item['case_ids']):
            raise ValueError('baseline_fixed_case_set_incomplete:'+kind)
        for cid in item['case_ids']:
            c=by_id[cid];old=saved_by_id[cid]
            if old['user_input']!=c['question'] or old['reference']!=c['reference_answer']:
                raise ValueError('baseline_question_or_reference_changed')
            if old.get('dataset_id')!=item['dataset_id']:raise ValueError('baseline_dataset_id_mismatch')
            rows.append(old)
            selected.append({'dataset':kind,'case_id':cid,'question':c['question']})
        if snapshot['libraries']:
            previous=snapshot['libraries'][kind]
            sources=previous['sources'];by_name={s['filename']:s for s in sources}
            if len(by_name)!=len(sources) or set(by_name)!={d['upload_filename'] for d in corpus}:
                raise ValueError('baseline_source_inventory_mismatch')
            if any(by_name[d['upload_filename']]['sha256']!=d.get('upload_body_sha256',d['body_sha256']) for d in corpus):
                raise ValueError('baseline_source_hash_changed')
            libraries[kind]={**previous,'revision_id':revisions[kind]}
        else:
            if set(previous['uploads'])!={d['upload_filename'] for d in corpus}:raise ValueError('baseline_source_inventory_mismatch')
            libraries[kind]={'kb_id':previous['kb_id'],'revision_id':revisions[kind],
                'sources':[{'filename':d['upload_filename'],'sha256':d.get('upload_body_sha256',d['body_sha256']),
                    'document_id':previous['uploads'][d['upload_filename']]['document_id'],
                    'version_id':previous['uploads'][d['upload_filename']]['version_id']} for d in corpus]}
    diagnostics=[]
    if diagnostic_case_ids is not None:
        if not diagnostic_case_ids or len(set(diagnostic_case_ids))!=len(diagnostic_case_ids):raise ValueError('diagnostic_ids_invalid')
        for cid in diagnostic_case_ids:
            matches=[x for x in selected if x['case_id']==cid]
            if len(matches)!=1:raise ValueError('diagnostic_case_missing_or_ambiguous')
            diagnostics.append(matches[0])
    else:
        # Historical three-case default retained only for older callers.
        for predicate in [lambda x:'F-TPICH' in x['question'],
                          lambda x:'parameters that the operator configures' in x['question'],
                          lambda x:'Starz' in x['question']]:
            matches=[x for x in selected if predicate(x)]
            if len(matches)!=1:raise ValueError('diagnostic_case_missing_or_ambiguous')
            diagnostics.append(matches[0])
    ordered=diagnostics+[x for x in selected if x not in diagnostics]
    return {**current,'schema':'quality-rerun20-v1','run_label':label,
        'baseline':str(baseline.resolve()),'baseline_state_sha256':sha((baseline/'state.json').read_bytes()),
        'baseline_answers_hash':identity(rows),'baseline_scores_hash':identity(snapshot['scores']),'libraries':libraries,
        'execution_order':[{'dataset':x['dataset'],'case_id':x['case_id']} for x in ordered],
        'diagnostic_case_ids':[x['case_id'] for x in diagnostics],
        'selection':f'same fixed 7/7/6; {len(diagnostics)} diagnostics first, then remaining {20-len(diagnostics)}',
        'reuse':'existing libraries and explicitly mapped published revisions; no uploads or builds'}


def rerun_commands(source, folder, kb, revision, case_id, scoring_protocol=None, budget_policy=None, *, engine="legacy", agent_profile="standard", source_manifest_id=None, document_ids=None):
    answers=folder/'answers';scores=folder/'scores'
    commands=[
        ('answers',[sys.executable,'-m','scripts.run_rag_benchmark','--dataset',str(source),
            '--output',str(answers),'--kb-id',kb,'--expected-revision',revision,'--case-id',case_id,
            '--strategy','Specialized','--split','evaluation','--limit','1','--model-budget','14',
            '--deadline-seconds','300','--wait-seconds','360','--batch-model-budget','14','--execute']+
            (['--resume'] if (answers/'batch.json').exists() else [])),
        ('scores',[sys.executable,'-m','scripts.evaluate_ragas','--samples',str(answers/'samples.jsonl'),
            '--output',str(scores),'--execute','--max-calls','40','--max-output-tokens','4096',
            '--timeout','300','--enable-thinking','true']+(['--protocol',scoring_protocol] if scoring_protocol else [])+(['--resume'] if (scores/'manifest.json').exists() else []))]

    if budget_policy:
        answers_command=commands[0][1]
        for flag,value in {'--model-budget':'24','--deadline-seconds':'600','--wait-seconds':'960','--batch-model-budget':'24'}.items():
            answers_command[answers_command.index(flag)+1]=value
        answers_command.extend(['--budget-policy',budget_policy])
        commands[1][1].extend(['--max-input-bytes','196608','--request-policy',budget_policy])
    commands[0][1].extend(['--engine',engine,'--agent-profile',agent_profile])
    if source_manifest_id:commands[0][1].extend(['--source-manifest-id',source_manifest_id])
    for document_id in sorted(document_ids or []):commands[0][1].extend(['--document-id',document_id])
    return commands


def validate_revision_inventory(library, actual):
    expected={(s['document_id'],s['version_id'],s['sha256']) for s in library['sources']}
    received={(s['document_id'],s['version_id'],s['sha256']) for s in actual}
    if (len(actual)!=len(expected) or received!=expected or
            any(s['kb_id']!=library['kb_id'] or s['deleted'] for s in actual)):
        raise ValueError('revision_source_inventory_mismatch')


def verify_rerun_sources(database, plan, asset_root):
    from sqlalchemy import select
    from workbench.storage.schema import Document,DocumentVersion,RevisionDocument,IndexRevision,KnowledgeBase
    with database.transaction() as db:
        for library in plan['libraries'].values():
            revision=db.get(IndexRevision,library['revision_id']);kb=db.get(KnowledgeBase,library['kb_id'])
            if not revision or revision.kb_id!=library['kb_id'] or revision.status!='ready' or not kb or kb.active_index_revision_id!=revision.id:
                raise ValueError('mapped_revision_not_published')
            rows=db.execute(select(DocumentVersion,Document).join(RevisionDocument,RevisionDocument.document_version_id==DocumentVersion.id)
                .join(Document,Document.id==DocumentVersion.document_id).where(RevisionDocument.revision_id==revision.id)).all()
            actual=[]
            for version,document in rows:
                path=(asset_root/version.asset_path).resolve()
                if not path.is_relative_to(asset_root.resolve()) or sha(path.read_bytes())!=version.sha256:
                    raise ValueError('published_source_hash_mismatch')
                actual.append({'document_id':document.id,'version_id':version.id,'sha256':version.sha256,
                               'kb_id':version.kb_id,'deleted':document.deleted_at is not None})
            validate_revision_inventory(library,actual)


def source_fingerprint():
    return identity({str(p.relative_to(ROOT)):sha(p.read_bytes())
        for directory in ['workbench','scripts'] for p in sorted((ROOT/directory).rglob('*'))
        if p.is_file() and (p.suffix in {'.py','.sh'} or 'models/tokenizers' in str(p.relative_to(ROOT)))})


def assert_provider_health(row):
    reason=(row.get('source_run') or {}).get('stop_reason') or ''
    if row.get('status')=='scope_invalid' or reason in {'source_unavailable','source_outside_scope','source_hash_mismatch','scope_invalid','retrieval_unavailable'}:
        raise ValueError('shared_source_or_infrastructure_failure:'+reason)
    if reason.endswith('_not_configured') or reason.startswith('invalid_provider_') or reason in {'unsupported_provider','invalid_endpoint','embedding_dimensions_required'}:
        raise ValueError('shared_provider_failure:'+reason)
    for call in (row.get('usage') or {}).get('calls',[]):
        if call.get('http_status') in {401,403,429} and call.get('status')!='received':
            raise ValueError('shared_provider_failure:'+str(call['http_status']))


def diagnostic_check(rows, expected_protocol="verification-v2"):
    from workbench.evaluation.audit import audit_saved_run
    checks=[]
    for row in rows:
        run=row.get('source_run') or {};verification=run.get('verification') or {}
        bundle=run.get('context_bundle') or {};sent=set(bundle.get('evidence_ids',[]))
        claims=verification.get('final_claims') or [];errors=[]
        cited=set(row.get('citations',[]))
        for claim in claims:cited.update(claim.get('citations',[]))
        if not cited<=sent:errors.append('citation_outside_sent_evidence')
        protocol=verification.get('protocol')
        if (claims or verification.get('result') or row['status'] in {'answered','partial'}) and protocol!=expected_protocol:
            errors.append('verification_protocol_missing')
        if expected_protocol in {'verification-v3','verification-v3.1','verification-v3.2'} and claims:
            from workbench.evaluation.scoring_view import build_scoring_view
            view=build_scoring_view(row)
            if view['availability']!='available' or view['claims']!=claims:errors.append('v3_final_claim_binding_invalid')
        calls=(row.get('usage') or {}).get('calls',[])
        attempt=any(c.get('purpose')=='rerank' and c.get('attempts',0)>0 for c in calls)
        fallbacks=[e for e in (row.get('raw_retrieval') or {}).get('execution_events',[])
                   if e.get('kind') in {'rerank_fallback','rerank_skipped'} and e.get('payload',{}).get('reason')]
        empty_evidence=(expected_protocol=='verification-v3.2' and row['status']=='no_evidence'
            and not sent and not claims and not verification.get('result')
            and not verification.get('error') and not verification.get('service_error'))
        if expected_protocol in {'verification-v3.1','verification-v3.2'}:
            if row['status']=='tool_error':errors.append('tool_error_not_diagnostic_success')
            if verification.get('error') or verification.get('service_error'):errors.append('verification_stage_failed')
            if protocol!=expected_protocol and not empty_evidence:errors.append('verification_protocol_missing')
            reviewed_refusal=(expected_protocol=='verification-v3.2'
                and verification.get('status')=='model_confirmed_refusal'
                and verification.get('reason')=='empty_claims'
                and verification.get('recovery')=={'kind':'refusal_review','attempted':True}
                and any(c.get('purpose')=='answer_repair' and c.get('attempts',0)>0 and c.get('status')=='received' for c in calls))
            if not empty_evidence and not claims and not verification.get('result') and not reviewed_refusal and not (verification.get('status')=='not_needed' and verification.get('reason')=='empty_claims'):
                errors.append('normal_parse_or_verification_not_reached')
        stage_unreached=(row['status']=='tool_error' and expected_protocol not in {'verification-v3.1','verification-v3.2'}) or not (row.get('raw_retrieval') or {}).get('evidence')
        if not (attempt or fallbacks or stage_unreached):errors.append('rerank_attempt_or_fallback_missing')
        audit=audit_saved_run(row)
        if audit['http_attempts']>(24 if expected_protocol in {'verification-v3.1','verification-v3.2'} else 14) or audit['attempt_count_incomplete'] or row.get('usage') is None:
            errors.append('question_attempt_budget_unverified')
        if bundle.get('estimated_tokens',0)>(12000 if expected_protocol in {'verification-v3.1','verification-v3.2'} else 6000):errors.append('context_budget_exceeded')
        checks.append({'case_id':row['case_id'],'run_id':row.get('run_id'),'status':row['status'],
            'verification_protocol':protocol,'rerank_attempt':attempt,'rerank_fallbacks':fallbacks,
            'rerank_stage_unreached':stage_unreached,'http_attempts':audit['http_attempts'],
            'citation_ids':sorted(cited),'sent_evidence_ids':sorted(sent),'errors':errors})
    return {'passed':bool(rows) and not any(c['errors'] for c in checks),'cases':checks,
            'policy':'structure and evidence-chain gate, not an answer-correctness gate'}


def _run_rerun_cases(plan,dataset,output,request,env,frozen_guard=None,saved_only=False):
    """A whole-batch lock is held by the caller. Only GETs and answer/Judge commands."""
    from collections import Counter
    from workbench.evaluation.ragas_runner import validate_samples
    from workbench.evaluation.comparison import compare_batches
    from workbench.evaluation.audit import audit_saved_run
    from workbench.evaluation.benchmark import config_for,assert_run_integrity
    results=[];scores=[];pending=[];judge_attempts=0
    for position,item in enumerate(plan['execution_order']):
        if plan.get('budget_policy'):save(output/'progress.json',{'completed':len(results),'total':20,'status':'running','active_case':item,'pending':pending,'blocked_reason':None})
        if frozen_guard:frozen_guard()
        if position==len(plan.get('diagnostic_case_ids',[])) or (not plan.get('diagnostic_case_ids') and position==3):
            diagnostic=diagnostic_check(results,plan.get('verification_protocol','verification-v2'))
            if pending:diagnostic.update(passed=False,pending=pending)
            save(output/'diagnostic-check.json',diagnostic)
            if pending:break
            if not diagnostic['passed']:raise ValueError('diagnostic_structure_or_evidence_chain_failed')
        kind=item['dataset'];cid=item['case_id'];library=plan['libraries'][kind]
        if not saved_only and request('GET',f"/api/knowledge-bases/{library['kb_id']}/indexes")['active_revision']!=library['revision_id']:
            raise ValueError('published_revision_changed')
        folder=output/'cases'/kind/sha(cid)[:32];folder.mkdir(parents=True,exist_ok=True,mode=0o700)
        answer_file=folder/'answers/samples.jsonl';score_file=folder/'scores/scores.jsonl'
        for label,command in rerun_commands(dataset/kind,folder,library['kb_id'],library['revision_id'],cid,plan.get('scoring_protocol'),plan.get('budget_policy'),engine=plan.get('engine','legacy'),agent_profile=(plan.get('agent_config') or {}).get('profile','standard'),source_manifest_id=plan.get('source_manifest_id'),document_ids=plan.get('provided_document_ids',{}).get(kind,{}).get(cid,[])):
            target=answer_file if label=='answers' else score_file
            if not target.exists():
                if saved_only:raise ValueError('saved_only_requires_completed_cases')
                if frozen_guard:frozen_guard()
                try:
                    with (folder/(label+'.log')).open('a') as log:
                        subprocess.run(command,cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT,check=True)
                except subprocess.CalledProcessError as exc:
                    if exc.returncode!=75:raise  # Integrity/protocol/config failures stop the batch.
                    pending.append(item);break
            if label=='answers':
                rows=read_rows(answer_file)
                if len(rows)!=1 or rows[0]['case_id']!=cid:raise ValueError('case_result_mismatch')
                validate_samples(rows)
                row=rows[0]
                assert_provider_health(row)
                from workbench.evaluation.benchmark import assert_engine_identity,assert_agent_trace,assert_input_scope
                assert_input_scope(row['source_run'],{**plan,'document_ids':plan.get('provided_document_ids',{}).get(kind,{}).get(cid,[])})
                assert_engine_identity(row['source_run'],plan)
                assert_agent_trace(row['source_run'],row['raw_retrieval'])
                if plan.get('budget_policy'):
                    from workbench.evaluation.harness_v4_launch import classify_batch_failure
                    failure=classify_batch_failure(row,results)
                    if failure['stop']:
                        save(folder/'integrity-stop.json',failure)
                        raise ValueError('batch_stopped:'+failure['reason'])
                _,cases,_=load_dataset(dataset/kind)
                case=next(c for c in cases if c['case_id']==cid)
                if row['user_input']!=case['question'] or row['reference']!=case['reference_answer']:
                    raise ValueError('case_question_or_reference_changed')
                if row['scope']['revisions']!={library['kb_id']:library['revision_id']}:
                    raise ValueError('case_revision_mismatch')
                if row['config'].get('requested_retrieval',row['config']['retrieval'])!=config_for('Specialized',24 if plan.get('budget_policy') else 14,False,600 if plan.get('budget_policy') else 300,plan.get('budget_policy')):
                    raise ValueError('case_retrieval_config_mismatch')
                assert_run_integrity(row['source_run'])
                if plan.get('verification_protocol')=='verification-v3' or (plan.get('verification_protocol') in {'verification-v3.1','verification-v3.2'} and position<5):
                    check=diagnostic_check([row],plan['verification_protocol'])
                    if not check['passed']:
                        save(folder/'integrity-stop.json',check)
                        raise ValueError('v3_structure_or_evidence_chain_failed')
        if pending and plan.get('budget_policy'):break
        if not score_file.exists():continue
        for path in (folder/'scores/calls').glob('*.error.json'):
            if json.loads(path.read_text()).get('http_status') in {401,403,429}:
                raise ValueError('shared_judge_provider_failure')
        rows=read_rows(answer_file);scored=read_rows(score_file)
        if len(scored)!=1 or scored[0]['case_id']!=cid:raise ValueError('case_score_mismatch')
        score_manifest=json.loads((folder/'scores/manifest.json').read_text())
        if (scored[0].get('sample_hash')!=identity(rows[0]) or scored[0].get('protocol_hash')!=score_manifest['protocol_hash']
                or score_manifest['samples_sha256']!=sha(answer_file.read_bytes())):
            raise ValueError('case_score_provenance_mismatch')
        results.extend(rows);scores.extend(scored)
        judge_attempts+=len(list((folder/'scores/calls').glob('*.request.json')))
        save(output/'progress.json',{'completed':len(results),'pending':pending,'last_case':item,'judge_http_attempts':judge_attempts})
    attempts=[audit_saved_run(r) for r in results]
    summary={'completed':len(results),'total':20,'pending':pending,'statuses':dict(Counter(r['status'] for r in results)),
        'answer_http_attempts':sum(a['http_attempts'] for a in attempts),
        'answer_attempt_count_incomplete':bool(pending) or any(a['attempt_count_incomplete'] or not r.get('usage') for a,r in zip(attempts,results)),
        'judge_http_attempts':judge_attempts,'answer_http_attempt_limit':plan.get('total_question_http_attempt_limit',280),'judge_http_attempt_limit':800}
    if summary['answer_http_attempts']>plan.get('total_question_http_attempt_limit',280) or judge_attempts>800:raise ValueError('batch_attempt_limit_exceeded')
    save(output/'summary.json',summary)
    if len(results)==20:
        old=[];old_scores=[];baseline=Path(plan['baseline'])
        for kind,_ in COUNTS:
            _,_,corpus=load_dataset(dataset/kind)
            document_ids={d['upload_filename']:d['doc_id'] for d in corpus}
            old.extend({**r,'document_ids':document_ids} for r in baseline_rows(baseline,kind))
            dataset_id=next(d['dataset_id'] for d in plan['datasets'] if d['dataset']==kind)
            results=[{**r,'document_ids':document_ids} if r['dataset_id']==dataset_id else r for r in results]
            old_scores.extend(r for r in load_baseline_snapshot(baseline)['scores'] if r['dataset_id']==dataset_id)
        save(output/'comparison.json',compare_batches(old,results,old_scores,scores))
    return summary


def run_rerun_cases(plan,dataset,output,request,env,frozen_guard=None,saved_only=False):
    output.mkdir(parents=True,exist_ok=True,mode=0o700)
    try:
        result=_run_rerun_cases(plan,dataset,output,request,env,frozen_guard,saved_only)
        if plan.get('budget_policy'):
            path=output/'progress.json'
            progress=json.loads(path.read_text()) if path.exists() else {}
            save(path,{**progress,**result,'status':'completed' if result['completed']==20 else 'blocked',
                'blocked_reason':None if result['completed']==20 else 'unknown_or_pending_case'})
        return result
    except Exception as exc:
        if plan.get('budget_policy'):
            path=output/'progress.json';progress=json.loads(path.read_text()) if path.exists() else {'completed':0,'total':20}
            save(path,{**progress,'status':'blocked','blocked_reason':str(exc),
                       'pending':progress.get('pending') or ([progress['active_case']] if progress.get('active_case') else [])})
        raise


def execute_rerun(args,plan):
    import httpx
    from sqlalchemy import select,delete
    from workbench.configuration.service import ConfigService
    from workbench.configuration.runtime import effective_key
    from workbench.security import COOKIE_NAME,new_session,token_hash
    from workbench.storage.database import Database
    from workbench.storage.schema import User,AuthSession
    service=ConfigService();values,revision=service.startup_snapshot();values={**values,**service.locked}
    with service._lock():effective=effective_key(service,revision)
    args.output.mkdir(parents=True,exist_ok=True,mode=0o700)
    lock=os.open(args.output/'.lock',os.O_CREAT|os.O_WRONLY,0o600)
    database=None;token=None
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        state={'plan':plan,'config_revision':revision,'effective_key':effective,'source_fingerprint':source_fingerprint()}
        state_path=args.output/'state.json'
        database=Database(values['WORKBENCH_DATABASE_URL'])
        with database.transaction() as db:
            users=list(db.scalars(select(User).where(User.id.in_(service._json('admins.json',[])),User.disabled.is_(False))))
            if args.user_id:users=[u for u in users if u.id==args.user_id]
            if len(users)!=1:raise ValueError('select_one_existing_system_admin_with_--user-id')
            operator_id=users[0].id
        state['operator_id']=operator_id  # Request-key idempotency is scoped to this account.
        if state_path.exists():
            if json.loads(state_path.read_text())!=state:raise ValueError('resume_plan_config_source_or_operator_changed')
        elif any(p.name!='.lock' for p in args.output.iterdir()):raise ValueError('new_rerun_output_not_empty')
        verify_rerun_sources(database,plan,Path(values.get('WORKBENCH_ASSET_ROOT','workbench-data/enterprise/assets')).resolve())
        if plan.get('source_manifest_id'):
            from workbench.evaluation.source_identity import build_source_manifest,install_source_manifest
            installed=install_source_manifest(build_source_manifest(args.dataset,plan['libraries']),Path(values.get('WORKBENCH_ASSET_ROOT','workbench-data/enterprise/assets')).resolve())
            if installed!=plan['source_manifest_id']:raise ValueError('source_manifest_changed')
        if not state_path.exists():save(state_path,state)
        if plan.get('verification_protocol') in {'verification-v3','verification-v3.1','verification-v3.2'}:
            from workbench.evaluation.harness_launch import completed_batch,ensure_harness_runtime
            if plan.get('verification_protocol') in {'verification-v3.1','verification-v3.2'}:
                from workbench.evaluation.harness_v4_launch import completed_batch
            if plan.get('engine')=='agent-v1':
                from workbench.evaluation.harness_v5_launch import completed_batch,ensure_harness_runtime
            if completed_batch(args.output,plan):
                run_rerun_cases(plan,args.dataset,args.output,None,{},saved_only=True)
                print('20/20 completed; zero new model calls. Results: '+str(args.output));return
            ensure_harness_runtime(database)
        validate_runtime(service)
        with database.transaction() as db:token=new_session(db,db.get(User,operator_id),24)
        env={**os.environ,**values,'RAG_BENCH_SESSION':token,'CUDA_VISIBLE_DEVICES':'','NVIDIA_VISIBLE_DEVICES':'void',
             'OMP_NUM_THREADS':'1','OPENBLAS_NUM_THREADS':'1','MKL_NUM_THREADS':'1','NUMEXPR_NUM_THREADS':'1',
             'TOKENIZERS_PARALLELISM':'false','RAGAS_DO_NOT_TRACK':'true','LANGSMITH_TRACING':'false'}
        with httpx.Client(base_url='http://127.0.0.1:8020',cookies={COOKIE_NAME:token},
                          headers={'X-Requested-With':'GraphRAG'},timeout=60,trust_env=False) as client:
            def request(method,route):
                response=client.request(method,route);response.raise_for_status();return response.json()
            def frozen_guard():
                if source_fingerprint()!=state['source_fingerprint']:
                    raise ValueError('frozen_source_changed')
                _,now_revision=service.startup_snapshot()
                with service._lock():now_effective=effective_key(service,now_revision)
                if now_revision!=revision or now_effective!=effective:
                    raise ValueError('frozen_configuration_changed')
                with database.transaction() as db:
                    operator=db.get(User,operator_id)
                    if not operator or operator.disabled or not service.is_admin(operator_id):
                        raise ValueError('frozen_operator_unavailable')
                verify_rerun_sources(database,plan,Path(values.get('WORKBENCH_ASSET_ROOT','workbench-data/enterprise/assets')).resolve())
            summary=run_rerun_cases(plan,args.dataset,args.output,request,env,frozen_guard=frozen_guard)
        print(json.dumps(summary,ensure_ascii=False,indent=2))
    finally:
        if database:
            if token:
                with database.transaction() as db:db.execute(delete(AuthSession).where(AuthSession.token_hash==token_hash(token)))
            database.engine.dispose()
        os.close(lock)


def execute(args, plan):
    import httpx
    from sqlalchemy import select, delete
    from workbench.configuration.service import ConfigService
    from workbench.security import COOKIE_NAME, new_session, token_hash
    from workbench.storage.database import Database
    from workbench.storage.schema import User, AuthSession
    service = ConfigService()
    active_plan=execution_plan(plan,args.smoke_one)
    result_root,summary_key=result_paths(args.output,args.smoke_one,args.smoke_attempt)
    values, revision = validate_runtime(service)
    print('Build profile:',values['WORKBENCH_BUILD_PROFILE'],'; source selection:',values['WORKBENCH_INDEX_POLICY'],
          '; community reports:',values['WORKBENCH_COMMUNITY_REPORTS'],flush=True)
    from workbench.configuration.runtime import effective_key
    with service._lock():effective = effective_key(service, revision)
    args.output.mkdir(parents=True,exist_ok=True,mode=0o700)
    lock = os.open(args.output/'.lock',os.O_CREAT|os.O_WRONLY,0o600)
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    state_path=args.output/'state.json'
    state=json.loads(state_path.read_text()) if state_path.exists() else {'plan':plan,'config_revision':revision,'effective_key':effective,'datasets':{}}
    if state['plan']!=plan or state['config_revision']!=revision or state.get('effective_key')!=effective:
        raise ValueError('resume_plan_or_config_changed_use_separate_reviewed_run')
    save(state_path,state)
    database=Database(values['WORKBENCH_DATABASE_URL'])
    token=None
    try:
        # Local operator already has this project's database/config access. Never
        # grant a role or print/store the temporary session in command arguments.
        with database.transaction() as db:
            users=list(db.scalars(select(User).where(User.id.in_(service._json('admins.json',[])),User.disabled.is_(False))))
            if args.user_id:users=[u for u in users if u.id==args.user_id]
            if len(users)!=1:raise ValueError('select_one_existing_system_admin_with_--user-id')
            token=new_session(db,users[0],24)
        env={**os.environ,**values,'RAG_BENCH_SESSION':token,'CUDA_VISIBLE_DEVICES':'',
             'NVIDIA_VISIBLE_DEVICES':'void','OMP_NUM_THREADS':'1','OPENBLAS_NUM_THREADS':'1',
             'MKL_NUM_THREADS':'1','NUMEXPR_NUM_THREADS':'1','TOKENIZERS_PARALLELISM':'false',
             'RAGAS_DO_NOT_TRACK':'true','LANGSMITH_TRACING':'false'}
        with httpx.Client(base_url='http://127.0.0.1:8020',cookies={COOKIE_NAME:token},
                          headers={'X-Requested-With':'GraphRAG'},timeout=60,trust_env=False) as client:
            def request(method,route,**kwargs):
                response=client.request(method,route,**kwargs)
                response.raise_for_status()
                return response.json()
            def wait_job(job_id):
                until=time.monotonic()+21600
                while time.monotonic()<until:
                    job=request('GET','/api/jobs/'+job_id)
                    if job['status']=='succeeded':return job
                    if job['status'] in {'failed','cancelled','interrupted','dead'}:
                        raise ValueError('job_requires_review:'+job_id+':'+str(job.get('error_code')))
                    time.sleep(3)
                raise TimeoutError('job_still_pending_resume_same_command')
            for item in active_plan['datasets']:
                kind=item['dataset'];source=args.dataset/kind
                current=state['datasets'].setdefault(kind,{})
                if not current.get('kb_id'):
                    name='评测20题-'+kind+'-'+sha(str(args.output.resolve()))[:10]
                    matches=[kb for kb in request('GET','/api/knowledge-bases') if kb['name']==name]
                    if len(matches)>1:raise ValueError('ambiguous_pilot_library')
                    kb=matches[0] if matches else request('POST','/api/knowledge-bases',json={'name':name})
                    current['kb_id']=kb['id'];save(state_path,state)
                kb=current['kb_id']
                _,_,corpus=load_dataset(source)
                # Upload is server-deduplicated by bytes; repeating after a lost
                # response recovers the original ingestion job, never a new spend.
                uploaded=current.setdefault('uploads',{})
                for doc in corpus:
                    name=doc['upload_filename']
                    if name not in uploaded:
                        with (source/'documents'/name).open('rb') as stream:
                            uploaded[name]=request('POST',f'/api/knowledge-bases/{kb}/documents',files={'file':(name,stream,'text/plain')})
                        save(state_path,state)
                    wait_job(uploaded[name]['job_id'])
                actual=request('GET',f'/api/knowledge-bases/{kb}/documents',params={'limit':100})
                if actual['total']!=len(corpus):raise ValueError('library_document_count_mismatch')
                print(f'{kind}: all {len(corpus)} documents parsed; preparing full index',flush=True)
                if not current.get('build'):
                    current['build']=request('POST',f'/api/knowledge-bases/{kb}/indexes');save(state_path,state)
                recover_build(request, kb, current, args.retry_failed_build)
                save(state_path,state)
                wait_job(current['build']['job_id'])
                index=request('GET',f'/api/knowledge-bases/{kb}/indexes')
                current['build']['revision_id']=published_build(index,current['build']['job_id'])
                current['build']['status']='succeeded'
                current['index']=index;save(state_path,state)
                folder=result_root/kind;folder.mkdir(parents=True,exist_ok=True,mode=0o700)
                answers=folder/'answers';scores=folder/'scores'
                commands=[('answers',[sys.executable,'-m','scripts.run_rag_benchmark',
                    '--dataset',str(source),'--output',str(answers),'--kb-id',kb,
                    '--strategy','Specialized','--split','evaluation','--limit',str(item['limit']),
                    '--deadline-seconds','300','--wait-seconds','360',
                    '--batch-model-budget',str(item['limit']*14),'--execute']+(['--resume'] if (answers/'batch.json').exists() else [])),
                    ('scores',[sys.executable,'-m','scripts.evaluate_ragas','--samples',str(answers/'samples.jsonl'),
                    '--output',str(scores),'--execute','--max-calls',str(item['limit']*40),
                    '--max-output-tokens','4096','--timeout','300','--enable-thinking','true']+
                    (['--resume'] if (scores/'manifest.json').exists() else []))]
                for label,command in commands:
                    print(f'{kind}: {label}, thinking enabled',flush=True)
                    with (folder/(label+'.log')).open('a') as log:
                        subprocess.run(command,cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT,check=True)
                current[summary_key]=json.loads((scores/'summary.json').read_text())
                catalog=ROOT/'workbench-data/evaluation'/args.output.name
                if args.smoke_one:catalog=catalog/result_root.name
                catalog.mkdir(parents=True,exist_ok=True,mode=0o700)
                from workbench.configuration.service import _atomic
                _atomic(catalog/(kind+'.jsonl'),(answers/'samples.jsonl').read_text())
                save(state_path,state)
        save(result_root/'summary.json',{'plan':active_plan,'smoke_attempt':args.smoke_attempt if args.smoke_one else None,
             'datasets':{i['dataset']:state['datasets'][i['dataset']][summary_key] for i in active_plan['datasets']},
             'index_quality':{i['dataset']:next((r.get('extraction_quality',{})
                for r in state['datasets'][i['dataset']]['index']['items']
                if r['id']==state['datasets'][i['dataset']]['index']['active_revision']),{})
                for i in active_plan['datasets']}})
        print('Finished; inspect per-metric valid/failed counts:',result_root/'summary.json')
    finally:
        if token:
            with database.transaction() as db:db.execute(delete(AuthSession).where(AuthSession.token_hash==token_hash(token)))
        database.engine.dispose();os.close(lock)


def main(argv=None):
    from scripts.check_specialized_environment import main as check_environment
    check_environment()
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset',type=Path,default=ROOT/'.local-tmp/rag-evaluation-small100-20261113')
    parser.add_argument('--output',type=Path)
    parser.add_argument('--rerun-from',type=Path,help='Immutable completed baseline; reuse its 122 original documents and libraries')
    parser.add_argument('--run-label',help='Independent rerun label, e.g. quality-v2')
    parser.add_argument('--revision-map',type=Path,help='JSON dataset name -> explicitly published revision ID for all three libraries')
    parser.add_argument('--diagnostic-case-ids',nargs='+')
    parser.add_argument('--harness-v3',action='store_true',help='Require V3 verification and harness-eval-v4 scoring')
    parser.add_argument('--execute',action='store_true',help='Create full libraries and make paid remote model calls')
    parser.add_argument('--smoke-one',action='store_true',
                        help='Use the complete TeleQuAD library, answer/judge one question in separate smoke-one outputs')
    parser.add_argument('--smoke-attempt',type=int,choices=range(1,11),default=1,
                        help='Explicit fresh one-question attempt; keeps prior failed answers/scores; reuses the published library')
    parser.add_argument('--retry-failed-build',metavar='JOB_ID',
                        help='Explicitly resume one reviewed extraction failure; preserves uploads/history, may incur model costs')
    parser.add_argument('--user-id',help='Existing system administrator, required if more than one exists')
    args=parser.parse_args(argv)
    if os.environ.get('CUDA_VISIBLE_DEVICES')!='':raise ValueError('use_CPU_only_run_eval20_shell_wrapper')
    os.umask(0o077)
    args.dataset=args.dataset.resolve()
    if args.rerun_from:
        if not args.run_label or not args.revision_map:parser.error('--rerun-from requires --run-label and --revision-map')
        if args.smoke_one or args.retry_failed_build or args.smoke_attempt!=1:parser.error('rerun does not upload, rebuild or use smoke attempts')
        args.rerun_from=args.rerun_from.resolve()
        args.output=(args.output or ROOT/'.local-tmp'/('eval20-'+args.run_label)).resolve()
        if args.output==args.rerun_from or args.output.is_relative_to(args.rerun_from):raise ValueError('rerun_output_must_be_separate_from_baseline')
        if not args.output.is_relative_to(ROOT/'.local-tmp'):raise ValueError('output_must_be_inside_project_local_tmp')
        plan=prepare_rerun(args.dataset,args.rerun_from,json.loads(args.revision_map.read_text()),args.run_label,args.diagnostic_case_ids)
        if args.harness_v3:
            plan.update(verification_protocol='verification-v3',scoring_protocol='harness-eval-v4',context_proxy_tokens=6000)
        print(json.dumps({'mode':'execute' if args.execute else 'plan_only_zero_model_calls','output':str(args.output),**plan},ensure_ascii=False,indent=2),flush=True)
        if args.execute:execute_rerun(args,plan)
        return
    if args.run_label or args.revision_map:parser.error('--run-label/--revision-map require --rerun-from')
    args.output=(args.output or ROOT/'.local-tmp/eval20-v41-thinking-20261113').resolve()
    result_paths(args.output,args.smoke_one,args.smoke_attempt)
    if not args.output.is_relative_to(ROOT/'.local-tmp'):raise ValueError('output_must_be_inside_project_local_tmp')
    plan=make_plan(args.dataset)
    print(json.dumps({'mode':'execute' if args.execute else 'plan_only_zero_model_calls',
                      **execution_plan(plan,args.smoke_one)},ensure_ascii=False,indent=2),flush=True)
    if args.execute:execute(args,plan)


if __name__=='__main__':main()
