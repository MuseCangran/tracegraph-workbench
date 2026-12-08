"""First-use configuration contracts, using temporary files and mocked HTTP only."""
import json
from pathlib import Path

import httpx
import pytest

from workbench.configuration.service import ConfigService, parse_env
from workbench.models.providers import ModelError, Provider, ProviderConfig


def example():
    return parse_env((Path(__file__).parents[2] / 'deploy/.env.example').read_text())


@pytest.mark.parametrize('kind', ['chat', 'extraction', 'embedding', 'rerank', 'vision'])
def test_presets_allow_blank_keys_but_cannot_call(kind):
    config = ProviderConfig.from_env(kind, example())
    config.validate()  # A preset can be saved before credentials exist.
    assert config.base_url == 'https://api.siliconflow.cn/v1'
    assert not config.api_key
    with pytest.raises(ModelError, match='missing_credentials'):
        config.validate_ready()
    provider = Provider(config)
    with pytest.raises(ModelError, match='missing_credentials'):
        provider._post('/chat/completions', {}, 'test')
    assert provider.calls == []


def test_file_and_settings_share_roles_keys_and_external_edits(tmp_path):
    path = tmp_path / '.env'
    path.write_text((Path(__file__).parents[2] / 'deploy/.env.example').read_text())
    service = ConfigService(path)
    snapshot = service.snapshot()
    assert snapshot['sync_status'] == 'synced'
    assert all(v['status'] == 'missing_credentials' for v in snapshot['model_setup'].values())
    assert snapshot['model_setup']['extraction']['inherited']
    saved = service.save({
        'base_revision': snapshot['base_revision'], 'request_id': 'first-use-shared-key',
        'patch': {}, 'secrets': {
            f'WORKBENCH_{role}_API_KEY': {'intent': 'replace', 'value': 'synthetic-secret'}
            for role in ['CHAT', 'EMBEDDING', 'RERANK', 'VISION']
        },
    }, 'synthetic-admin')
    assert all(v['status'] == 'ready_unverified' for v in saved['model_setup'].values())
    assert 'synthetic-secret' not in json.dumps(saved)
    assert 'synthetic-secret' not in json.dumps(service.history())
    assert ProviderConfig.from_env('extraction', parse_env(path.read_text())).api_key == 'synthetic-secret'
    assert saved['apply_status'] == 'pending_reload'
    path.write_text(path.read_text().replace('BAAI/bge-m3', 'BAAI/bge-large-zh-v1.5'))
    observed = service.snapshot()
    assert observed['model_setup']['embedding']['model'] == 'BAAI/bge-large-zh-v1.5'
    assert observed['base_revision'] != saved['base_revision']


def test_local_keyless_provider_remains_ready():
    ProviderConfig('chat', model='local', provider='ollama').validate_ready()


def test_streaming_rejects_blank_key_before_transport():
    provider = Provider(ProviderConfig.from_env('chat', example()))
    with pytest.raises(ModelError, match='missing_credentials'):
        list(provider.stream_chat([{'role': 'user', 'content': 'hello'}]))
    assert provider.calls == []


def test_deployment_override_is_reflected_in_setup(tmp_path):
    path = tmp_path / '.env'
    path.write_text((Path(__file__).parents[2] / 'deploy/.env.example').read_text())
    service = ConfigService(path, locked={'WORKBENCH_CHAT_API_KEY': 'synthetic-locked'})
    snapshot = service.snapshot()
    assert snapshot['model_setup']['chat']['status'] == 'ready_unverified'
    assert snapshot['model_setup']['extraction']['status'] == 'ready_unverified'
    assert snapshot['model_setup']['vision']['status'] == 'missing_credentials'
    assert 'synthetic-locked' not in json.dumps(snapshot)


def test_siliconflow_request_shapes(monkeypatch):
    env = example()
    for role in ['CHAT', 'EMBEDDING', 'RERANK', 'VISION']:
        env[f'WORKBENCH_{role}_API_KEY'] = 'synthetic-secret'
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        assert request.headers['authorization'] == 'Bearer synthetic-secret'
        if request.url.path == '/v1/embeddings':
            assert body['model'] == 'BAAI/bge-m3'
            assert 'dimensions' not in body
            return httpx.Response(200, json={'data': [{'index': 0, 'embedding': [0.1] * 1024}]})
        if request.url.path == '/v1/rerank':
            assert body['model'] == 'BAAI/bge-reranker-v2-m3'
            return httpx.Response(200, json={'results': [{'index': 0, 'relevance_score': 0.8}]})
        assert body['model'] == 'deepseek-ai/DeepSeek-V4.1-Flash'
        assert body['enable_thinking'] is False
        assert 'max_tokens' in body
        return httpx.Response(200, json={'choices': [{'message': {'content': '{"ok":true}'}}]})

    client = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    Provider(ProviderConfig.from_env('chat', env)).chat([{'role': 'user', 'content': 'hello'}])
    Provider(ProviderConfig.from_env('extraction', env)).chat([{'role': 'user', 'content': 'Return JSON'}], json_mode=True)
    assert requests[-1]['response_format'] == {'type': 'json_object'}
    Provider(ProviderConfig.from_env('vision', env)).chat([{'role': 'user', 'content': [
        {'type': 'text', 'text': 'Read the image'},
        {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,c3ludGhldGlj'}},
    ]}])
    assert requests[-1]['messages'][0]['content'][1]['type'] == 'image_url'
    assert len(Provider(ProviderConfig.from_env('embedding', env)).embed(['test'])[0]) == 1024
    Provider(ProviderConfig.from_env('rerank', env)).rerank('test', ['test'])
