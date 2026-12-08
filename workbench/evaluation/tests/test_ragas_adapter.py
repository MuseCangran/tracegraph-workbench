"""Real pinned Ragas code + synthetic HTTP transport; NOT a quality benchmark."""

import asyncio
import json
import os

import httpx
import pytest

os.environ["RAGAS_DO_NOT_TRACK"] = "true"
os.environ["LANGSMITH_TRACING"] = "false"

from workbench.evaluation.files import write
from workbench.evaluation.ragas_runner import make_judge, make_metrics, score, summarize
from workbench.tests.test_benchmark_data import sample


@pytest.fixture
def synthetic_http(monkeypatch):
    # OpenAI 2.x defines httpx client subclasses during import; load Ragas before
    # replacing AsyncClient with the synthetic transport factory.
    __import__("ragas")
    seen = []

    def handler(request):
        assert request.url.host in {"synthetic.invalid", "ark.cn-beijing.volces.com"}
        payload = json.loads(request.content)
        prompt = payload["messages"][0]["content"]
        seen.append(payload)
        if '"classifications"' in prompt:
            data = {
                "classifications": [
                    {"statement": "a", "reason": "fixture", "attributed": 1}
                ]
            }
        elif '"verdict"' in prompt and '"statements"' in prompt:
            data = {
                "statements": [{"statement": "a", "reason": "fixture", "verdict": 1}]
            }
        elif '"claims"' in prompt:
            data = {"claims": [] if 'EMPTY_PHRASE' in prompt else ["a"]}
        elif '"verdict"' in prompt:
            data = {"reason": "fixture", "verdict": 1}
        else:
            data = {"statements": ["a"]}
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": json.dumps(data)}, "finish_reason": "stop"}
                ],
                "usage": {"total_tokens": 10},
            },
        )

    original = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )
    return seen


def cfg(max_calls=50):
    return {
        "base_url": "http://synthetic.invalid/v1",
        "model": "synthetic-not-a-model",
        "timeout": 10,
        "max_calls": max_calls,
        "max_input_bytes": 120000,
        "max_output_tokens": 256,
    }


def test_actual_ragas_four_metrics_and_checkpoint_resume(tmp_path, synthetic_http):
    judge = make_judge(cfg(), "synthetic-private-key", tmp_path)
    metrics = make_metrics(judge)
    result = asyncio.run(score([sample()], tmp_path, judge, metrics, "fixture"))
    assert all(m["state"] == "scored" for m in result[0]["metrics"].values())
    assert all(m["value"] == pytest.approx(1) for m in result[0]["metrics"].values())
    calls = len(synthetic_http)
    assert calls > 4  # One metric can require several judge calls.
    judge2 = make_judge(cfg(), "synthetic-private-key", tmp_path)
    again = asyncio.run(
        score([sample()], tmp_path, judge2, make_metrics(judge2), "fixture")
    )
    assert again == result and len(synthetic_http) == calls
    assert "synthetic-private-key" not in "".join(
        p.read_text() for p in tmp_path.rglob("*.json")
    )


def test_hard_budget_counts_calls_and_preserves_null_failures(tmp_path, synthetic_http):
    judge = make_judge(cfg(2), "", tmp_path)
    results = asyncio.run(
        score([sample()], tmp_path, judge, make_metrics(judge), "fixture")
    )
    assert len(synthetic_http) == 2 and judge.calls == 2
    assert results[0]["metrics"]["factual_correctness"]["state"] == "failed"
    summary = summarize(results)
    assert summary["metrics"]["factual_correctness"]["mean"] is None
    assert make_judge(cfg(2), "", tmp_path).calls == 2


def test_judge_explicit_thinking_is_sent(tmp_path, synthetic_http):
    judge = make_judge({**cfg(), 'enable_thinking': True}, 'synthetic-key', tmp_path)
    asyncio.run(score([sample()], tmp_path, judge, make_metrics(judge), 'thinking-fixture'))
    assert synthetic_http and all(request['enable_thinking'] is True for request in synthetic_http)


def test_ark_judge_explicit_thinking_is_sent(tmp_path, synthetic_http):
    from langchain_core.prompt_values import StringPromptValue

    config = {**cfg(), 'base_url': 'https://ark.cn-beijing.volces.com/api/plan/v3',
              'model': 'deepseek-v4-1-flash-261017', 'enable_thinking': False}
    judge = make_judge(config, 'synthetic-key', tmp_path)
    asyncio.run(judge.agenerate_text(StringPromptValue(text='Generate statements')))
    assert synthetic_http[0]['thinking'] == {'type': 'disabled'}
    assert 'enable_thinking' not in synthetic_http[0]


def test_judge_replays_receipt_before_metric_checkpoint(tmp_path, synthetic_http):
    from langchain_core.prompt_values import StringPromptValue
    prompt=StringPromptValue(text='Generate statements')
    first=asyncio.run(make_judge(cfg(),'synthetic',tmp_path).agenerate_text(prompt))
    second=asyncio.run(make_judge(cfg(),'synthetic',tmp_path).agenerate_text(prompt))
    assert first.generations==second.generations
    assert len(synthetic_http)==1


def test_judge_unknown_outcome_blocks_repeat_with_remaining_budget(tmp_path, synthetic_http):
    from langchain_core.prompt_values import StringPromptValue
    prompt=StringPromptValue(text='Generate statements')
    asyncio.run(make_judge(cfg(),'synthetic',tmp_path).agenerate_text(prompt))
    next((tmp_path/'calls').glob('*.response.json')).unlink()
    with pytest.raises(RuntimeError,match='prior_judge_outcome_unknown'):
        asyncio.run(make_judge(cfg(),'synthetic',tmp_path).agenerate_text(prompt))
    assert len(synthetic_http)==1


def test_interrupted_call_is_charged_before_any_response(tmp_path, synthetic_http):
    write(tmp_path / "calls" / "00000001.request.json", {"status": "started"})
    judge = make_judge(cfg(1), "", tmp_path)
    results = asyncio.run(
        score([sample()], tmp_path, judge, make_metrics(judge), "fixture")
    )
    assert not synthetic_http
    assert all(m["value"] is None for m in results[0]["metrics"].values())


def test_empty_claim_refusal_skips_faithfulness_preserving_other_raw_scores(tmp_path, synthetic_http):
    row=sample();row['status']='refused'
    row['source_run']['verification']={'final_claims':[]}
    judge=make_judge(cfg(),'',tmp_path)
    results=asyncio.run(score([row],tmp_path,judge,make_metrics(judge),'fixture'))
    assert results[0]['metrics']['faithfulness']=={'value':None,'state':'skipped','reason':'no_factual_claims'}
    assert results[0]['metrics']['factual_correctness']['state']=='scored'
    assert results[0]['applicability_flags']['short_reference_requires_review']


def test_summary_does_not_count_nonfinite_saved_scores_as_valid():
    row={'status':'answered','expected_status':'answered','metrics':{
        name:{'state':'scored','value':float('nan')} for name in ('faithfulness','factual_correctness','context_precision','context_recall')}}
    s=summarize([row])
    assert all(m['valid']==0 and m['mean'] is None and m['states']=={'failed':1} for m in s['metrics'].values())


def test_short_reference_empty_decomposition_retains_raw_metric_and_excludes_denominator(tmp_path,synthetic_http):
    row=sample();row['reference']='EMPTY_PHRASE'
    judge=make_judge(cfg(),'',tmp_path)
    results=asyncio.run(score([row],tmp_path,judge,make_metrics(judge),'fixture'))
    record=results[0]['metrics']['factual_correctness']
    assert record['applicability']=='empty_claim_decomposition_requires_review'
    assert 'value' in record and 'state' in record
    summary=summarize(results)['metrics']['factual_correctness']
    assert summary['valid']==0 and summary['mean'] is None


def test_shared_judge_auth_failure_stops_new_prompts_and_survives_resume(tmp_path,monkeypatch):
    __import__('ragas');calls=[];original=httpx.AsyncClient
    def reject(request):calls.append(request);return httpx.Response(401,json={'error':'bad credential'})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(reject),**kw))
    judge=make_judge(cfg(),'',tmp_path)
    results=asyncio.run(score([sample()],tmp_path,judge,make_metrics(judge),'fixture'))
    assert len(calls)==1
    assert all(m['state']=='failed' for m in results[0]['metrics'].values())
    from langchain_core.prompt_values import StringPromptValue
    with pytest.raises(RuntimeError,match='shared_provider_failure'):
        asyncio.run(make_judge(cfg(),'',tmp_path).agenerate_text(StringPromptValue(text='different prompt')))
    assert len(calls)==1


def test_cli_manifests_resume_and_reference_change_rejected(
    tmp_path, synthetic_http, monkeypatch
):
    import sys

    from workbench.evaluation.ragas_runner import main

    rows = tmp_path / "samples.jsonl"
    write(rows, [sample()], lines=True)
    out = tmp_path / "scores"
    monkeypatch.setenv("RAGAS_JUDGE_BASE_URL", "http://synthetic.invalid/v1")
    monkeypatch.setenv("RAGAS_JUDGE_MODEL", "fixture")
    args = [
        "evaluate_ragas",
        "--samples",
        str(rows),
        "--output",
        str(out),
        "--execute",
        "--max-calls",
        "50",
    ]
    monkeypatch.setattr(sys, "argv", args)
    main()
    assert (out / "summary.json").is_file()
    count = len(synthetic_http)
    monkeypatch.setattr(sys, "argv", args + ["--resume"])
    main()
    assert len(synthetic_http) == count
    changed = sample()
    changed["reference"] = "new annotated answer"
    rows.write_text(json.dumps(changed) + "\n")
    with pytest.raises(ValueError, match="resume_inputs"):
        main()


def test_v4_question_conditioned_alignment_and_fact_view_resume(tmp_path,monkeypatch):
    from workbench.agent.claim_review import claim_hash
    from workbench.domain.contracts import fingerprint
    from workbench.evaluation.reference_alignment import PROTOCOL_VERSION
    __import__('ragas')
    row=sample();claim={'text':'Feature not supported.','citations':['E1']}
    gap={'text':'The supplied sources lack details.','citations':['E1']}
    binding={'run_id':row['run_id'],'context_hash':fingerprint(row['sent_text']),'revisions':row['scope']['revisions']}
    row['source_run']['verification']={'protocol':'verification-v3','binding':binding,'binding_hash':fingerprint(binding),
        'final_claims':[claim,gap],'final_claim_reviews':[{'claim_hash':claim_hash(c),'kind':k,'support':'supported'}
         for c,k in [(claim,'domain_fact'),(gap,'evidence_gap')]]}
    row['reference']='No';row['user_input']='Is the feature supported?';seen=[]
    def handler(request):
        text=json.loads(request.content)['messages'][0]['content'];seen.append(text)
        assert 'supplied sources lack' not in text
        assert row['user_input'] in text and 'No' in text
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps({'reference_applicability':'applicable','matches':'yes','core_coverage':'complete','reason':'Question supplies the omitted subject.'})},'finish_reason':'stop'}]})
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(handler),**kw))
    judge=make_judge(cfg(),'synthetic',tmp_path)
    metrics={'reference_alignment':make_metrics(judge,PROTOCOL_VERSION)['reference_alignment']}
    results=asyncio.run(score([row],tmp_path,judge,metrics,'v4-hash',PROTOCOL_VERSION))
    assert results[0]['metrics']['reference_alignment']['state']=='assessed'
    assert results[0]['scoring_view']['factual_response']=='Feature not supported.'
    assert summarize(results)['metrics']['reference_alignment']['categories']=={'yes':1}
    again=asyncio.run(score([row],tmp_path,judge,metrics,'v4-hash',PROTOCOL_VERSION))
    assert again==results and len(seen)==1
