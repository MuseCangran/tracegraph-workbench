"""Score immutable saved answers with Ragas; preflight is offline by default."""

import argparse
import asyncio
import importlib.metadata
import json
import math
import os
from collections import Counter
from pathlib import Path

from workbench.evaluation.files import identity, read_rows, sha, unique, write
from workbench.evaluation.benchmark import batch_signature, requested_config, saved_source_unit
from workbench.evaluation.comparison import PROTOCOL_VERSION, metric_applicability, applicability_flags, metric_record

from workbench.evaluation.scoring_view import build_scoring_view, VIEW_VERSION
from workbench.evaluation.reference_alignment import ReferenceAlignmentMetric, PROMPT as ALIGNMENT_PROMPT, PROTOCOL_VERSION as V4_VERSION

from workbench.evaluation.judge_provider import (judge_configuration, vertex_endpoint,
    vertex_access_token, vertex_payload, vertex_response)
from workbench.models.request_budget import add_chat_thinking

V4_METRICS = ("faithfulness", "reference_alignment", "context_precision", "context_recall")
METRICS = ("faithfulness", "factual_correctness", "context_precision", "context_recall")
SCORABLE = {"answered", "partial", "refused", "no_evidence"}


def validate_samples(rows):
    if not rows:
        raise ValueError("empty_samples")
    unique(rows, "case_id")
    signatures = set()
    for row in rows:
        if row["schema"] != "ragas-run-v1":
            raise ValueError("unsupported_sample_schema")
        for key in ["user_input", "response", "reference", "sent_text"]:
            if not isinstance(row[key], str):
                raise ValueError("invalid_" + key)
        contexts = row["retrieved_contexts"]
        if not isinstance(contexts, list) or any(
            not isinstance(c, str) for c in contexts
        ):
            raise ValueError("invalid_contexts")
        bundle=row['source_run'].get('context_bundle') or {}
        if bundle.get('renderer') in {'source-path-groups-v2','source-path-groups-v3'}:
            evidence={e['evidence_id']:e for e in row['raw_retrieval']['evidence']}
            expected=[saved_source_unit(evidence[eid]) for eid in bundle['evidence_ids']]
            valid=contexts==expected and all(unit in row['sent_text'] for unit in contexts)
        else:
            valid='\n'.join(contexts)==row['sent_text']
        if not valid or sha(row['sent_text']) != row['sent_text_hash']:
            raise ValueError("model_context_hash_mismatch")
        original = row["source_run"]
        if (
            row["response"] != (original.get("answer") or "")
            or row["user_input"] != original["question"]
            or row["status"] != original["status"]
            or row["run_id"] != original["id"]
            or row["scope"] != original["scope"]
            or row["config"] != original["config"]
            or row["sent_text"]
            != (original.get("context_bundle") or {}).get("sent_text", "")
        ):
            raise ValueError("sample_differs_from_original_run")
        signatures.add(identity([row['dataset_id'],row['strategy'],batch_signature(row)]))
    if len(signatures) != 1:
        raise ValueError("mixed_dataset_strategy_scope_or_provider")


def skip_reason(row, metric, protocol_version=PROTOCOL_VERSION):
    if protocol_version==V4_VERSION and metric in {"faithfulness","reference_alignment"}:
        if row["status"] not in SCORABLE:return "application_failure"
        view=build_scoring_view(row)
        if view["availability"]!="available":return view["availability"]
        if metric=="faithfulness" and not view["claims"]:return "no_factual_claims"
    reason=metric_applicability(row,metric,PROTOCOL_VERSION)
    if reason:return reason
    if row["status"] not in SCORABLE:
        return "application_failure"
    if row["expected_status"] in {"refused", "no_evidence"}:
        return "no_answer_case_report_status_separately"
    if (
        metric in {"faithfulness", "factual_correctness"}
        and not row["response"].strip()
    ):
        return "empty_response"
    if metric != "faithfulness" and not row["reference"].strip():
        return "missing_reference"
    if metric != "factual_correctness" and not row["retrieved_contexts"]:
        return "empty_actual_context"
    return None


def summarize(results):
    summary = {
        "total": len(results),
        "run_statuses": dict(Counter(r["status"] for r in results)),
        "metrics": {},
    }
    for name in dict.fromkeys(name for r in results for name in r["metrics"]):
        records = [metric_record(r["metrics"][name]) for r in results]
        values = [m["value"] for m in records if m["state"] == "scored"]
        assessed=[m["assessment"] for m in records if m["state"]=="assessed"]
        summary["metrics"][name] = {
            "assessed":len(assessed),"categories":dict(Counter(a["matches"] for a in assessed)),
            "mean": sum(values) / len(values) if values else None,
            "valid": len(assessed) if name=="reference_alignment" else len(values),
            "kind":"categorical" if name=="reference_alignment" else "numeric",
            "total": len(records),
            "states": dict(Counter(m["state"] for m in records)),
            "reasons": dict(
                Counter(m.get("reason") for m in records if m.get("reason"))
            ),
        }
    negatives = [
        r for r in results if r["expected_status"] in {"refused", "no_evidence"}
    ]
    positives = [r for r in results if r["expected_status"] in {"answered", "partial"}]
    summary["no_answer_status"] = {
        "count": len(negatives),
        "refused_or_no_evidence": sum(
            r["status"] in {"refused", "no_evidence"} for r in negatives
        ),
        "note": "status-only, pooled-corpus labels and semantic refusal require review",
    }
    summary["answerable_status"] = {
        "count": len(positives),
        "refused_or_no_evidence": sum(
            r["status"] in {"refused", "no_evidence"} for r in positives
        ),
    }
    recalls = [
        r["context_document_recall"]
        for r in results
        if r.get("context_document_recall") is not None and r["status"] in SCORABLE
    ]
    summary["context_document_recall"] = {
        "mean": sum(recalls) / len(recalls) if recalls else None,
        "valid": len(recalls),
        "note": "document-level only, not necessary-fact-group coverage",
    }
    return summary


def make_metrics(llm, protocol_version=PROTOCOL_VERSION):
    # Pin the supported legacy SingleTurnSample API. No default LLM/embedding factory.
    from ragas.metrics import (
        FactualCorrectness,
        Faithfulness,
        LLMContextPrecisionWithReference,
        LLMContextRecall,
    )

    result = {
        "faithfulness": Faithfulness(llm=llm),
        "factual_correctness": FactualCorrectness(llm=llm, mode="f1"),
        "context_precision": LLMContextPrecisionWithReference(llm=llm),
        "context_recall": LLMContextRecall(llm=llm),
    }

    if protocol_version==V4_VERSION:
        result.pop("factual_correctness")
        result["reference_alignment"]=ReferenceAlignmentMetric(llm)
    return result


def make_judge(config, secret, output):
    import httpx
    from langchain_core.outputs import Generation, LLMResult
    from ragas.llms import BaseRagasLLM
    from ragas.run_config import RunConfig

    class BudgetExceeded(RuntimeError):
        pass

    class BoundedJudge(BaseRagasLLM):
        def __init__(self):
            super().__init__(
                run_config=RunConfig(max_retries=1, timeout=config["timeout"])
            )
            self.calls = len(list((output / "calls").glob("*.request.json")))
            self.request_lock = asyncio.Lock()
            self.receipts = {}
            self.empty_claim_receipts = []
            self.shared_failure = any(json.loads(p.read_text()).get('http_status') in {401,403,429}
                                      for p in (output/'calls').glob('*.error.json'))
            for path in sorted((output / 'calls').glob('*.request.json')):
                record = json.loads(path.read_text())
                if 'request' in record:
                    self.receipts[record.get('request_key', identity(record['request']))] = path.name.removesuffix('.request.json')

        def generate_text(self, *args, **kwargs):
            raise RuntimeError("synchronous_judge_not_supported")

        def is_finished(self, result):
            return result.llm_output["finish_reason"] == "stop"

        def inspect_claims(self, text, call_id):
            try:parsed=json.loads(text)
            except (ValueError,TypeError):return
            if isinstance(parsed,dict) and parsed.get('claims')==[]:
                self.empty_claim_receipts.append(call_id)

        async def agenerate_text(
            self, prompt, n=1, temperature=None, stop=None, callbacks=None
        ):
            # Ragas may schedule submetrics concurrently. Serialize admission so
            # identical in-flight prompts cannot become duplicate paid requests.
            async with self.request_lock:
                return await self._generate_once(prompt, n, temperature, stop, callbacks)

        async def _generate_once(self, prompt, n, temperature, stop, callbacks):
            if n != 1:
                raise ValueError("multiple_completions_not_budgeted")
            prompt_text = prompt.to_string()
            if len(prompt_text.encode()) > config["max_input_bytes"]:
                raise ValueError("judge_input_size_limit")
            payload = {
                "model": config["model"],
                "messages": [{"role": "user", "content": prompt_text}],
                "temperature": 0,
                "max_tokens": config["max_output_tokens"],
            }
            is_vertex = config.get('provider') == 'vertex'
            url = vertex_endpoint(config) if is_vertex else config['base_url'] + '/chat/completions'
            if is_vertex:
                payload = vertex_payload(config, prompt_text, stop)
            else:
                add_chat_thinking(payload, config['base_url'], config.get('enable_thinking'))
            if stop and not is_vertex:
                payload["stop"] = stop
            if config.get('request_policy'):
                from workbench.models.request_budget import measure_request
                limits=config['purpose_limits']
                if not is_vertex and limits.get('thinking_budget_supported'):payload['thinking_budget']=limits['thinking_budget']
                manifest=measure_request(payload,limits)
                if not manifest['allowed']:raise ValueError('judge_input_size_limit')
            request_key = identity({'url':url,'request':payload}) if is_vertex else identity(payload)
            if request_key in self.receipts:
                receipt = output / 'calls' / (self.receipts[request_key]+'.response.json')
                if not receipt.exists():
                    raise BudgetExceeded('prior_judge_outcome_unknown_requires_review')
                saved = json.loads(receipt.read_text())
                self.inspect_claims(saved['content'],self.receipts[request_key])
                return LLMResult(generations=[[Generation(text=saved['content'])]],
                                 llm_output={'finish_reason':saved['finish_reason']})
            if self.shared_failure:raise BudgetExceeded('shared_provider_failure_requires_review')
            if self.calls >= config["max_calls"]:
                raise BudgetExceeded("judge_call_budget_exhausted")
            token = await asyncio.to_thread(vertex_access_token, config) if is_vertex else secret
            self.calls += 1
            call_id = f"{self.calls:08d}"
            write(
                output / "calls" / (call_id + ".request.json"),
                {"request": payload, **({"request_key":request_key,"endpoint":url} if is_vertex else {}), "status": "started_usage_unknown_until_response",
                 **({"request_manifest":manifest} if config.get("request_policy") else {})},
            )
            self.receipts[request_key] = call_id
            try:
                async with httpx.AsyncClient(
                    timeout=config["timeout"], trust_env=False, follow_redirects=False
                ) as client:
                    response = await client.post(
                        url,
                        json=payload,
                        headers={"Authorization": "Bearer " + token} if token else {},
                    )
                    response.raise_for_status()
                    data = response.json()
                if is_vertex:
                    received = vertex_response(data)
                else:
                    choice = data["choices"][0]
                    received = {"content":choice["message"]["content"], "usage":data.get("usage"),
                                "finish_reason":choice.get("finish_reason")}
                text = received["content"]
                if not isinstance(text, str) or not text.strip():
                    raise ValueError("empty_judge_response")
                write(
                    output / "calls" / (call_id + ".response.json"),
                    received,
                )
                self.inspect_claims(text,call_id)
                return LLMResult(
                    generations=[[Generation(text=text)]],
                    llm_output={"finish_reason": received["finish_reason"]},
                )
            except BaseException as exc:
                status=getattr(getattr(exc,'response',None),'status_code',None)
                if status in {401,403,429}:self.shared_failure=True
                write(
                    output / "calls" / (call_id + ".error.json"),
                    {"error_type": type(exc).__name__, "usage": None, "http_status":status},
                )
                raise

    return BoundedJudge()


async def score(rows, output, judge, metrics, protocol_hash, protocol_version=PROTOCOL_VERSION):
    from ragas import SingleTurnSample
    from ragas.run_config import RunConfig

    for metric in metrics.values():
        metric.init(RunConfig(max_retries=1, timeout=judge.run_config.timeout))
    results = []
    for row in rows:
        key = identity(row)
        path = output / "rows" / (key + ".json")
        if path.exists():
            results.append(json.loads(path.read_text()))
            continue
        result = {
            k: row[k]
            for k in [
                "case_id",
                "run_id",
                "status",
                "expected_status",
                "dataset_id",
                "strategy",
            ]
        }
        result.update(
            {
                "sample_hash": key,
                "protocol_hash": protocol_hash,
                "protocol_version": protocol_version,
                "applicability_flags": applicability_flags(row),
                "metrics": {},
                "context_document_recall": row.get("context_document_recall"),
            }
        )
        view=build_scoring_view(row) if protocol_version==V4_VERSION else None
        if view is not None:result["scoring_view"]=view
        sample = SingleTurnSample(
            user_input=row["user_input"],
            response=view["factual_response"] if view is not None else row["response"],
            reference=row["reference"],
            retrieved_contexts=row["retrieved_contexts"],
        )
        for name, metric in metrics.items():
            reason = skip_reason(row, name, protocol_version)
            if reason:
                result["metrics"][name] = {
                    "value": None,
                    "state": "skipped",
                    "reason": reason,
                }
                continue
            checkpoint = output / "metric-checkpoints" / (key + "-" + name + ".json")
            if checkpoint.exists():
                result["metrics"][name] = json.loads(checkpoint.read_text())
                continue
            empty_before=len(judge.empty_claim_receipts)
            try:
                if name=="reference_alignment":
                    record=await metric.assess(view)
                else:
                    value = float(
                        await metric.single_turn_ascore(
                            sample, timeout=judge.run_config.timeout
                        )
                    )
                    record = (
                        {"value": value, "state": "scored"}
                        if math.isfinite(value) and 0 <= value <= 1
                        else {
                            "value": None,
                            "state": "failed",
                            "reason": "non_finite_or_out_of_range_score",
                        }
                    )
            except Exception as exc:
                # Do not persist exception text that may contain endpoint credentials/payloads.
                record = {
                    "value": None,
                    "state": "failed",
                    "reason": type(exc).__name__,
                }
            if name=='factual_correctness' and len(judge.empty_claim_receipts)>empty_before:
                record['applicability']='empty_claim_decomposition_requires_review'
                record['empty_claim_receipts']=judge.empty_claim_receipts[empty_before:]
            write(checkpoint, record)
            result["metrics"][name] = record
        write(path, result)
        results.append(result)
        print(
            f"scored records {len(results)}/{len(rows)}; judge attempts {judge.calls}",
            flush=True,
        )
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--samples", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--protocol",choices=[PROTOCOL_VERSION,V4_VERSION],default=PROTOCOL_VERSION)
    p.add_argument("--execute", action="store_true")
    p.add_argument("--resume", action="store_true")
    p.add_argument(
        "--max-calls",
        type=int,
        default=0,
        help="Required positive total judge HTTP attempt budget for execute",
    )
    p.add_argument("--max-output-tokens", type=int, default=2048)
    p.add_argument("--request-policy",choices=["usability-v1"])
    p.add_argument("--max-input-bytes", type=int, default=120000)
    p.add_argument("--timeout", type=int, default=90)
    p.add_argument('--enable-thinking', choices=['omit', 'true', 'false'], default='omit',
                   help='Explicit provider thinking switch, recorded in the judge protocol')
    a = p.parse_args()
    rows = read_rows(a.samples)
    validate_samples(rows)
    if not a.execute:
        print(
            json.dumps(
                {
                    "mode": "preflight_only_no_model_calls",
                    "samples": len(rows),
                    "eligible_by_metric": {
                        m: sum(skip_reason(r, m,a.protocol) is None for r in rows) for m in (V4_METRICS if a.protocol==V4_VERSION else METRICS)
                    },
                    "human_reviewed": sum(
                        r.get("human_reviewed") is True for r in rows
                    ),
                },
                indent=2,
            )
        )
        return
    if min(a.max_calls, a.max_output_tokens, a.max_input_bytes, a.timeout) < 1:
        p.error("execute requires positive budgets")
    # Disable Ragas analytics and ambient tracing before importing the package.
    os.environ["RAGAS_DO_NOT_TRACK"] = "true"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    os.environ["LANGSMITH_TRACING"] = "false"
    try:
        config = judge_configuration(os.environ)
    except ValueError as exc:
        p.error(str(exc))
    config.update(max_calls=a.max_calls, max_output_tokens=a.max_output_tokens,
                  max_input_bytes=a.max_input_bytes, timeout=a.timeout)
    if config.get('provider') != 'vertex':
        config['temperature'] = 0
    elif a.enable_thinking != 'omit':
        p.error('Vertex uses RAGAS_JUDGE_THINKING_LEVEL; omit --enable-thinking')
    if a.request_policy:
        from workbench.domain.budgets import purpose_limits
        config.update(request_policy=a.request_policy,purpose_limits=purpose_limits({},'judge'))
    if a.enable_thinking != 'omit':
        config['enable_thinking'] = a.enable_thinking == 'true'
    version = importlib.metadata.version("ragas")
    if version != "0.4.3":
        raise ValueError("use_pinned_ragas_0.4.3_environment")
    if not a.resume:
        a.output.mkdir(parents=True, exist_ok=False, mode=0o700)
    elif not (a.output / "manifest.json").is_file():
        raise ValueError("resume_manifest_missing")
    import fcntl

    lock_fd = os.open(a.output / ".lock", os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        judge = make_judge(config, os.environ.get("RAGAS_JUDGE_API_KEY", ""), a.output)
        metrics = make_metrics(judge,a.protocol)
        prompts = {
            name: {
                k: {"template": v.to_string(), "language": v.language}
                for k, v in m.get_prompts().items()
            }
            for name, m in metrics.items()
        }
        protocol = {
            "version": a.protocol,
            "ragas": version,
            "prompts": prompts,
            "judge": {k: v for k, v in config.items() if k != "max_calls"},
            "metrics": list(metrics),
            "reference_policy": "first_upstream_answer_preserve_all_alternatives",
        }
        if a.protocol==V4_VERSION:
            protocol.update(scoring_view_version=VIEW_VERSION,reference_alignment_prompt=ALIGNMENT_PROMPT)
        manifest = {
            "samples_sha256": sha(a.samples.read_bytes()),
            "dataset_id": rows[0]["dataset_id"],
            "strategy": rows[0]["strategy"],
            "case_ids": [r["case_id"] for r in rows],
            "reference_fingerprint": identity(
                [
                    {
                        k: r.get(k)
                        for k in [
                            "case_id",
                            "user_input",
                            "reference",
                            "reference_answers",
                            "expected_status",
                            "gold_evidence",
                            "human_reviewed",
                        ]
                    }
                    for r in sorted(rows, key=lambda item: item["case_id"])
                ]
            ),
            "scope": rows[0]["scope"],
            "rag_config": requested_config(rows[0]['config']),
            "protocol": protocol,
            "protocol_hash": identity(protocol),
            "max_calls": a.max_calls,
        }
        if a.resume:
            if json.loads((a.output / "manifest.json").read_text()) != manifest:
                raise ValueError("resume_inputs_or_judge_protocol_changed")
        else:
            write(a.output / "manifest.json", manifest)
        results = asyncio.run(
            score(rows, a.output, judge, metrics, manifest["protocol_hash"],a.protocol)
        )
        summary = summarize(results)
        summary["judge_http_attempts_including_interrupted"] = judge.calls
        for name, value, lines in [
            ("scores.jsonl", results, True),
            ("summary.json", summary, False),
        ]:
            path = a.output / name
            if not path.exists():
                write(path, value, lines=lines)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    finally:
        os.close(lock_fd)


if __name__ == "__main__":
    main()
