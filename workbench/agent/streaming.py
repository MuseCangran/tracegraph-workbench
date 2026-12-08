"""Durable, versioned draft events; final content is always authoritative."""
import time
from dataclasses import dataclass, replace

from sqlalchemy import select
from workbench.agent.runs import event, require_run
from workbench.storage.schema import RunEvent


@dataclass(frozen=True)
class DraftState:
    run_id: str
    draft_version: int = 0
    sequence: int = 0
    text: str = ''
    final: bool = False
    interrupted: bool = False


def reduce_draft(state, incoming):
    if incoming.get('run_id') != state.run_id or incoming.get('sequence',0) <= state.sequence or state.final or state.interrupted:
        return state
    kind = incoming['kind']
    version = incoming.get('draft_version',state.draft_version)
    if version < state.draft_version: return state
    if kind == 'draft_reset':
        return replace(state,draft_version=version,sequence=incoming['sequence'],text='')
    if kind == 'draft_delta':
        text = state.text if version == state.draft_version else ''
        return replace(state,draft_version=version,sequence=incoming['sequence'],text=text+incoming['text'])
    if kind == 'final':
        return replace(state,draft_version=version,sequence=incoming['sequence'],text=incoming.get('answer') or '',final=True)
    if kind in {'cancelled','tool_error','scope_invalid'}:
        return replace(state,sequence=incoming['sequence'],interrupted=True)
    return state


def stream_draft(context, provider, messages, flush_chars=256, flush_seconds=0.1):
    def emit(kind,payload):
        with context.database.transaction() as db:
            require_run(db,context.run_id,context.token)
            event(db,context.run_id,kind,{'draft_version':version,**payload})
    with context.database.transaction() as db:
        require_run(db,context.run_id,context.token)
        previous=list(db.scalars(select(RunEvent).where(RunEvent.run_id==context.run_id,
            RunEvent.kind.in_(['draft_reset','draft_delta']))))
    version=max((e.payload.get('draft_version',0) for e in previous),default=0)+1
    # Reset before replaying a completed provider receipt. Unknown calls never replay.
    reset_emitted = False
    text,buffer='', ''
    flushed=time.monotonic()
    try:
        for delta in provider.stream_chat(messages):
            with context.database.transaction() as db:
                require_run(db,context.run_id,context.token)
            if not reset_emitted:
                emit('draft_reset',{'reason':'generation_started' if not previous else 'received_response_replay'})
                reset_emitted = True
            text+=delta.text; buffer+=delta.text
            if buffer and (len(buffer)>=flush_chars or time.monotonic()-flushed>=flush_seconds):
                emit('draft_delta',{'text':buffer});buffer='';flushed=time.monotonic()
        if buffer: emit('draft_delta',{'text':buffer})
    except BaseException:
        # Preserve received text as incomplete; cancellation/lease loss forbids new events.
        if buffer:
            try: emit('draft_delta',{'text':buffer})
            except Exception: pass
        raise
    return text


def finalize_draft(db, run_id, final_text):
    rows=db.scalars(select(RunEvent).where(RunEvent.run_id==run_id,
        RunEvent.kind.in_(['draft_delta','draft_reset'])).order_by(RunEvent.sequence))
    state=DraftState(run_id=run_id)
    for row in rows:
        state=reduce_draft(state,{'kind':row.kind,**row.payload})
    if state.draft_version and state.text != (final_text or ''):
        event(db,run_id,'draft_reset',{'draft_version':state.draft_version+1,'reason':'finalization_replaced_draft'})
