"""Read-only exact request export; reconstruction is pure and never calls providers."""
from copy import deepcopy
import hashlib
import json


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def _public(value):
    # Only structured request/visible state is exported; never headers or reasoning.
    private = {'authorization','api_key','api-key','headers','reasoning_content'}
    if isinstance(value, dict):
        return {k:_public(v) for k,v in value.items() if k.lower() not in private}
    if isinstance(value, list):
        return [_public(v) for v in value]
    return value


def export_replay_input(database, checkpoint_store, run_id: str) -> dict:
    from sqlalchemy import select, text
    from workbench.storage.schema import ModelCall, QueryRun, RunEvent
    with database.transaction() as db:
        if db.bind.dialect.name == 'postgresql':
            db.execute(text('SET TRANSACTION READ ONLY'))
        run = db.get(QueryRun, run_id)
        if run is None:
            raise ValueError('run_not_found')
        calls = list(db.scalars(select(ModelCall).where(ModelCall.run_id == run_id)
                               .order_by(ModelCall.created_at, ModelCall.id)))
        events = list(db.scalars(select(RunEvent).where(RunEvent.run_id == run_id)
                                .order_by(RunEvent.sequence)))
        requests = [_public({'id':c.id, 'purpose':c.purpose, 'status':c.status,
            'request':c.details.get('request'), 'request_hash':c.request_hash,
            'config_fingerprint':c.config_fingerprint,
            'provider':c.details.get('provider'), 'received':c.status == 'received', 'created_at':c.created_at.isoformat()}) for c in calls]
        result = {'schema':'request-replay-v1','run_id':run_id,'question':run.question,
            'config':_public(run.config),'scope':run.scope,'checkpoint_id':None,
            'source_kind':'unavailable','source_hashes':{},'state':None,
            'received_requests':requests, 'status':'unavailable',
            'reason':'missing_pre_verify_checkpoint'}
        result['run_status']=run.status
        result['stop_reason']=run.stop_reason
        diagnostic_events = [e for e in events if e.kind == 'source_verification']
    checkpoints = list(checkpoint_store.list({'configurable':{'thread_id':run_id}}))
    candidates = [c for c in checkpoints if 'branch:to:verify' in c.checkpoint['channel_values']]
    candidates.sort(key=lambda c:c.checkpoint['id'])
    rounds = []
    for position, cp in enumerate(candidates):
        state = deepcopy(cp.checkpoint['channel_values'])
        if not all(k in state for k in ('evidence','context','draft')):
            continue
        diagnostics = None
        # The source diagnostic event belongs to this verify invocation by timestamp.
        after = cp.checkpoint.get('ts', '')
        until = candidates[position+1].checkpoint.get('ts', '') if position+1<len(candidates) else None
        matching = [e for e in diagnostic_events if e.created_at.isoformat() >= after
                    and (until is None or e.created_at.isoformat() < until)]
        if len(matching) == 1:
            diagnostics = deepcopy(matching[0].payload)
        elif not result['config'].get('retrieval',{}).get('source_verification'):
            diagnostics = {}
        rounds.append({'checkpoint_id':cp.checkpoint['id'], 'state':state,
                       'diagnostics':diagnostics, 'verification_round':position+1,
                       'state_hash':digest(state)})
    result['rounds'] = rounds
    if rounds:
        from workbench.storage.schema import RevisionKnowledge,IndexRevision
        from workbench.domain.knowledge import KnowledgeArtifact
        chunks={e.get('chunk_id') for e in rounds[0]['state']['evidence']}
        facts=[];families={};kinds={}
        with database.transaction() as db:
            if db.bind.dialect.name=='postgresql':db.execute(text('SET TRANSACTION READ ONLY'))
            for revision_id in result['scope']['revisions'].values():
                knowledge=db.get(RevisionKnowledge,revision_id)
                revision=db.get(IndexRevision,revision_id)
                if knowledge:
                    artifact=KnowledgeArtifact.model_validate(knowledge.payload)
                    facts.extend(f.model_dump() for f in artifact.facts if set(f.source_ids)&chunks)
                ontology=(revision.manifest if revision else {}).get('config',{}).get('specialized',{}).get('ontology',{})
                families.update(ontology.get('source_families',{}));kinds.update(ontology.get('source_kinds',{}))
        result['candidate_diagnostics_inputs']={'facts':facts,'families':families,'kinds':kinds}
        result['candidate_diagnostics_hash']=digest(result['candidate_diagnostics_inputs'])
    if rounds:
        first = rounds[0]
        result.update(first, source_kind='checkpoint', status='available', reason=None,
            source_hashes={e['evidence_id']:digest(e) for e in first['state']['evidence']})
    return result


def rebuild_verification_request(fixture: dict, policy: dict) -> dict:
    if policy.get('historical'):
        received=[c for c in fixture.get('received_requests',[]) if c['purpose']=='verification' and c.get('received') and c.get('request')]
        if received:return {'status':'available','body':deepcopy(received[0]['request']),'source_kind':'model_call_request','round':1}
    if fixture.get('status') != 'available' or not fixture.get('state'):
        return {'status':'unavailable','reason':fixture.get('reason','missing_checkpoint')}
    from workbench.domain.contracts import Evidence
    from workbench.agent.verification import Answer
    from workbench.agent.claim_review import verification_input
    from workbench.agent.answering import V3_PROMPT
    state = fixture['state']
    if any('graph_paths' not in e for e in state['evidence']):
        return {'status':'invalid_fixture','reason':'missing_structure_fields'}
    if fixture.get('diagnostics') is None:
        return {'status':'unavailable','reason':'exact_source_diagnostics_unavailable'}
    ids = set(state['context']['evidence_ids'])
    evidence = {e['evidence_id']:Evidence.model_validate(e) for e in state['evidence'] if e['evidence_id'] in ids}
    if set(evidence) != ids:
        return {'status':'invalid_fixture','reason':'missing_context_sources'}
    payload = verification_input(fixture['question'], Answer.model_validate(state['draft']), evidence, fixture['diagnostics'])
    body = {'messages':[{'role':'system','content':V3_PROMPT},
                        {'role':'user','content':json.dumps(payload, ensure_ascii=False)}]}
    return {'status':'available','checkpoint_id':fixture['checkpoint_id'],
            'source_kind':'checkpoint_reconstruction','body':body,'payload':payload,
            'state':deepcopy(state),'semantic_verdict':'unavailable_until_manual_evaluation'}


def replay_fixture(fixture, policy_id='usability-v1', selection_cache=None):
    from workbench.domain.contracts import Evidence, fingerprint
    from workbench.domain.knowledge import Fact
    from workbench.domain.budgets import purpose_limits
    from workbench.agent.verification import Answer
    from workbench.agent.verification_payload import build_verification_payload, expand_payload, preflight_evidence_payload
    from workbench.agent.verification_batches import plan_verification_batches, batch_request, build_coverage_payload
    from workbench.agent.source_verifier import semantic_diagnostics, source_report
    from workbench.retrieval.specialized import groups_for
    from workbench.retrieval.group_selector import select_groups, task_evidence_map, task_topology, render_selected
    from workbench.models.request_budget import measure_request,prepare_chat_request
    result={k:fixture.get(k) for k in ('run_id','case_id','batch','checkpoint_id','run_status','stop_reason')}
    result.update(fixture_hash=digest(fixture),new_model_calls=0,semantic_verdict='unavailable_until_manual_evaluation',scans=[])
    if fixture.get('status')!='available':
        return {**result,'status':'unavailable','reason':fixture.get('reason')}
    state=fixture['state']
    if any('graph_paths' not in e for e in state['evidence']):
        return {**result,'status':'invalid_fixture','reason':'missing_structure_fields'}
    if any(digest(e)!=fixture['source_hashes'].get(e['evidence_id']) for e in state['evidence']):
        return {**result,'status':'invalid_fixture','reason':'source_hash_mismatch'}
    saved=[c for c in fixture['received_requests'] if c['purpose']=='verification' and c.get('request')]
    provider=next((c.get('provider') for c in fixture['received_requests'] if c['purpose'] in {'answer','answer_structure'} and c.get('provider')),{'model':'unresolved'})
    result['historical_requests']=[{'status':c['status'],'manifest':measure_request(c['request'],{'max_input_bytes':64000})} for c in saved]
    old=rebuild_verification_request(fixture,{})
    if old['status']=='available':
        prepared=prepare_chat_request(old['body']['messages'],'verification',{'max_input_bytes':64000,'max_output_tokens':provider.get('max_output_tokens',4096)}, {**provider,'json_requested':True})
        result['old_reconstructed_manifest']=prepared['manifest']
    else:result['historical_reconstruction']={'status':'not_needed' if not state['draft'].get('claims') else old['status'],'reason':old.get('reason')}
    candidates=[Evidence.model_validate(e) for e in state['evidence']]
    by_chunk={e.chunk_id:e for e in candidates}
    order=state['context'].get('candidate_order',[])
    candidates=[by_chunk[c] for c in order if c in by_chunk] if order else candidates
    diagnostic_inputs=fixture.get('candidate_diagnostics_inputs')
    if diagnostic_inputs is None:return {**result,'status':'invalid_fixture','reason':'missing_candidate_diagnostics'}
    facts=[Fact.model_validate(f) for f in diagnostic_inputs['facts']]
    answer=Answer.model_validate(state['draft'])
    old_ids=set(state['context']['evidence_ids'])
    if selection_cache and selection_cache.get('fixture_hash')!=digest(fixture):
        raise ValueError('selection_cache_fixture_mismatch')
    for budget,profile in [(6000,'fast'),(12000,'standard'),(20000,'deep')]:
        cached=next((c for c in (selection_cache or {}).get('scans',[]) if c['budget']==budget),None)
        if cached:
            from workbench.domain.contracts import ContextBundle
            from workbench.ingestion.chunking import ChunkingConfig
            by_id={e.evidence_id:e for e in candidates}
            for eid in cached['selected_ids']:
                if fingerprint(by_id[eid].model_dump())!=cached['source_hashes'][eid]:
                    raise ValueError('selection_cache_source_mismatch')
            rendered=render_selected(cached['selected_ids'],groups_for(candidates,lossless=True),by_id)
            count=(len(rendered.encode()) if state['context'].get('estimation')=='utf8_bytes_upper_bound'
                   else ChunkingConfig().count(rendered))
            if count>budget:raise ValueError('selection_cache_budget_mismatch')
            bundle=ContextBundle(evidence_ids=cached['selected_ids'],additions=[],omitted=[],sent_text=rendered,
                sent_text_hash=hashlib.sha256(rendered.encode()).hexdigest(),estimated_tokens=count,token_budget=budget)
        else:
            bundle=select_groups(candidates,groups_for(candidates,lossless=True),budget,'task_path_coverage',
                budget_unit='utf8_bytes' if state['context'].get('estimation')=='utf8_bytes_upper_bound' else 'strategy_default',
                task_membership=task_evidence_map(state.get('hits',[]),state.get('ledger',{}),state.get('task_plan',{})),
                task_order=task_topology(state.get('task_plan',{})))
        by={e.evidence_id:e for e in candidates};selected={eid:by[eid] for eid in bundle.evidence_ids}
        diagnostics={**source_report(list(selected.values()),diagnostic_inputs['families'],diagnostic_inputs['kinds']),
                     **semantic_diagnostics(facts,list(selected.values()))}
        payload=build_verification_payload(fixture['question'],answer,selected,diagnostics)
        expanded=expand_payload(payload)
        from workbench.agent.claim_review import verification_input
        if expanded!=verification_input(fixture['question'],answer,selected,diagnostics,lossless=True):
            raise ValueError('lossless_payload_roundtrip_failed')
        policy={'profile':profile}
        preflight=preflight_evidence_payload({'question':fixture['question'],'evidence':[e.model_dump() for e in selected.values()],
            'context':bundle.model_dump(),'source_diagnostics':diagnostics},policy)
        limits={**purpose_limits(policy,'verification'),'provider':provider,'max_batches':1 if profile=='fast' else 3}
        scan={'budget':budget,'profile':profile,'selected_ids':bundle.evidence_ids,
              'added_sources':sorted(set(selected)-old_ids),'removed_sources':sorted(old_ids-set(selected)),
              'source_hashes':{eid:fingerprint(e.model_dump()) for eid,e in selected.items()},
              'identifier_table_hash':fingerprint(payload['identifier_table']),'lossless_roundtrip':True,'expanded_semantics_hash':fingerprint(expanded),'preflight':preflight,
              'rendered_context_hash':bundle.sent_text_hash,'rendered_context_tokens':bundle.estimated_tokens,
              'selection_reused':bool(cached),
              'draft_sample_only':True,'missing_draft_citations':sorted({eid for c in answer.claims for eid in c.citations}-set(selected))}
        from workbench.agent.answering import generation_messages,repair_messages
        from workbench.agent.verification import answer_text
        history=[];history_available=False
        for call in fixture['received_requests']:
            if call['purpose'] not in {'answer','answer_structure','answer_stream'} or not call.get('request'):continue
            try:
                content=json.loads(call['request']['messages'][-1]['content'])
                history=content.get('conversation_for_reference_only',[]);history_available=True;break
            except (KeyError,ValueError,TypeError):continue
        stages=[]
        for purpose,messages in [
            ('answer',generation_messages(fixture['question'],bundle.sent_text,history)),
            ('answer_stream',generation_messages(fixture['question'],bundle.sent_text,history,stream=True)),
            ('answer_structure',generation_messages(fixture['question'],bundle.sent_text,history,answer_text(answer))),
            ('answer_repair',repair_messages(fixture['question'],answer.model_dump(),state.get('verification',{}),bundle.sent_text))]:
            prepared=prepare_chat_request(messages,purpose,purpose_limits(policy,purpose),
                {**provider,'json_requested':purpose!='answer_stream','stream':purpose=='answer_stream'})
            stages.append({'purpose':purpose,'manifest':prepared['manifest'],
                'output_dependent_sample':purpose in {'answer_structure','answer_repair'},
                'history_available':history_available})
        scan['stages']=stages
        scan['output_dependent_future_requests']='unavailable_until_manual_evaluation'
        try:
            batches=plan_verification_batches(payload,limits)
            scan.update(status='within_limits',batches=[{'original_indexes':b['original_indexes'],'source_hash':b['source_hash'],
                 'claim_hashes':b['claim_hashes'],'manifest':batch_request(b,limits)['manifest']} for b in batches])
            if len(batches)>1:
                scan['coverage_manifest']=batch_request(build_coverage_payload(payload),limits)['manifest']
            if not preflight['allowed']:
                scan.update(status='preflight_rejected',reason='evidence_plus_reserved_answer_exceeds_capacity')
            elif any(not stage['manifest']['allowed'] for stage in stages):
                scan.update(status='capacity_exceeded',reason='generation_or_output_dependent_sample_exceeds_capacity')
        except ValueError as exc:
            scan.update(status='capacity_exceeded' if preflight['allowed'] else 'preflight_rejected',reason=str(exc),batches=[])
        result['scans'].append(scan)
    result['status']='replayed'
    return result


def main(argv=None):
    import argparse
    from pathlib import Path
    import socket
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs',type=Path,required=True)
    parser.add_argument('--policy',choices=['usability-v1'],required=True)
    parser.add_argument('--selection-cache',type=Path,help='Reuse audited selections with matching fixture and source hashes; re-render and remeasure all requests')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(argv)
    def denied(*a,**k):raise RuntimeError('offline_replay_network_forbidden')
    socket.socket.connect=denied;socket.socket.connect_ex=denied;socket.create_connection=denied
    from workbench.models.providers import Provider
    Provider.chat=denied;Provider.stream_chat=denied;Provider._post=denied
    manifest=json.loads((args.inputs/'manifest.json').read_text());results=[]
    cache=json.loads(args.selection_cache.read_text()) if args.selection_cache else {}
    cache={c['run_id']:c for c in cache.get('cases',[])}
    for entry in manifest:
        path=args.inputs/entry['file']
        if path.parent!=args.inputs or hashlib.sha256(path.read_bytes()).hexdigest()!=entry['sha256']:
            raise ValueError('input_manifest_hash_mismatch')
        fixture=json.loads(path.read_text())
        result=replay_fixture(fixture,args.policy,cache.get(fixture['run_id']));results.append(result)
        print('replayed '+entry['case_id'],flush=True)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps({'new_model_calls':0,'policy':args.policy,'cases':results},ensure_ascii=False,indent=2))


if __name__=='__main__':main()
