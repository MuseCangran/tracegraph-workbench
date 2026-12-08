"""Collect authenticated application runs without leaking gold labels into requests."""

import argparse
import json
import os
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from workbench.domain.contracts import AgentConfig, RetrievalConfig
from workbench.evaluation.files import identity, read_rows, sha, unique, write

TERMINAL = {
    "answered",
    "partial",
    "refused",
    "no_evidence",
    "not_indexed",
    "scope_invalid",
    "tool_error",
    "cancelled",
}
STRATEGIES = {
    "Specialized-adaptive": {"profile":"standard","max_model_calls":14,"max_tool_calls":12,"max_rounds":3,"adaptive_routing":True,"graph_strategy":"proposition_ppr_beam","selection_strategy":"task_path_coverage","task_planning":True,"verify":True,"source_verification":True},
    "OG": {"profile":"standard","graph_strategy":"og_domain","selection_strategy":"og_reference"},
    "KG2-organized": {"profile":"standard","graph_strategy":"og_domain","selection_strategy":"task_path_coverage","seed_expansion":True,"graph_organization":"kg2_mst"},
    "OG-budget": {"profile":"standard","graph_strategy":"og_domain","selection_strategy":"og_budgeted"},
    "Prop": {"profile":"standard","graph_strategy":"proposition_ppr_beam","selection_strategy":"task_path_coverage"},
    "Path": {"profile":"standard","graph_strategy":"relational_path","selection_strategy":"task_path_coverage"},
    "Specialized": {"rerank":True,"profile":"standard","max_model_calls":14,"max_tool_calls":12,"max_rounds":3,"graph_strategy":"proposition_ppr_beam","selection_strategy":"task_path_coverage","task_planning":True,"verify":True,"source_verification":True},
    "D": {"mode": "dense"},
    "H": {"mode": "hybrid"},
    "HR": {"mode": "hybrid", "rerank": True},
    "HG": {"mode": "hybrid", "graph": True},
    "HRG": {"mode": "hybrid", "rerank": True, "graph": True},
    "HRG-Q": {"mode": "hybrid", "rerank": True, "graph": True, "followup": True},
}


def config_for(name, model_budget=None, matched_legacy_budget=False, deadline_seconds=None, budget_policy=None):
    config = RetrievalConfig(**{
        "mode": "hybrid",
        "top_k": 20,
        "rrf_k": 60,
        "graph": False,
        "rerank": False,
        "followup": False,
        "rewrite": False,
        "decompose": False,
        "adjacent": False,
        "verify": False,
        "cache": False,
        "context_tokens": 6000,
        "max_model_calls": 6,
        "max_tool_calls": 6,
        "max_rounds": 2,
        "deadline_seconds": 120,
        **STRATEGIES[name],
    }).model_dump()
    if budget_policy:
        from workbench.domain.budgets import resolve_budget
        limits=resolve_budget(budget_policy,'standard','legacy')
        config.update({k:v for k,v in limits.items() if k in RetrievalConfig.model_fields})
    if model_budget is not None:
        config["max_model_calls"] = model_budget
    if matched_legacy_budget:
        config.update(max_model_calls=6,max_tool_calls=6,max_rounds=2,deadline_seconds=120)
    if deadline_seconds is not None:
        config['deadline_seconds'] = deadline_seconds
    return RetrievalConfig.model_validate(config).model_dump()


def agent_config_for(engine, profile='standard', budget_policy=None, model_budget=None, deadline_seconds=None):
    if engine == 'legacy':
        return None
    if engine != 'agent-v1':
        raise ValueError('unknown_evaluation_engine')
    values={'profile':profile}
    if budget_policy:values['budget_policy']=budget_policy
    if model_budget is not None:values['max_model_calls']=model_budget
    if deadline_seconds is not None:values['deadline_seconds']=deadline_seconds
    return AgentConfig.model_validate(values).model_dump()


def request_body(case, plan, batch_id):
    """Only user inputs and frozen execution policy cross the answer boundary."""
    return {'question':case['question'],'kb_ids':[plan['kb_id']],
            'config':plan['config'],'engine':plan.get('engine','legacy'),
            'agent_config':plan.get('agent_config'),
            'request_key':identity([batch_id,case['case_id']]),
            **({'document_ids':plan['document_ids']} if plan.get('document_ids') else {}),
            **({'source_manifest_id':plan['source_manifest_id']} if plan.get('source_manifest_id') else {})}


def assert_engine_identity(run, plan):
    actual=run['config']
    if (actual.get('engine','legacy')!=plan.get('engine','legacy') or
            actual.get('agent_config')!=plan.get('agent_config')):
        raise ValueError('engine_config_mismatch')


def assert_input_scope(run, plan):
    scope=run['scope']
    if (scope.get('document_ids',[])!=plan.get('document_ids',[]) or
            scope.get('source_manifest_id')!=plan.get('source_manifest_id')):
        raise ValueError('run_input_scope_mismatch')


def assert_agent_trace(run, diagnostics):
    engine=run['config'].get('engine','legacy')
    if engine!='agent-v1':return {'engine':engine,'outcome':'legacy'}
    events=diagnostics.get('execution_events',[])
    decisions=[e.get('payload',{}) for e in events if e.get('kind')=='agent_decision']
    observations=[e for e in events if e.get('kind')=='agent_observation']
    stopped=[e.get('payload',{}) for e in events if e.get('kind')=='agent_stopped']
    outcome='decision_and_observation'
    if not observations:
        if not stopped or stopped[-1].get('action_step')!=0:
            raise ValueError('agent_execution_trace_missing')
        if decisions and decisions[-1].get('action') in {'stop','answer'}:
            outcome='stopped_without_tool'
        elif stopped[-1].get('reason') and run.get('status') in {'tool_error','refused','no_evidence','partial'}:
            outcome='controller_stopped_before_observation' if decisions else 'controller_stopped_before_decision'
        else:
            raise ValueError('agent_execution_trace_missing')
    elif not decisions:
        raise ValueError('agent_execution_trace_missing')
    return {'engine':engine,'decision_observed':bool(decisions),
            'observation_observed':bool(observations),'outcome':outcome}


def load_dataset(path):
    manifest = json.loads((path / "manifest.json").read_text())
    for name, expected in manifest["artifacts"].items():
        if Path(name).name != name or sha((path / name).read_bytes()) != expected:
            raise ValueError("dataset_artifact_mismatch")
    return manifest, read_rows(path / "cases.jsonl"), read_rows(path / "corpus.jsonl")


def saved_source_unit(e):
    from types import SimpleNamespace
    from workbench.retrieval.context import source_text
    value=SimpleNamespace(**{'source_kind':'text','observations':[],'table_result':{},**e})
    return f"[{e['evidence_id']}] {e['document_name']}\n{source_text(value)}\n"


def sample_from_run(case, run, diagnostics, corpus, dataset_id, strategy):
    if run["question"] != case["question"] or run["status"] not in TERMINAL:
        raise ValueError("question_mismatch_or_nonterminal_run")
    bundle = run.get("context_bundle") or {}
    if diagnostics.get("context_bundle", {}) != bundle:
        raise ValueError("context_snapshot_mismatch")
    evidence = unique(diagnostics.get("evidence", []), "evidence_id")
    units, selected = [], []
    for eid in bundle.get("evidence_ids", []):
        e = evidence[eid]
        if not e["in_context"]:
            raise ValueError("evidence_context_flag_mismatch")
        units.append(saved_source_unit(e))
        selected.append(e)
    sent = bundle.get("sent_text", "")
    if bundle.get("renderer") in {"source-path-groups-v2","source-path-groups-v3"}:
        # Path navigation belongs to the saved renderer; never rebuild with legacy flat ordering.
        valid = all(unit in sent for unit in units) and sha(sent) == bundle.get("sent_text_hash")
    else:
        valid = "\n".join(units) == sent and (not sent or sha(sent) == bundle.get("sent_text_hash"))
    if not valid:
        raise ValueError("actual_model_context_not_reconstructable")
    filenames = {d["upload_filename"]: d["doc_id"] for d in corpus}
    # Match only stable generated upload filenames, never fuzzy titles.
    mapped = [filenames.get(e["document_name"]) for e in selected]
    unmapped = [e["evidence_id"] for e, doc in zip(selected, mapped) if doc is None]
    gold = set(case["gold_doc_ids"])
    return {
        "schema": "ragas-run-v1",
        "dataset_id": dataset_id,
        "case_id": case["case_id"],
        "strategy": strategy,
        "run_id": run["id"],
        "status": run["status"],
        "expected_status": case["expected_status"],
        "user_input": case["question"],
        "response": run.get("answer") or "",
        "reference": case["reference_answer"],
        "reference_answers": case.get("reference_answers", []),
        "retrieved_contexts": units,
        "sent_text": sent,
        "sent_text_hash": sha(sent),
        "reference_contexts": [d["body"] for d in corpus if d["doc_id"] in gold],
        "context_doc_ids": mapped,
        "unmapped_evidence_ids": unmapped,
        "context_document_recall": len(gold & set(mapped)) / len(gold)
        if gold and not unmapped
        else None,
        "human_reviewed": case.get("human_reviewed", False),
        "scope": run["scope"],
        "config": run["config"],
        "usage": run.get("usage"),
        "citations": run.get("citations", []),
        "raw_retrieval": diagnostics,
        "gold_evidence": case["gold_evidence"],
        "source_run": run,
    }


def batch_signature(row):
    """Freeze requested policy and providers; adaptive effective profiles may differ."""
    return identity({"scope": row["scope"], "config": requested_config(row['config'])})


def requested_config(config):
    return {'providers':config.get('providers'),'engine':config.get('engine','legacy'),
            'agent_config':config.get('agent_config'),
            'retrieval':config.get('requested_retrieval',config['retrieval'])}


def endpoint(value):
    url = urlsplit(value)
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError("explicit_clean_base_url_required")
    return value.rstrip("/")


def select_cases(cases, split, limit, case_id=None):
    selected=sorted((c for c in cases if split is None or c['split']==split),key=lambda c:c['case_id'])
    if case_id is not None:
        selected=[c for c in selected if c['case_id']==case_id]
        if len(selected)!=1:raise ValueError('case_not_in_split_or_duplicate')
        return selected
    return selected[:limit] if limit else selected


def assert_run_integrity(run):
    reason=run.get('stop_reason') or (run.get('verification') or {}).get('error') or ''
    if (run['status'] in {'scope_invalid','not_indexed'} or
            reason in {'ValueError','KeyError','AssertionError'} or
            any(part in reason for part in ['hash_mismatch','scope_invalid','source_outside_scope','source_unavailable','revision_changed'])):
        raise ValueError('shared_scope_or_index_integrity_failure')


def _main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--strategy", choices=STRATEGIES, default="H")
    p.add_argument("--engine", choices=["legacy","agent-v1"], default="legacy")
    p.add_argument("--agent-profile", choices=["fast","standard","deep"], default="standard")
    p.add_argument("--split", help="Exact upstream split; omitted means all")
    p.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Number of cases; 0 selects all matching cases",
    )
    p.add_argument("--base-url", default="http://127.0.0.1:8020")
    p.add_argument("--kb-id")
    p.add_argument("--document-id", action="append", default=[])
    p.add_argument("--source-manifest-id")
    p.add_argument('--case-id', help='One exact case in the unchanged source dataset')
    p.add_argument('--expected-revision', help='Required active revision; reject changes before submission or resume')
    p.add_argument("--budget-policy", choices=["usability-v1"])
    p.add_argument("--model-budget", type=int, help="Per-run request ceiling; use 6 for matched legacy/new comparisons")
    p.add_argument("--matched-legacy-budget", action="store_true", help="Fix every strategy to 6 model/6 tool/2 round/120s ceilings")
    p.add_argument('--deadline-seconds', type=int, help='Explicit per-question deadline, recorded in batch policy')
    p.add_argument("--batch-model-budget", type=int, help="Required execute ceiling covering every selected run at its request maximum")
    p.add_argument(
        "--run-map", type=Path, help="Read existing runs only: JSON case_id -> run_id"
    )
    p.add_argument(
        "--execute",
        action="store_true",
        help="Allow new RAG runs/model calls; otherwise plan only",
    )
    p.add_argument("--resume", action="store_true")
    p.add_argument("--wait-seconds", type=int, default=180)
    a = p.parse_args()
    if a.limit < 0 or a.wait_seconds < 1:
        p.error("limit must be nonnegative; wait must be positive")
    manifest, cases, corpus = load_dataset(a.dataset)
    cases = select_cases(cases,a.split,a.limit,a.case_id)
    if not cases:
        p.error("no matching cases (standards corpus needs reviewed questions)")
    run_map = json.loads(a.run_map.read_text()) if a.run_map else None
    if run_map is not None and any(c["case_id"] not in run_map for c in cases):
        p.error("run-map must cover every selected case")
    plan = {
        "dataset_id": manifest["dataset_id"],
        "cases": [c["case_id"] for c in cases],
        "strategy": a.strategy,
        "engine": a.engine,
        "agent_config": agent_config_for(a.engine,a.agent_profile,a.budget_policy,a.model_budget,a.deadline_seconds),
        "config": config_for(a.strategy, a.model_budget, a.matched_legacy_budget, a.deadline_seconds, a.budget_policy),
        "batch_model_budget": a.batch_model_budget,
        "kb_id": a.kb_id,
        **({"document_ids":sorted(set(a.document_id))} if a.document_id else {}),
        **({"source_manifest_id":a.source_manifest_id} if a.source_manifest_id else {}),
        "base_url": endpoint(a.base_url),
        "run_map": run_map,
    }
    if a.expected_revision:plan['expected_revision']=a.expected_revision
    if not a.execute and run_map is None:
        print(
            json.dumps(
                {"mode": "plan_only_no_network", **plan}, ensure_ascii=False, indent=2
            )
        )
        return
    if run_map is None and not a.kb_id:
        p.error("--kb-id required for new runs")
    if run_map is None and (a.batch_model_budget is None or a.batch_model_budget < len(cases) * (plan["agent_config"] or plan["config"])["max_model_calls"]):
        p.error("--batch-model-budget must cover cases × per-run request ceiling; otherwise use plan-only")
    cookie = os.environ.get("RAG_BENCH_SESSION", "")
    if not cookie:
        p.error("RAG_BENCH_SESSION required; use your own authenticated session cookie")
    import httpx

    with httpx.Client(
        base_url=plan["base_url"],
        cookies={"graphrag_session": cookie},
        headers={"X-Requested-With": "GraphRAG"},
        timeout=30,
        follow_redirects=False,
        trust_env=False,
    ) as client:

        def get(route):
            r = client.get(route)
            r.raise_for_status()
            return r.json()

        if a.expected_revision and run_map is None:
            if get(f'/api/knowledge-bases/{a.kb_id}/indexes')['active_revision']!=a.expected_revision:
                raise ValueError('published_revision_changed')

        if a.resume:
            batch = json.loads((a.output / "batch.json").read_text())
            if batch["plan"] != plan:
                raise ValueError("resume_plan_changed")
        else:
            a.output.mkdir(parents=True, exist_ok=False, mode=0o700)
            revision = (
                get(f"/api/knowledge-bases/{a.kb_id}/indexes")["active_revision"]
                if run_map is None
                else None
            )
            if run_map is None and not revision:
                raise ValueError("knowledge_base_not_published")
            batch = {"plan": plan, "batch_id": uuid.uuid4().hex, "revision": revision}
            write(a.output / "batch.json", batch)
        if a.expected_revision and batch['revision']!=a.expected_revision:
            raise ValueError('batch_revision_mismatch')
        collected = []
        frozen = None
        for case in cases:
            key = sha(case["case_id"])[:32]
            result_path = a.output / "rows" / (key + ".json")
            if result_path.exists():
                row = json.loads(result_path.read_text())
            else:
                pointer = a.output / "run-ids" / (key + ".json")
                if pointer.exists():
                    rid = json.loads(pointer.read_text())["run_id"]
                elif run_map is not None:
                    rid = run_map[case["case_id"]]
                    write(pointer, {"run_id": rid})
                else:
                    if (
                        get(f"/api/knowledge-bases/{a.kb_id}/indexes")[
                            "active_revision"
                        ]
                        != batch["revision"]
                    ):
                        raise ValueError("published_revision_changed")
                    body = request_body(case,plan,batch['batch_id'])
                    # No references, expected answers or gold evidence in this request.
                    response = client.post("/api/runs", json=body)
                    response.raise_for_status()
                    rid = response.json()["run_id"]
                    write(pointer, {"run_id": rid})
                until = time.monotonic() + a.wait_seconds
                while True:
                    run = get(f"/api/runs/{rid}")
                    if run["status"] in TERMINAL:
                        break
                    if time.monotonic() >= until:
                        raise TimeoutError("run_still_pending_resume_same_batch")
                    time.sleep(1)
                assert_run_integrity(run)
                assert_engine_identity(run,plan)
                diagnostics=get(f"/api/runs/{rid}/retrieval")
                trace_receipt=assert_agent_trace(run,diagnostics)
                row = sample_from_run(
                    case,
                    run,
                    diagnostics,
                    corpus,
                    manifest["dataset_id"],
                    a.strategy,
                )
                row["engine_validation"]=trace_receipt
                if run["config"].get("requested_retrieval", run["config"]["retrieval"]) != plan["config"]:
                    raise ValueError("strategy_config_mismatch")
                if run_map is None and run["scope"]["revisions"] != {
                    a.kb_id: batch["revision"]
                }:
                    raise ValueError("run_revision_mismatch")
                write(result_path, row)
            assert_input_scope(row["source_run"],plan)
            assert_engine_identity(row["source_run"],plan)
            assert_agent_trace(row["source_run"],row["raw_retrieval"])
            signature = batch_signature(row)
            if frozen is not None and frozen != signature:
                raise ValueError("batch_scope_or_provider_config_changed")
            frozen = signature
            collected.append(row)
            print(f"{len(collected)}/{len(cases)} {row['status']}", flush=True)
        target = a.output / "samples.jsonl"
        if not target.exists():
            write(target, collected, lines=True)
        elif read_rows(target) != collected:
            raise ValueError("existing_samples_mismatch")
    print("Saved original runs and exact contexts; no judge calls.")


def main():
    import httpx
    try:
        return _main()
    except (TimeoutError,httpx.TransportError):
        # The durable batch/request key and run pointer are the recovery token.
        # Never start a fresh batch after an unknown HTTP outcome.
        raise SystemExit(75) from None


if __name__ == "__main__":
    main()
