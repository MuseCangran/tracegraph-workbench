"""One durable admission/result boundary for all five source tools."""
import time
from pydantic import ValidationError
from sqlalchemy import select

from workbench.agent import media_tools
from workbench.agent.runs import event, require_run
from workbench.agent.tool_contracts import ACTION, ToolResult
from workbench.domain.contracts import Evidence, fingerprint
from workbench.domain.evidence import hydrate, resolve_run_source
from workbench.domain.scope import ScopeError
from workbench.media.store import MediaError
from workbench.models.providers import ModelError
from workbench.storage.schema import ModelCall, QueryRun, RunEvent, RunEvidence, uid


def _search(context, action):
    adapter = context.search_text if action.name == 'search_text' else context.search_graph
    if adapter is None: raise ModelError('tool_unavailable')
    hits = adapter(action.query, context.retrieval_round)
    evidence = []
    with context.database.transaction() as db:
        for hit in hits:
            evidence.append(hydrate(db, context.scope, hit.chunk_id, hit.kb_id, [hit.channel],hit.graph_paths).model_dump())
    return dict(evidence=evidence,data={'hits':[h.model_dump() for h in hits]})


def _source(context, action):
    with context.database.transaction() as db:
        db.info['asset_root'] = context.settings.asset_root
        row = db.get(RunEvidence,(context.run_id,action.evidence_id))
        if not row: raise ScopeError('source_unavailable')
        current = resolve_run_source(db,context.scope,row.payload)
    return dict(evidence=[current])


REGISTRY = {'read_image':media_tools.read_image,'query_table':media_tools.query_table,
    'read_source':_source,'search_text':_search,'search_graph':_search}


def feedback_receipt(db, context, operation_id, parsed):
    """Use the SQL intent and receipts to fence uncertain calls on takeover."""
    events = list(db.scalars(select(RunEvent).where(
        RunEvent.run_id == context.run_id,
        RunEvent.kind.in_(['feedback_search_intent', 'tool_started', 'tool_result']),
    ).order_by(RunEvent.sequence)))
    operation = {row.kind: row.payload for row in events if row.payload.get('operation_id') == operation_id}
    intent = operation.get('feedback_search_intent')
    if (not intent or intent['action_hash'] != fingerprint(parsed.model_dump())
            or intent['deadline'] != context.deadline or intent['round'] != context.retrieval_round):
        raise ScopeError('feedback_intent_mismatch')
    receipt = operation.get('tool_result')
    if receipt is not None:
        db.info['asset_root'] = context.settings.asset_root
        evidence = []
        for eid in receipt['evidence_ids']:
            row = db.get(RunEvidence, (context.run_id, eid))
            if row is None:
                raise ScopeError('source_unavailable')
            evidence.append(resolve_run_source(db, context.scope, row.payload))
        return ToolResult.model_validate({
            **{key: value for key, value in receipt.items() if key in ToolResult.model_fields},
            'evidence': evidence,
            'data': {'hits': receipt['hits'], 'receipt_reused': True},
        })
    if started := operation.get('tool_started'):
        return ToolResult(tool_call_id=started['tool_call_id'], action_step=started['action_step'],
                          status='error', stop_reason='feedback_outcome_unknown')
    return None


def feedback_blocked(db, run, context, query, rows):
    """Check a pending first send against committed usage under the query run lock."""
    from workbench.agent.budget import has_finalization_room
    from workbench.agent.controller import available_tool_names

    searches = [row.payload for row in rows if row.payload['tool'] in {'search_text', 'search_graph'}]
    normalized = ' '.join(query.casefold().split())
    if any(' '.join(call['arguments']['query'].casefold().split()) == normalized for call in searches):
        return 'repeated_query'
    if max(context.retrieval_round, len(searches) + 1) > context.limits.max_search_rounds:
        return 'search_round_limit'
    if max(context.action_step, len(rows)) >= context.limits.max_actions:
        return 'action_limit'
    if sum(row.payload['cost'] for row in rows) + context.tool_cost > context.limits.max_tool_calls:
        return 'tool_budget_exceeded'
    if not has_finalization_room(db, run, int(context.config.mode != 'bm25')):
        return 'reserved_final_answer_budget'
    if 'search_text' not in available_tool_names(db, context.scope, context.config, run.config['providers']):
        return 'text_tool_unavailable'
    if time.time() >= context.deadline:
        return 'run_deadline_exceeded'
    return None


def execute_tool(context, action, *, operation_id=None):
    started = time.monotonic()
    call_id = uid()
    name = action.get('name','invalid') if isinstance(action,dict) else action.name
    step = context.action_step
    admitted = False
    try:
        try: parsed = ACTION.validate_python(action)
        except ValidationError: raise ModelError('invalid_tool_arguments') from None
        with context.database.transaction() as db:
            db.scalar(select(QueryRun).where(QueryRun.id==context.run_id).with_for_update())
            run = require_run(db,context.run_id,context.token)
            # Reject caller/context drift; authorization always comes from the pinned run.
            if run.scope != context.scope.model_dump(): raise ScopeError('scope_invalid')
            if operation_id is not None:
                receipt = feedback_receipt(db, context, operation_id, parsed)
                if receipt is not None:
                    return receipt
            rows = list(db.scalars(select(RunEvent).where(RunEvent.run_id==context.run_id,RunEvent.kind=='tool_started')))
            if operation_id is not None:
                blocked = feedback_blocked(db, run, context, parsed.query, rows)
                if blocked:
                    return ToolResult(tool_call_id=call_id, action_step=step, status='unavailable',
                                      stop_reason=blocked, data={'admitted': False})
            if time.time() >= context.deadline: raise ModelError('run_deadline_exceeded')
            spent = sum(e.payload['cost'] for e in rows)
            if spent+context.tool_cost > context.limits.max_tool_calls: raise ModelError('tool_budget_exceeded')
            if name == 'read_image' and sum(e.payload.get('tool')=='read_image' for e in rows) >= (context.agent_config.max_vision_calls if context.agent_config else 4):
                raise ModelError('vision_call_budget_exceeded')
            step = len(rows)+1
            event(db,context.run_id,'tool_started',dict(tool=name,cost=context.tool_cost,total=spent+context.tool_cost,action_step=step,
                tool_call_id=call_id,request_key=fingerprint(parsed.model_dump()),arguments=parsed.model_dump(),
                **({'operation_id':operation_id} if operation_id is not None else {})))
        admitted = True
        payload = REGISTRY[name](context,parsed)
        if time.time() >= context.deadline: raise ModelError('run_deadline_exceeded')
        with context.database.transaction() as db:
            require_run(db,context.run_id,context.token)
            # Reauthorize sources after the external call, before saving any output.
            db.info['asset_root'] = context.settings.asset_root
            evidence = [Evidence.model_validate(e) for e in payload.get('evidence',[])]
            for item in evidence:
                resolve_run_source(db,context.scope,item.model_dump())
                row = db.get(RunEvidence,(context.run_id,item.evidence_id))
                if row is None:
                    db.add(RunEvidence(run_id=context.run_id,evidence_id=item.evidence_id,payload=item.model_dump(mode='json'),origin='retrieved'))
            payload['evidence'] = [e.model_dump(mode='json') for e in evidence]
            calls=list(db.scalars(select(ModelCall).where(ModelCall.run_id==context.run_id)))
        result = ToolResult(tool_call_id=call_id, action_step=step, evidence_ids=[e.evidence_id for e in evidence],
            usage={'model_calls_total':len(calls),'unknown_usage_calls':sum(c.details.get('usage') is None for c in calls)}, **payload)
    except Exception as exc:
        code = getattr(exc,'code',None)
        if not code:
            code = str(exc) if isinstance(exc,(ValueError,MediaError)) and not isinstance(exc,ValidationError) else type(exc).__name__
        result = ToolResult(tool_call_id=call_id, action_step=step, status='unavailable' if isinstance(exc,(ScopeError,MediaError)) else 'error',stop_reason=code)
    result = result.model_copy(update={'duration_ms':(time.monotonic()-started)*1000})
    # Result contains no provider body, paths or credentials. A stale executor cannot publish.
    with context.database.transaction() as db:
        run=db.scalar(select(QueryRun).where(QueryRun.id==context.run_id).with_for_update())
        if run and run.lease_token == context.token:
            payload = {**result.model_dump(mode='json', exclude={'evidence','observations','data'}),
                       'tool': name, 'admitted': admitted}
            if operation_id is not None and admitted:
                payload.update(operation_id=operation_id, hits=result.data.get('hits', []))
            event(db,context.run_id,'tool_result',payload)
    context.action_step=max(context.action_step,step)
    return result
