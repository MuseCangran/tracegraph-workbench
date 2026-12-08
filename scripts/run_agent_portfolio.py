"""Plan without network, replay saved runs, or explicitly budget an API batch."""
import argparse
import json
import time
import uuid
from datetime import datetime
from pathlib import Path
from workbench.evaluation.agent_portfolio import validate_manifest,variant_policy,score_case,summarize_scores,case_hash,artifact_hash
from workbench.evaluation.files import write,identity


def collect(client,case,binding,policy,output,providers,wait_seconds=240):
    """One POST; unknown submissions are retained and never implicitly retried."""
    from workbench.agent.runs import TERMINAL
    body={**policy['request'],'question':case.question,'kb_ids':binding['kb_ids'],
        'request_key':uuid.uuid4().hex,'attachment_ids':binding.get('attachment_ids',[])}
    if binding.get('conversation_id'):body['conversation_id']=binding['conversation_id']
    write(output/'request.json',body)
    response=client.post('/api/runs',json=body);response.raise_for_status();rid=response.json()['run_id']
    write(output/'run-id.json',{'run_id':rid})
    deadline=time.monotonic()+wait_seconds
    while True:
        response=client.get('/api/runs/'+rid);response.raise_for_status();run=response.json()
        if run['status'] in TERMINAL:break
        if time.monotonic()>=deadline:raise TimeoutError('run_pending_no_resubmission')
        time.sleep(.25)
    response=client.get(f'/api/runs/{rid}/retrieval');response.raise_for_status();diagnostics=response.json()
    write(output/'raw-run.json',run);write(output/'raw-retrieval.json',diagnostics)
    if run['scope']['revisions']!=binding['revisions']:raise ValueError('run_revision_mismatch')
    if any(providers.get(k)!=v for k,v in run['config']['providers'].items()):raise ValueError('run_provider_mismatch')
    sources=[];opened=[];documents=binding.get('document_ids',{});assets=binding.get('asset_ids',{})
    cited=set(run['citations'])
    for evidence in diagnostics['evidence']:
        if evidence['evidence_id'] not in cited and not evidence.get('in_context'):continue
        response=client.get(f'/api/runs/{rid}/sources/'+evidence['evidence_id'])
        if evidence['evidence_id'] in cited:opened.append(response.status_code==200)
        if response.status_code!=200:continue
        value=response.json();document=documents.get(value.get('document_id'))
        if not document:document=next((assets[a] for a in value.get('asset_refs',[]) if a in assets),None)
        locators=[s.get('locator',{}) for s in value.get('spans',[])] or [value.get('locator',{})]
        if document:sources.extend({'document_id':document,'locator':locator} for locator in locators)
        write(output/'sources'/f'{identity(evidence["evidence_id"])}.json',value)
    events=diagnostics['execution_events'];timings={}
    try:
        start=datetime.fromisoformat(run['created_at'])
        for label,kind in [('first_state','run_started'),('first_draft','draft_delta'),('final','final')]:
            stamps=[datetime.fromisoformat(e['created_at']) for e in events if e['kind']==kind]
            if stamps:
                # SQLite fixtures can be naive; source timestamps remain available in raw artifacts.
                timings[label+'_seconds']=(stamps[0].replace(tzinfo=None)-start.replace(tzinfo=None)).total_seconds()
    except (ValueError,KeyError):pass
    artifact={'case_id':case.case_id,'run_id':rid,'status':run['status'],'answer':run.get('answer'),
        'claims':run.get('verification',{}).get('final_claims',[]),'sources':sources,
        'source_open_results':opened,'model_calls':(run.get('usage') or {}).get('calls',[]),'events':events,'timings':timings,
        'scope':run['scope'],'config':run['config'],'projection_traces':[r.get('specialized') for r in diagnostics['raw_events'] if r.get('specialized')]}
    write(output/'artifact.json',artifact)
    return artifact


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--manifest',type=Path,required=True);p.add_argument('--variant',choices=['B0','B1','B2','B3','B4'],required=True)
    p.add_argument('--ablation',choices=['none','fixed_vision','flat_top_k'],default='none')
    p.add_argument('--max-model-calls',type=int,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--run-artifacts',type=Path);p.add_argument('--reviews',type=Path)
    p.add_argument('--execute',action='store_true');p.add_argument('--base-url');p.add_argument('--bindings',type=Path);p.add_argument('--cookie-file',type=Path)
    p.add_argument('--allow-unreviewed-dev',action='store_true');p.add_argument('--limit',type=int,default=0)
    a=p.parse_args(argv)
    if a.max_model_calls<0 or a.limit<0:p.error('budgets and limit must be nonnegative')
    manifest=validate_manifest(a.manifest);cases=manifest.cases[:a.limit or None];policy=variant_policy(a.variant,a.ablation)
    if a.execute and a.run_artifacts:p.error('execute and replay are mutually exclusive')
    reviews=json.loads(a.reviews.read_text()) if a.reviews else {}
    mode='execute' if a.execute else 'replay_no_network' if a.run_artifacts else 'plan_only_no_network'
    if a.execute:
        if not a.base_url or not a.bindings or not a.cookie_file:p.error('execute requires explicit endpoint, bindings, and cookie file')
        if a.max_model_calls<len(cases)*policy['per_run_model_ceiling']:p.error('budget must cover every selected run ceiling before any request')
        for case in cases:
            gold=reviews.get(case.case_id,{}).get('gold',{})
            approved=gold.get('approved') is True and gold.get('case_hash')==case_hash(case) and gold.get('reviewer_id') and case.review_status!='unreviewed'
            if not approved and not (case.split=='dev' and a.allow_unreviewed_dev):p.error('human gold review required; only dev can explicitly opt out')
        bindings=json.loads(a.bindings.read_text())
        if bindings['manifest_hash']!=manifest.manifest_hash or bindings['corpus_mode']!=policy['corpus_mode']:p.error('binding dataset/corpus mismatch')
        if not bindings.get('providers') or not bindings.get('model_revisions'):p.error('pinned provider fingerprints and model revisions required')
    a.output.mkdir(parents=True,exist_ok=False,mode=0o700)
    plan={'manifest_hash':manifest.manifest_hash,'policy':policy,'cases':[c.case_id for c in cases],
        'max_model_calls':a.max_model_calls,'mode':mode,'gold_labels_sent_to_model':False}
    write(a.output/'plan.json',plan)
    review_template={c.case_id:{'gold':{'case_hash':case_hash(c),'reviewer_id':None,'approved':False},'run':None} for c in cases}
    write(a.output/'review-template.json',review_template)
    scores=[]
    if a.run_artifacts:
        saved=json.loads(a.run_artifacts.read_text())
        if saved['manifest_hash']!=manifest.manifest_hash or saved['policy']!=policy:raise ValueError('replay_identity_mismatch')
        artifacts={row['case_id']:row for row in saved['artifacts']}
        if len(artifacts)!=len(saved['artifacts']):raise ValueError('duplicate_saved_case')
        for case in cases:
            if case.case_id not in artifacts:raise ValueError('missing_saved_case')
            scores.append(score_case(case,artifacts[case.case_id],reviews.get(case.case_id)))
    if a.execute:
        import httpx
        from workbench.evaluation.benchmark import endpoint
        artifacts=[]
        with httpx.Client(base_url=endpoint(a.base_url),cookies={'graphrag_session':a.cookie_file.read_text().strip()},
            headers={'X-Requested-With':'GraphRAG'},timeout=30,trust_env=False,follow_redirects=False) as client:
            response=client.get('/api/rag/configuration');response.raise_for_status();configured=response.json()['providers']
            for kind,key in bindings['providers'].items():
                if configured[kind]['config_fingerprint']!=key or not configured[kind]['model_revision'] or configured[kind]['model_revision']!=bindings['model_revisions'].get(kind):
                    raise ValueError('provider_revision_not_pinned')
            for case in cases:
                binding=bindings['cases'][case.case_id]
                for kb,rid in binding['revisions'].items():
                    response=client.get(f'/api/knowledge-bases/{kb}/indexes');response.raise_for_status()
                    if response.json()['active_revision']!=rid:raise ValueError('published_revision_changed')
                try:
                    artifact=collect(client,case,binding,policy,a.output/'cases'/identity(case.case_id),bindings['providers'])
                except Exception as exc:
                    write(a.output/'interrupted.json',{'case_id':case.case_id,'error_type':type(exc).__name__,
                        'reserved_calls_for_case':policy['per_run_model_ceiling'],'provider_outcome':'unknown_or_incomplete','retry':'inspect saved request/run-id; no automatic retry'})
                    raise
                artifacts.append(artifact);scores.append(score_case(case,artifact,reviews.get(case.case_id)))
        write(a.output/'artifacts.json',{'manifest_hash':manifest.manifest_hash,'policy':policy,'artifacts':artifacts})
    quality=summarize_scores(scores)
    write(a.output/'report.json',{'mode':mode,'manifest_hash':manifest.manifest_hash,'model_calls':quality['model_calls'],
        'quality':quality,'scores':scores,'real_validation':'not_run' if mode=='plan_only_no_network' else 'inspect saved artifacts',
        'corpus_attribution':'requires independent review of native-only / OCR / multimodal published bindings',
        'release_ready':False})
    return 0

if __name__=='__main__':raise SystemExit(main())
