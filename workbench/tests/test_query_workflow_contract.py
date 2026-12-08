"""Offline run_query behavior contracts: real SQL, evidence and graph execution.

Only external retrieval/provider/cache boundaries are replaced. These tests also
run against the pre-extraction workflow, so they do not depend on helper layout.
"""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from workbench.agent.workflow import run_query
from workbench.domain.contracts import (
    QueryScope,
    RetrievalConfig,
    RetrievalHit,
    fingerprint,
)
from workbench.models.providers import ModelError, Provider, ProviderConfig
from workbench.retrieval.lance import LanceStore
from workbench.storage.schema import (
    Chunk,
    ContentBlock,
    Conversation,
    ModelCall,
    QueryRun,
    RetrievalEvent,
    RevisionChunk,
    RunEvent,
    RunEvidence,
    Turn,
    uid,
    utcnow,
)
from workbench.tests.test_media_contracts import media_platform


@pytest.fixture
def query_case(media_platform, monkeypatch):
    database, settings, ids, *_ = media_platform
    monkeypatch.setenv("WORKBENCH_CHAT_BASE_URL", "http://fixture.invalid/v1")
    monkeypatch.setenv("WORKBENCH_CHAT_MODEL", "workflow-contract")
    chunk_id, block_id = uid(), uid()
    source = "ACME-7 reset requires holding the switch for 20 seconds."
    with database.transaction() as db:
        db.add(
            ContentBlock(
                id=block_id,
                document_version_id=ids["v1"],
                content_revision_id=ids["c1"],
                ordinal=0,
                kind="paragraph",
                text=source,
                locator={"line_start": 1, "line_end": 1},
                heading_path=[],
            )
        )
        db.add(
            Chunk(
                id=chunk_id,
                document_version_id=ids["v1"],
                content_revision_id=ids["c1"],
                ordinal=0,
                text=source,
                retrieval_text=source,
                source_spans=[{"block_id": block_id, "start": 0, "end": len(source)}],
            )
        )
        db.flush()
        db.add(RevisionChunk(revision_id=ids["r1"], chunk_id=chunk_id))
    case = SimpleNamespace(
        database=database,
        settings=settings,
        ids=ids,
        evidence_id="E" + chunk_id,
        source=source,
        searches=[],
        calls=[],
        responses={},
        search_error=None,
        search_hook=None,
        chat_hook=None,
        empty=False,
    )
    case.answer = {
        "status": "answered",
        "claims": [{"text": source, "citations": [case.evidence_id]}],
        "missing": [],
    }

    def search(store, scope, query, config, vector, round):
        case.searches.append((query, config.mode, round))
        if case.search_hook:
            case.search_hook()
        if case.search_error:
            raise case.search_error
        if case.empty:
            return []
        return [
            RetrievalHit(
                query_id=fingerprint(query),
                round=round,
                channel="bm25",
                kb_id=ids["kb"],
                index_revision=ids["r1"],
                chunk_id=chunk_id,
                rank=1,
                score=1.0,
                elapsed_ms=0.0,
                config_fingerprint=fingerprint(config.model_dump()),
            )
        ]

    def chat(provider, messages, purpose, json_mode=False):
        # Preserve production admission semantics while substituting model I/O.
        provider.guard()
        case.calls.append((purpose, messages))
        response = case.responses.get(purpose, case.answer)
        if isinstance(response, list):
            response = response.pop(0)
        with database.transaction() as db:
            db.add(
                ModelCall(
                    run_id=provider.run_id,
                    purpose=purpose,
                    config_fingerprint=provider.config.key,
                    request_hash=fingerprint(messages),
                    status="failed" if isinstance(response, Exception) else "succeeded",
                    details={"usage": {"input_tokens": 10, "output_tokens": 5}},
                )
            )
        if case.chat_hook:
            case.chat_hook(purpose)
        if callable(response):response=response(messages)
        if isinstance(response, BaseException):
            raise response
        return response if isinstance(response, str) else json.dumps(response)

    monkeypatch.setattr(LanceStore, "search", search)
    monkeypatch.setattr(Provider, "chat", chat)

    def create(**overrides):
        config = RetrievalConfig(mode="bm25", **overrides)
        rid = uid()
        scope = QueryScope(
            user_id=ids["alice"],
            revisions={ids["kb"]: ids["r1"]},
            permission_epochs={ids["kb"]: 0},
        )
        with database.transaction() as db:
            db.add(
                QueryRun(
                    id=rid,
                    user_id=ids["alice"],
                    conversation_id=ids["conversation"],
                    request_key=rid,
                    question="How to reset ACME-7?",
                    scope=scope.model_dump(),
                    config={
                        "retrieval": config.model_dump(),
                        "providers": {"chat": ProviderConfig.from_env("chat").key},
                    },
                )
            )
            db.flush()
            db.get(Conversation, ids["conversation"]).active_run_id = rid
        case.run_id = rid
        return rid

    def snapshot():
        with database.transaction() as db:
            return SimpleNamespace(
                run=db.get(QueryRun, case.run_id),
                events=list(
                    db.scalars(
                        select(RunEvent)
                        .where(RunEvent.run_id == case.run_id)
                        .order_by(RunEvent.sequence)
                    )
                ),
                retrievals=list(
                    db.scalars(
                        select(RetrievalEvent).where(
                            RetrievalEvent.run_id == case.run_id
                        )
                    )
                ),
                evidence=list(
                    db.scalars(
                        select(RunEvidence).where(RunEvidence.run_id == case.run_id)
                    )
                ),
                turns=list(db.scalars(select(Turn).where(Turn.run_id == case.run_id))),
                conversation=db.get(Conversation, ids["conversation"]),
            )

    case.create, case.snapshot = create, snapshot
    return case


def support_verdict(supported, *, answerability=None):
    from workbench.tests.v3_fixtures import supported_payload
    return lambda messages: supported_payload(json.loads(messages[-1]['content']),supported,answerability=='partial')


def execute(case, **config):
    case.create(**config)
    run_query(case.database, case.settings, case.run_id)
    return case.snapshot()


def test_run_started_records_actual_worker_configuration_revision(query_case, monkeypatch):
    revision = 'a' * 64
    monkeypatch.setenv('WORKBENCH_CONFIG_REVISION', revision)
    saved = execute(query_case)
    started = next(event for event in saved.events if event.kind == 'run_started')
    assert started.payload['execution_config_revision'] == revision


def assert_terminal(saved, status, stop):
    assert (saved.run.status, saved.run.stop_reason) == (status, stop)
    assert saved.run.finished_at is not None
    assert saved.run.lease_token is None and saved.run.lease_expires_at is None
    assert len(saved.turns) == 1
    assert saved.conversation.active_run_id is None
    assert saved.conversation.next_position == 2
    final = saved.events[-1]
    assert final.kind == (
        "final"
        if status in {"answered", "partial", "refused", "no_evidence"}
        else status
    )
    assert final.payload["status"] == status
    assert final.payload["stop_reason"] == stop
    assert final.payload["citations"] == saved.run.citations
    assert [e.sequence for e in saved.events] == list(range(1, len(saved.events) + 1))


def test_answer_persists_original_sources_citations_events_and_idempotent_turn(
    query_case,
):
    """Catches lost save flags, provenance, final event ordering and duplicate turns."""
    c = query_case
    saved = execute(c)
    assert_terminal(saved, "answered", "round_limit")
    assert saved.run.answer == f"{c.source} [{c.evidence_id}]"
    assert saved.run.citations == [c.evidence_id]
    assert saved.run.verification == {
        "status": "not_run",
        "citation_ids": "valid",
        "semantic_support": "unknown",
        "final_claims": c.answer["claims"],
    }
    assert saved.run.context_bundle["evidence_ids"] == [c.evidence_id]
    assert c.source in saved.run.context_bundle["sent_text"]
    assert len(saved.evidence) == 1
    evidence = saved.evidence[0]
    assert evidence.cited and evidence.in_context and evidence.origin == "retrieved"
    assert evidence.payload["excerpt"] == c.source
    assert evidence.payload["document_version_id"] == c.ids["v1"]
    assert [x[0] for x in c.calls] == ["answer"]
    assert len(saved.retrievals) == 1 and saved.retrievals[0].payload["status"] == "ok"
    assert saved.run.usage["tool_calls"] == 1
    assert [x["purpose"] for x in saved.run.usage["calls"]] == ["answer"]
    kinds = [e.kind for e in saved.events]
    assert (
        kinds.index("context_ready")
        < kinds.index("answer_draft")
        < kinds.index("final")
    )
    run_query(c.database, c.settings, c.run_id)
    again = c.snapshot()
    assert len(again.events) == len(saved.events) and len(again.turns) == 1
    assert len(c.calls) == len(c.searches) == 1


def test_empty_retrieval_skips_generation_but_completes_turn(query_case):
    """Catches accidental model calls or skipped persistence with no context."""
    c = query_case
    c.empty = True
    saved = execute(c)
    assert_terminal(saved, "no_evidence", "round_limit")
    assert c.calls == [] and saved.evidence == []
    assert saved.run.citations == []
    assert saved.run.verification == {"status": "not_run", "final_claims": []}
    assert saved.run.context_bundle["evidence_ids"] == []
    assert saved.run.answer == "未找到可用于回答的原文证据。"


def test_reserved_final_answer_budget_skips_rewrite_decompose_rerank_and_followup(
    query_case,
):
    """Catches a moved budget guard consuming the final answer reservation."""
    c = query_case
    saved = execute(
        c, max_model_calls=1, rewrite=True, decompose=True, rerank=True, followup=True
    )
    assert_terminal(saved, "answered", "supplement_model_budget_exhausted")
    assert [x[0] for x in c.calls] == ["answer"]
    preparation = [e.payload for e in saved.events if e.kind == "query_prepared"]
    assert preparation == [
        {"rewrite_accepted": False, "reason": "reserved_final_answer_budget"},
        {"decomposition_accepted": False, "reason": "reserved_final_answer_budget"},
    ]
    assert [e.payload for e in saved.events if e.kind == "rerank_skipped"] == [
        {"reason": "reserved_final_answer_budget"}
    ]


def test_exhausted_model_budget_preserves_context_and_fails_before_provider_io(
    query_case,
):
    c = query_case
    c.create(max_model_calls=1)
    with c.database.transaction() as db:
        db.add(
            ModelCall(
                run_id=c.run_id,
                purpose="earlier",
                config_fingerprint="x",
                request_hash="x",
                status="succeeded",
                details={"usage": {}},
            )
        )
    run_query(c.database, c.settings, c.run_id)
    saved = c.snapshot()
    assert_terminal(saved, "tool_error", "model_call_budget_exceeded")
    assert c.calls == [] and saved.run.context_bundle["evidence_ids"] == [c.evidence_id]
    assert saved.run.verification == {
        "status": "unavailable",
        "error": "model_call_budget_exceeded",
    }


@pytest.mark.parametrize(
    "failure", [ModelError("retrieval_unavailable"), RuntimeError("private detail")]
)
def test_retrieval_error_has_durable_trace_and_no_generation(query_case, failure):
    """Catches swallowed retrieval failures or loss of error trace/code mapping."""
    c = query_case
    c.search_error = failure
    saved = execute(c)
    code = getattr(failure, "code", type(failure).__name__)
    assert_terminal(saved, "tool_error", code)
    assert c.calls == [] and saved.evidence == []
    assert len(saved.retrievals) == 1
    assert saved.retrievals[0].payload["status"] == "error"
    assert saved.retrievals[0].payload["error_code"] == code
    assert saved.retrievals[0].payload["hits"] == []
    result = next(e.payload for e in saved.events if e.kind == "tool_result")
    assert result["admitted"] and result["stop_reason"] == code


@pytest.mark.parametrize(
    "response,code",
    [
        (ModelError("provider_unavailable"), "provider_unavailable"),
    ],
)
def test_generation_failure_cannot_publish_or_cite_a_draft(query_case, response, code):
    c = query_case
    c.responses["answer"] = response
    saved = execute(c)
    assert_terminal(saved, "tool_error", code)
    assert saved.run.answer is None and saved.run.citations == []
    assert saved.run.verification == {"status": "unavailable", "error": code}
    assert saved.evidence[0].in_context and not saved.evidence[0].cited
    assert not any(e.kind == "answer_draft" for e in saved.events)
    assert [x["purpose"] for x in saved.run.usage["calls"]] == ["answer"]


@pytest.mark.parametrize('supported',[True,False])
def test_wrapped_answer_repair_is_revalidated_and_never_trusts_echoed_verdict(query_case,supported):
    c=query_case
    c.responses['verification']=[support_verdict(False), support_verdict(supported)]
    c.responses['answer_repair']={'answer':{**c.answer,'status':'partial'},
                                 'issues':{'supported':True},'context':'untrusted echoed context'}
    saved=execute(c,verify=True,max_model_calls=4)
    assert_terminal(saved,'answered' if supported else 'refused','round_limit')
    assert saved.run.verification['repairs']==1
    assert saved.run.verification['status']==('model_supported' if supported else 'failed')
    verification=[messages for purpose,messages in c.calls if purpose=='verification']
    assert len(verification)==2 and 'untrusted echoed context' not in json.dumps(verification[-1])


def test_malformed_repair_becomes_explicit_refusal_without_publishing_unverified_draft(query_case):
    c=query_case;c.responses['verification']=support_verdict(False)
    c.responses['answer_repair']='not JSON'
    saved=execute(c,verify=True,max_model_calls=4)
    assert_terminal(saved,'refused','repair_invalid_response')
    assert saved.run.citations==[] and saved.run.verification['status']=='failed'


@pytest.mark.parametrize('verdict',[
    {'supported':False,'unsupported_claims':[0],'conflicts':[],'missing':['document identity']},
    'not JSON',
])
def test_bad_or_extended_verification_is_recorded_as_refusal_not_program_failure(query_case,verdict):
    c=query_case;c.responses['verification']=verdict
    saved=execute(c,verify=True,max_model_calls=4)
    assert_terminal(saved,'refused','verification_format_error')
    assert saved.run.citations==[] and saved.run.verification['status']=='failed'
    assert saved.run.verification['repairs']==0
    assert saved.run.verification['recovery']['kind']=='protocol'
    assert [purpose for purpose,_ in c.calls]==['answer','verification','verification']


@pytest.mark.parametrize(
    "verdicts,budget,status,repairs,stop",
    [
        ([True], 4, "answered", None, "round_limit"),
        ([False], 2, "refused", 0, "repair_budget_exhausted"),
        ([False, True], 4, "answered", 1, "round_limit"),
        ([False, False], 4, "refused", 1, "round_limit"),
    ],
)
def test_verification_and_bounded_repair_publish_only_final_claims(
    query_case, verdicts, budget, status, repairs, stop
):
    """Catches inverted verdicts, unbounded repair and stale pre-repair citations."""
    c = query_case
    c.responses["verification"] = [
        support_verdict(value)
        for value in verdicts
    ]
    repaired = {
        "status": "partial",
        "claims": [
            {"text": "Hold the switch for 20 seconds.", "citations": [c.evidence_id]}
        ],
        "missing": ["Reset prerequisites are not provided."],
    }
    c.responses["answer_repair"] = repaired
    saved = execute(c, verify=True, max_model_calls=budget)
    assert_terminal(saved, status, stop)
    verification = saved.run.verification
    assert verification["status"] == (
        "failed" if status == "refused" else "model_supported"
    )
    assert verification.get("repairs") == repairs
    assert verification["human_reviewed"] is False
    expected_calls = ["answer", "verification"] + (
        ["answer_repair", "verification"] if repairs else []
    )
    assert [x[0] for x in c.calls] == expected_calls
    if status == "refused":
        assert saved.run.citations == [] and verification["final_claims"] == []
        assert not saved.evidence[0].cited
        assert verification["result"]["requirements"][0]["status"] != "fulfilled"
    else:
        claims = repaired["claims"] if repairs else c.answer["claims"]
        assert verification["final_claims"] == claims
        assert saved.run.citations == [c.evidence_id] and saved.evidence[0].cited
        assert claims[0]["text"] in saved.run.answer


@pytest.mark.parametrize("when", ["before", "retrieval", "generation"])
def test_cancellation_fences_publication_and_clears_lease(query_case, when):
    c = query_case
    c.create()

    def cancel(*args):
        with c.database.transaction() as db:
            db.get(QueryRun, c.run_id).cancel_requested = True

    if when == "before":
        cancel()
    elif when == "retrieval":
        c.search_hook = cancel
    else:
        c.chat_hook = cancel
    run_query(c.database, c.settings, c.run_id)
    saved = c.snapshot()
    assert_terminal(
        saved,
        "cancelled",
        "user_cancelled_before_execution" if when == "before" else "cancelled",
    )
    assert saved.run.citations == [] and saved.run.answer is None
    assert not any(e.cited for e in saved.evidence)
    assert len(c.calls) == int(when == "generation")
    assert len(c.searches) == int(when != "before")


def test_deadline_uses_first_started_event_on_resumed_run(query_case):
    """Catches resetting the deadline when a worker takes over an expired lease."""
    c = query_case
    c.create(deadline_seconds=10)
    with c.database.transaction() as db:
        db.add(
            RunEvent(
                run_id=c.run_id,
                sequence=1,
                kind="run_started",
                payload={},
                created_at=utcnow() - timedelta(seconds=30),
            )
        )
    run_query(c.database, c.settings, c.run_id)
    saved = c.snapshot()
    assert_terminal(saved, "tool_error", "run_deadline_exceeded")
    assert c.calls == [] and c.searches == []


def test_checkpoint_resume_does_not_repeat_completed_retrieval(query_case):
    """Catches dropping thread_id/checkpointer or passing {} instead of resume None."""
    from langgraph.checkpoint.memory import InMemorySaver

    c = query_case
    c.create()
    c.responses["answer"] = SystemExit("synthetic worker interruption")
    checkpoint = InMemorySaver()
    with pytest.raises(SystemExit):
        run_query(c.database, c.settings, c.run_id, checkpoint)
    interrupted = c.snapshot()
    assert interrupted.run.status == "running"
    assert interrupted.run.context_bundle["evidence_ids"] == [c.evidence_id]
    assert len(interrupted.retrievals) == 1 and interrupted.turns == []
    with c.database.transaction() as db:
        db.get(QueryRun, c.run_id).lease_expires_at = utcnow() - timedelta(seconds=1)
    c.responses["answer"] = c.answer
    run_query(c.database, c.settings, c.run_id, checkpoint)
    saved = c.snapshot()
    assert_terminal(saved, "answered", "round_limit")
    assert len(c.searches) == len(saved.retrievals) == 1
    assert [e.payload["resumed"] for e in saved.events if e.kind == "run_started"] == [
        False,
        True,
    ]


def test_tool_budget_rejects_graph_before_opening_external_store(
    query_case, monkeypatch
):
    """Catches charging tool cost after dispatch instead of before external I/O."""
    from workbench.graph.store import GraphStore

    c = query_case
    opened = []
    monkeypatch.setattr(GraphStore, "__init__", lambda self: opened.append(True))
    saved = execute(c, graph=True, max_tool_calls=1)
    assert_terminal(saved, "tool_error", "tool_budget_exceeded")
    assert opened == [] and c.calls == [] and len(c.searches) == 1
    assert saved.run.usage["tool_calls"] == 1
    results = [e.payload for e in saved.events if e.kind == "tool_result"]
    assert results[-1]["tool"] == "search_graph"
    assert results[-1]["admitted"] is False
    assert results[-1]["stop_reason"] == "tool_budget_exceeded"


def test_scope_revocation_during_generation_rejects_draft(query_case):
    """Catches missing reauthorization between a slow model call and publication."""
    from workbench.storage.schema import KnowledgeBase

    c = query_case

    def revoke(purpose):
        with c.database.transaction() as db:
            db.get(KnowledgeBase, c.ids["kb"]).permission_epoch += 1

    c.chat_hook = revoke
    saved = execute(c)
    assert_terminal(saved, "scope_invalid", "scope_invalid")
    assert saved.run.answer is None and saved.run.citations == []
    assert saved.run.verification == {"status": "unavailable", "error": "scope_invalid"}
    assert not any(e.kind == "answer_draft" for e in saved.events)
    assert not saved.evidence[0].cited


def test_lost_lease_cannot_complete_another_workers_run(query_case):
    """Catches an exception handler overwriting a newer worker's lease/state."""
    c = query_case

    def take_over(purpose):
        with c.database.transaction() as db:
            db.get(QueryRun, c.run_id).lease_token = "new-worker-lease"

    c.chat_hook = take_over
    saved = execute(c)
    assert saved.run.status == "running" and saved.run.lease_token == "new-worker-lease"
    assert saved.run.finished_at is None and saved.run.answer is None
    assert saved.turns == [] and saved.run.citations == []
    assert not any(
        e.kind in {"final", "tool_error", "answer_draft"} for e in saved.events
    )


@pytest.mark.parametrize(
    "outcome", ["success", "retrieval_failure", "generation_failure", "interrupted"]
)
def test_cache_and_background_heartbeat_are_closed_on_every_exit(
    query_case, monkeypatch, outcome
):
    """Catches dropping cleanup on errors/BaseException during runtime extraction."""
    from threading import Thread
    import workbench.cache.retrieval as cache_module

    c = query_case
    caches, background = [], []

    class FakeCache:
        status = "miss"

        def __init__(self, url):
            self.closed = False
            self.status = "miss"
            self.entries = {}
            caches.append(self)

        def key(self, *args):
            return repr(args)

        def get(self, key):
            return self.entries.get(key)

        def put(self, key, value):
            self.entries[key] = value

        def close(self):
            self.background_alive_on_close = any(
                thread.is_alive() for thread in background
            )
            self.closed = True

    real_start = Thread.start

    def start(thread):
        if thread.daemon:
            background.append(thread)
        return real_start(thread)

    for method in ("__init__", "key", "get", "put", "close"):
        monkeypatch.setattr(
            cache_module.RetrievalCache, method, getattr(FakeCache, method)
        )
    monkeypatch.setattr(Thread, "start", start)
    if outcome == "retrieval_failure":
        c.search_error = ModelError("retrieval_unavailable")
    elif outcome == "generation_failure":
        c.responses["answer"] = ModelError("provider_unavailable")
    elif outcome == "interrupted":
        c.responses["answer"] = SystemExit("synthetic worker interruption")
    c.create(cache=True)
    if outcome == "interrupted":
        with pytest.raises(SystemExit):
            run_query(c.database, c.settings, c.run_id)
    else:
        run_query(c.database, c.settings, c.run_id)
        expected = {
            "success": ("answered", "round_limit"),
            "retrieval_failure": ("tool_error", "retrieval_unavailable"),
            "generation_failure": ("tool_error", "provider_unavailable"),
        }[outcome]
        assert_terminal(c.snapshot(), *expected)
    assert len(caches) == 1 and caches[0].closed
    assert not caches[0].background_alive_on_close
    assert background and all(not thread.is_alive() for thread in background)


def test_graph_store_closes_after_error_and_keeps_durable_graph_trace(
    query_case, monkeypatch
):
    from workbench.graph.store import GraphStore

    c = query_case
    stores = []

    def initialize(store):
        store.closed = False
        stores.append(store)

    def search(*args):
        raise ModelError("graph_unavailable")

    monkeypatch.setattr(GraphStore, "__init__", initialize)
    monkeypatch.setattr(GraphStore, "search", search)
    monkeypatch.setattr(
        GraphStore, "close", lambda store: setattr(store, "closed", True)
    )
    saved = execute(c, graph=True)
    assert_terminal(saved, "tool_error", "graph_unavailable")
    assert len(stores) == 1 and stores[0].closed
    assert c.calls == []
    traces = {row.channel: row.payload for row in saved.retrievals}
    assert set(traces) == {"bm25", "graph"}
    assert traces["bm25"]["status"] == "ok"
    assert traces["graph"]["status"] == "error"
    assert traces["graph"]["error_code"] == "graph_unavailable"


@pytest.mark.parametrize("accepted", [True, False])
def test_rewrite_safety_and_decomposition_drive_retrieval_but_keep_original_answer_question(
    query_case, accepted
):
    """Catches changed protected-token safety or passing rewritten legacy question to generation."""
    c = query_case
    original = "How to reset ACME-7?"
    rewritten = original + " safely" if accepted else "How to reset a device?"
    queries = [original, "ACME-7 safely"]
    c.responses["query_rewrite"] = rewritten
    c.responses["query_decomposition"] = {"kind": "compound", "queries": queries}
    saved = execute(c, rewrite=True, decompose=True)
    assert_terminal(saved, "answered", "round_limit")
    assert [x[0] for x in c.calls] == ["query_rewrite", "query_decomposition", "answer"]
    assert [x[0] for x in c.searches] == queries
    prepared = [e.payload for e in saved.events if e.kind == "query_prepared"]
    assert prepared[0]["rewrite_accepted"] is accepted
    assert prepared[0]["query"] == (rewritten if accepted else original)
    assert prepared[1]["decomposition_accepted"] is True
    assert c.calls[1][1][-1]["content"] == (rewritten if accepted else original)
    generation = json.loads(c.calls[-1][1][-1]["content"])
    assert generation["question"] == original
    assert saved.run.usage["tool_calls"] == 2
    assert len(saved.evidence) == 1 and saved.run.citations == [c.evidence_id]


@pytest.mark.parametrize(
    "plan,tool_limit,stop",
    [
        ({"action": "none", "missing_facts": []}, 6, "evidence_sufficient"),
        (
            {
                "action": "hybrid",
                "query": "How to reset ACME-7?",
                "missing_facts": ["prerequisites"],
            },
            6,
            "repeated_query",
        ),
        (
            {
                "action": "graph",
                "query": "ACME-7 prerequisites",
                "missing_facts": ["prerequisites"],
            },
            6,
            "tool_not_enabled",
        ),
        (
            {
                "action": "hybrid",
                "query": "ACME-7 prerequisites",
                "missing_facts": ["prerequisites"],
            },
            1,
            "supplement_tool_budget_exhausted",
        ),
    ],
)
def test_followup_stop_conditions_preserve_initial_evidence(
    query_case, plan, tool_limit, stop
):
    """Catches lost supplement stop routing or discarding already retrieved evidence."""
    c = query_case
    c.responses["evidence_check"] = plan
    saved = execute(c, followup=True, max_tool_calls=tool_limit)
    assert_terminal(saved, "answered", stop)
    assert [x[0] for x in c.calls] == ["evidence_check", "answer"]
    assert len(c.searches) == len(saved.retrievals) == 1
    assert saved.run.citations == [c.evidence_id]
    assert saved.evidence[0].cited and saved.evidence[0].in_context
    supplement = next(e.payload for e in saved.events if e.kind == "supplement_plan")
    assert supplement["action"] == plan["action"] and supplement["round"] == 1
    assert supplement["missing_facts"] == plan["missing_facts"]


def test_cache_initialization_failure_joins_started_heartbeat(query_case, monkeypatch):
    """Resource fix: original workflow leaked its heartbeat before entering try/finally.

    The exception still propagates and leaves durable state recoverable. Fake
    thread start/join prevents the intentionally broken baseline leaking a real
    daemon when this regression is checked against the original implementation.
    """
    from threading import Thread
    from workbench.cache.retrieval import RetrievalCache

    c = query_case
    started, joined = [], []
    monkeypatch.setattr(Thread, "start", lambda thread: started.append(thread))
    monkeypatch.setattr(
        Thread, "join", lambda thread, timeout=None: joined.append(thread)
    )

    def unavailable(cache, url):
        raise RuntimeError("synthetic cache initialization failure")

    monkeypatch.setattr(RetrievalCache, "__init__", unavailable)
    c.create(cache=True)
    with pytest.raises(RuntimeError, match="synthetic cache initialization failure"):
        run_query(c.database, c.settings, c.run_id)
    assert started and joined == started
    saved = c.snapshot()
    assert saved.run.status == "running" and saved.run.finished_at is None
    assert saved.turns == [] and c.calls == [] and c.searches == []


def test_graph_wiring_failure_propagates_without_terminalizing_run(
    query_case, monkeypatch
):
    """Preserve wiring exception boundaries while closing formerly leaked resources."""
    from threading import Thread

    from langgraph.graph import StateGraph

    from workbench.cache.retrieval import RetrievalCache

    c = query_case
    lifecycle = []
    monkeypatch.setattr(Thread, "start", lambda thread: lifecycle.append("started"))
    monkeypatch.setattr(
        Thread, "join", lambda thread, timeout=None: lifecycle.append("joined")
    )
    monkeypatch.setattr(
        RetrievalCache, "__init__", lambda cache, url: lifecycle.append("cache_opened")
    )
    monkeypatch.setattr(
        RetrievalCache, "close", lambda cache: lifecycle.append("cache_closed")
    )

    def fail_wiring(graph, *args, **kwargs):
        raise RuntimeError("synthetic wiring failure")

    monkeypatch.setattr(StateGraph, "add_node", fail_wiring)
    c.create(cache=True)
    with pytest.raises(RuntimeError, match="synthetic wiring failure"):
        run_query(c.database, c.settings, c.run_id)
    saved = c.snapshot()
    assert saved.run.status == "running" and saved.run.finished_at is None
    assert saved.run.lease_token is not None
    assert saved.turns == [] and c.calls == [] and c.searches == []
    assert [event.kind for event in saved.events] == ["run_started"]
    assert lifecycle == ["started", "cache_opened", "joined", "cache_closed"]


@pytest.mark.parametrize('response',[
    {'action':'none','query':'','missing_facts':[],'question':{'evidence':'echo'}},
    'not JSON',
    ModelError('chat_output_truncated'),
])
def test_invalid_followup_preserves_evidence_and_continues_verified_answer(query_case,response):
    c=query_case;c.responses['evidence_check']=response
    c.responses['verification']=support_verdict(True)
    saved=execute(c,followup=True,verify=True,max_model_calls=4)
    assert_terminal(saved,'answered','followup_invalid_response')
    assert saved.run.citations==[c.evidence_id]
    assert saved.run.verification['status']=='model_supported'
    assert any(e.kind=='supplement_plan' and e.payload.get('error')=='followup_invalid_response' for e in saved.events)


@pytest.mark.parametrize('response',['not JSON',ModelError('chat_output_truncated'),
    {'status':'answered','claims':[{'text':'unsupported','citations':['Eforeign']}]}])
def test_invalid_initial_answer_becomes_explicit_refusal(query_case,response):
    c=query_case;c.responses['answer']=response
    saved=execute(c)
    assert_terminal(saved,'refused','round_limit' if isinstance(response,dict) else 'answer_invalid_response')
    assert saved.run.citations==[]
    assert saved.run.verification['status']==('not_needed' if isinstance(response,dict) else 'failed')
    assert saved.evidence[0].in_context and not saved.evidence[0].cited


@pytest.mark.parametrize('purpose',['answer','evidence_check'])
@pytest.mark.parametrize('kind',['scope','program'])
def test_provider_non_output_errors_are_not_degraded(query_case,purpose,kind):
    from workbench.domain.scope import ScopeError
    c=query_case
    c.responses[purpose]=ScopeError('source_unavailable') if kind=='scope' else ValueError('provider_program_error')
    saved=execute(c,followup=purpose=='evidence_check')
    assert saved.run.status not in {'answered','partial','refused'}
    assert saved.run.stop_reason not in {'answer_invalid_response','followup_invalid_response'}
    assert saved.run.citations==[]


@pytest.mark.parametrize('response',['not JSON',ModelError('chat_output_truncated'),
    {'findings':[{'task_id':'foreign','status':'missing'}]}])
def test_bad_task_assessment_preserves_sources_and_verifies_answer(query_case,response):
    c=query_case
    c.responses['task_plan']={'tasks':[{'task_id':'t1','question_template':'How to reset ACME-7?'}]}
    c.responses['task_assessment']=response
    c.responses['verification']=support_verdict(True)
    saved=execute(c,task_planning=True,verify=True,max_model_calls=8)
    assert_terminal(saved,'answered','assessment_invalid_response')
    assert saved.run.verification['status']=='model_supported'
    assert saved.run.citations==[c.evidence_id]


def test_deadline_after_verification_preserves_supported_subset(query_case, monkeypatch):
    import time
    import workbench.agent.runtime as runtime

    c = query_case
    c.responses['answer'] = {**c.answer, 'claims': [*c.answer['claims'],
        {'text': 'Invented duration.', 'citations': [c.evidence_id]}]}
    def verifier(messages):
        from workbench.tests.v3_fixtures import supported_payload
        result=supported_payload(json.loads(messages[-1]['content']),partial=True)
        result['claims'][1]['support']='unsupported'
        return result
    c.responses['verification']=verifier

    def expire(purpose):
        if purpose == 'verification':
            monkeypatch.setattr(runtime, 'time', SimpleNamespace(time=lambda: time.time() + 3600))

    c.chat_hook = expire
    saved = execute(c, verify=True, max_model_calls=4)
    assert saved.run.status == 'partial'
    assert saved.run.verification['final_claims'] == c.answer['claims']
    assert saved.run.citations == [c.evidence_id]


def test_expired_deadline_does_not_bypass_revoked_scope(query_case, monkeypatch):
    import time
    import workbench.agent.runtime as runtime
    from workbench.storage.schema import KnowledgeBase

    c = query_case
    c.responses['verification'] = support_verdict(True)

    def expire_and_revoke(purpose):
        if purpose == 'verification':
            monkeypatch.setattr(runtime, 'time', SimpleNamespace(time=lambda: time.time() + 3600))
            with c.database.transaction() as db:
                kb = db.get(KnowledgeBase, c.ids['kb'])
                kb.permission_epoch += 1

    c.chat_hook = expire_and_revoke
    saved = execute(c, verify=True, max_model_calls=4)
    assert saved.run.status == 'scope_invalid'
    assert saved.run.citations == []
