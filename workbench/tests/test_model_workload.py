"""Workload and privacy checks using synthetic HTTP only."""
import json
from types import SimpleNamespace as NS

import httpx
import pytest
from workbench.models.providers import Provider, ProviderConfig, ModelError
from workbench.models.workload import request_measurement, summarize_requests, usage_numbers
from workbench.tests.test_model_providers import mock_http, platform


def test_unknown_tokens_and_usage_whitelist():
    usage = usage_numbers({'prompt_tokens': True, 'output_tokens': -1, 'secret': 'source',
                           'completion_tokens_details': {'reasoning_tokens': 7, 'trace': 'secret'}})
    assert usage == {'completion_tokens_details': {'reasoning_tokens': 7}}
    call = NS(id='c', purpose='test', status='received', details={'usage':usage})
    report = summarize_requests([call])
    assert report['tokens']['input_tokens'] == {'known_total':None,'unknown_calls':1}
    assert report['tokens']['reasoning_tokens']['known_total'] == 7
    assert report['provider_service_ms']['known_total'] is None
    assert 'secret' not in json.dumps(report)
    estimate = request_measurement({'messages':[{'content':'私密正文'}]})
    assert estimate['estimated_tokens'] is None
    assert estimate['utf8_bytes'] > 0 and '私密正文' not in json.dumps(estimate, ensure_ascii=False)


def test_tokenizer_estimate_is_separate_from_provider_usage():
    from workbench.ingestion.chunking import ChunkingConfig
    result = request_measurement({'messages':[{'content':'版本 3.2 不得启用'}]}, ChunkingConfig().tokenizer_path)
    assert result['estimated_tokens'] > 0 and result['tokenizer_sha256']
    assert result['provider_input_tokens'] is None
    assert 'without_chat_template' in result['estimate_scope']


def test_per_attempt_ledger_retry_and_build_privacy(platform, monkeypatch):
    from sqlalchemy import select
    from workbench.tests.test_rag_contracts import prepared_revision
    from workbench.storage.schema import ModelCall
    rid, _, _ = prepared_revision(platform)
    database = platform[1]
    attempts = []
    def response(request):
        attempts.append(request)
        if len(attempts) == 1:
            return httpx.Response(429, headers={'Retry-After':'0'})
        return httpx.Response(200, json={'choices':[{'message':{'content':'private output'}}],
                                        'usage':{'prompt_tokens':12,'completion_tokens':3}})
    mock_http(monkeypatch, response)
    provider = Provider(ProviderConfig('extraction', 'http://synthetic.invalid/v1', 'fixture',
                        api_key='private-key', rate_limit_retries=1), database, revision_id=rid)
    assert provider.chat([{'role':'user','content':'private source'}]) == 'private output'
    with database.transaction() as db:
        calls = db.scalars(select(ModelCall).where(ModelCall.revision_id == rid).order_by(ModelCall.created_at)).all()
        assert [c.status for c in calls] == ['rejected','received']
        assert [c.details['attempt_number'] for c in calls] == [1,2]
        assert calls[1].details['retry_reason'] == 'http_429'
        assert calls[0].details['usage'] is None
        assert calls[0].details['http_status'] == 429
        assert 'http_status' not in calls[1].details
        assert all(c.details['http_elapsed_ms'] >= 0 for c in calls)
        assert all('request' not in c.details and 'response' not in c.details for c in calls)
        report = summarize_requests(calls)
    assert report['tokens']['input_tokens'] == {'known_total':12, 'unknown_calls':1}
    assert 'private' not in json.dumps(report)
    assert 'private source' not in json.dumps(provider.calls)


def test_bad_json_is_known_format_failure_not_unknown_transport(monkeypatch):
    mock_http(monkeypatch, lambda req: httpx.Response(200, content=b'not json'))
    provider = Provider(ProviderConfig('chat', 'http://synthetic.invalid/v1', 'fixture'))
    with pytest.raises(ModelError, match='model_invalid_json'):
        provider.chat([{'role':'user','content':'fixture'}])
    assert provider.calls[0]['status'] == 'invalid_response'
    assert provider.calls[0]['http_elapsed_ms'] >= 0
