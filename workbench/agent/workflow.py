"""Public query entry point and bounded LangGraph execution order."""

from functools import partial
import re

from langgraph.graph import END, START, StateGraph

from workbench.agent.answering import QueryAnswering
from workbench.agent.context import QueryContext
from workbench.agent.persistence import save_failure, save_result
from workbench.agent.planning import QueryPlanning
from workbench.agent.retrieval import QueryRetrieval
from workbench.agent.runs import claim_run
from workbench.agent.runtime import QueryRuntime, load_spec
from workbench.agent.state import State


def _source_quantities(text):
    pattern = (r"(\d+(?:\.\d+)*)(?:[\s-]*(?:(?P<ms>milliseconds?\b|ms\b|毫秒)"
               r"|(?P<s>seconds?\b|sec\b|s\b|秒钟?)|(?P<min>minutes?\b|min\b|分钟)"
               r"|(?P<h>hours?\b|hr\b|h\b|小时)|(?P<d>days?\b|天)|(?P<nm>N[· .-]?m\b|牛米)))?")
    return [(m.group(1), m.lastgroup) for m in re.finditer(pattern, text, re.I)]


def _reviewed_side_fact(claim, side, review):
    """Keep verified equivalents. Use the original for less constrained wording."""
    from workbench.agent.claim_review import claim_hash
    from workbench.agent.evidence_coverage import OBJECT, FAULT, VERSION, contains, unique_matches

    source = side['quote']
    if (not review or review.get('claim_hash') != claim_hash(claim)
            or review.get('support') != 'supported' or review.get('kind') != 'domain_fact'
            or set(claim.citations) != {side['evidence_id']}
            or not contains(claim.text, side.get('version') or side['object'])
            or not any(match.get('evidence_id') == side['evidence_id'] and match.get('spans')
                       and not match.get('metadata_field') and ' '.join(source.split()) in ' '.join(match['quote'].split())
                       for match in review.get('anchor_matches', []))):
        return None
    if any(set(unique_matches(pattern, claim.text)) - set(unique_matches(pattern, source))
           for pattern in (OBJECT, FAULT, VERSION)):
        return None
    if _source_quantities(claim.text) != _source_quantities(source):
        return None
    # An affirmative review cannot turn an added comparison or a flipped polarity
    # into a same-side proposition.
    comparison = r"\b(?:only version|only release|no other|compared?|than|unlike|whereas|both|longer|shorter)\b|只有|仅有|唯一|独有|相比|更快|更慢|比(?:另一|其他|上一|新|旧|前|后|V\d)"
    negation = r"\b(?:not|never|without|no)\b|n't\b|不(?:必|需要|用|须|再|要求)|无需|禁止"
    if ((not side.get('direct_comparison') and re.search(comparison, claim.text, re.I))
            or bool(re.search(negation, source, re.I)) != bool(re.search(negation, claim.text, re.I))):
        return None
    if re.fullmatch(
            re.escape(side['object']) + r'\s+' + re.escape(side.get('version') or '') + r'\s*的?\s*' +
            re.escape(side.get('fault') or '') + r'\s*复位需要按住\s*(\d+)\s*秒[。.]?', claim.text, re.I
    ) and re.fullmatch(
            re.escape(side['object']) + r'\s+' + re.escape(side.get('version') or '') + r'\s+' +
            re.escape(side.get('fault') or '') + r'\s+reset requires a \d+[- ]second hold[.]?', source, re.I
    ):
        return claim.text
    # When language or modifier structure differs, the full located sentence
    # preserves the checked evidence without guessing whether two scopes agree.
    return source if len(source) <= 4000 else None


def _extract_claim(claim, selected):
    """Map every submitted sentence to a complete, cited source sentence."""
    from workbench.agent.evidence_coverage import sentences
    from workbench.agent.verification import Claim

    citations = set(claim.citations)
    parts = [sentence for _, sentence in sentences(claim.text)]
    rendered, sources = [], []
    for sentence in parts:
        exact = [s for s in selected if s['evidence_id'] in citations
                 and s['quote'].rstrip('.。') == sentence.rstrip('.。')]
        if not exact and len(citations) == len(parts) == 1:
            exact = [s for s in selected if s['evidence_id'] in citations and
                     re.match(re.escape(sentence.rstrip('.。')) + r'\s*[,，]\s*(?:but\s+)?(?:only|仅)', s['quote'], re.I)]
        if not exact:
            return None, []
        sources.extend(exact)
        rendered.append(exact[0]['quote'])
    if not sources or {s['evidence_id'] for s in sources} != citations:
        return None, []
    if all(a.rstrip('.。') == b.rstrip('.。') for a, b in zip(parts, rendered)):
        return claim, sources
    text = ' '.join(rendered)
    return (Claim(text=text, citations=claim.citations), sources) if len(text) <= 4000 else (None, [])


def bind_comparison_answer(state, sides):
    """Bind a final draft, including its user-visible gap text, to local originals."""
    from workbench.agent.claim_review import claim_hash
    from workbench.agent.verification import Answer, Claim

    if not state.get('draft') or not sides or sides[0].get('comparison_kind') == 'not_comparison':
        return state
    answer = Answer.model_validate(state['draft'])
    selected = [s for s in sides if s['status'] == 'selected' and s.get('quote')
                and s['evidence_id'] in state['context']['evidence_ids']]
    verification = dict(state.get('verification', {}))
    reviews = {row['final_index']: row for row in verification.get('final_claim_reviews', [])
               if verification.get('status') == 'model_supported' and 'final_index' in row}
    kept, covered, rejected = [], set(), []
    for index, claim in enumerate(answer.claims):
        if sides[0].get('comparison_kind') == 'comparison_unresolved':
            context_facts = [side['context_fact'] for side in sides if side.get('context_fact')
                             and side['context_fact']['evidence_id'] in state['context']['evidence_ids']]
            fact, _ = _extract_claim(claim, context_facts)
            if fact:
                kept.append(fact)
            else:
                rejected.append(index)
            continue
        fact, matches = _extract_claim(claim, selected)
        if fact:
            kept.append(fact)
            covered.update(s['task_id'] for s in matches)
            continue
        for side in selected:
            safe = _reviewed_side_fact(claim, side, reviews.get(index))
            if safe:
                kept.append(Claim(text=safe, citations=[side['evidence_id']]))
                covered.update(s['task_id'] for s in selected if s is side or
                               (side.get('direct_comparison') and s['evidence_id'] == side['evidence_id']
                                and s['span'] == side['span']))
                break
        else:
            rejected.append(index)
    gaps = []
    for side in sides:
        if side['task_id'] not in covered:
            if not side.get('attribute'):
                gaps.append('尚无法从授权原文确定比较对象及所问属性。')
                break
            label = ' '.join(filter(None, [side.get('object'), side.get('version'), side.get('fault')]))
            gaps.append(f"{label} 的 {side['attribute']} 尚无可发布的完整原文结论。")
    if rejected and not gaps:
        gaps.append('部分主张缺少与所引原句一致的依据。')
    if answer.status == 'partial' and not gaps:
        gaps.append('现有主张仅能部分回答所问内容。')
    final = Answer(status=('refused' if not kept else 'partial' if gaps else 'answered'),
                   claims=kept, missing=list(dict.fromkeys(gaps))[:12])
    positions = {claim_hash(c): i for i, c in enumerate(kept)}
    if 'final_claim_reviews' in verification:
        verification['final_claim_reviews'] = [
            {**row, 'final_index': positions[row['claim_hash']]}
            for row in verification['final_claim_reviews'] if row['claim_hash'] in positions]
    verification.update(decision=final.model_dump(), comparison_binding={
        'covered_versions': sorted({s['version'] for s in sides if s.get('version') and s['task_id'] in covered}),
        'covered_tasks': sorted(covered), 'rejected_claim_indexes': rejected})
    if not kept and verification.get('status') == 'model_supported':
        verification.update(status='failed', refusal_category='core_evidence')
    return {**state, 'draft': final.model_dump(), 'status': final.status, 'verification': verification}


def save_bounded_result(run, state):
    from workbench.agent.evidence_coverage import is_comparison

    if not state.get('draft') or not is_comparison(run.spec.question, (state.get('agent_state') or {}).get('ledger')):
        return save_result(run, state)
    # Rehydrate exact authorized spans at save, including for older checkpoints
    # whose coverage entries contain only the former abbreviated reset quote.
    sides = QueryContext(run, None).coverage_report(state, 'bounded')['sides']
    return save_result(run, bind_comparison_answer(state, sides))


def build_graph(run: QueryRuntime, retrieval: QueryRetrieval, chat, evidence_feedback="off"):
    """Wire nodes without taking ownership of the run's resources."""
    planning = QueryPlanning(run, chat, retrieval)
    context = QueryContext(run, retrieval, evidence_feedback)
    answering = QueryAnswering(run, chat)
    graph = StateGraph(State)
    for name, node in [
        ("prepare", planning.prepare),
        (
            "retrieve",
            retrieval.agent_retrieve
            if run.spec.engine == "agent-v1"
            else retrieval.retrieve,
        ),
        ("supplement", planning.supplement),
        ("context", context.context),
        ("generate", answering.generate),
        ("verify", answering.verify),
        ("save", partial(save_bounded_result if evidence_feedback == "bounded" else save_result, run)),
    ]:
        graph.add_node(name, node)

    chain = [
        START,
        "prepare",
        "retrieve",
        "supplement",
        "context",
        "generate",
        "verify",
        "save",
        END,
    ]
    if run.spec.engine == "agent-v1":
        chain.remove("supplement")
    if run.spec.engine == "agent-v1" and evidence_feedback != "off":
        graph.add_node("evidence_coverage", partial(context.coverage, strategy=evidence_feedback))
        chain.insert(chain.index("generate"), "evidence_coverage")
        if evidence_feedback == "bounded":
            graph.add_node("bounded_feedback", context.bounded_feedback)
            chain.insert(chain.index("generate"), "bounded_feedback")
    for current, following in zip(chain, chain[1:]):
        if current != "supplement":
            graph.add_edge(current, following)
    if run.spec.engine == "legacy":

        def after_supplement(state: State):
            if (
                not state.get("stop")
                and state.get("round", 1) < run.spec.config.max_rounds
            ):
                return "supplement"
            return "context"

        graph.add_conditional_edges(
            "supplement",
            after_supplement,
            {"supplement": "supplement", "context": "context"},
        )
    return graph


def run_query(database, settings, run_id, checkpointer=None):
    """Claim → prepare → retrieve → context → generate → verify → save.

    Legacy retrieval may loop through bounded supplements. Agent retrieval owns
    its controller loop. All nodes exchange checkpointed State updates; no node
    stores intermediate answers or evidence on the runtime.
    """
    token = claim_run(database, run_id)
    if not token:
        return
    run = QueryRuntime(database, settings, run_id, token, load_spec(database, run_id))
    retrieval = None
    try:
        with run.heartbeat():
            retrieval = QueryRetrieval(run)
            try:
                chat = run.provider("chat")
            except Exception as exc:
                save_failure(run, exc)
                return
            # Wiring failures are programming/setup errors: let the worker retry.
            # Provider construction performs no request and supplies explicit deps.
            if run.spec.engine == "agent-v1":
                from workbench.storage.schema import QueryRun
                with database.transaction() as db:
                    evidence_feedback = db.get(QueryRun, run_id).config.get("evidence_feedback", "off")
            else:
                evidence_feedback = "off"
            graph = (build_graph(run, retrieval, chat, evidence_feedback) if evidence_feedback != "off"
                     else build_graph(run, retrieval, chat))
            try:
                compiled = graph.compile(checkpointer=checkpointer)
                cfg = {"configurable": {"thread_id": run_id}, "recursion_limit": 128 if run.spec.config.budget_policy else 24}
                existing = compiled.get_state(cfg) if checkpointer else None
                compiled.invoke(None if existing and existing.values else {}, cfg)
            except Exception as exc:
                save_failure(run, exc)
    finally:
        # Stop/join the heartbeat before closing the cache, including BaseException.
        if retrieval is not None:
            retrieval.close()
