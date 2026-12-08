"""Offline HTTP contracts only: no services, model downloads or real inference."""

import json
from dataclasses import replace

import httpx
import pytest

from workbench.domain.contracts import fingerprint
from workbench.models.providers import ModelError, Provider, ProviderConfig
from workbench.tests.test_enterprise import platform as enterprise_platform


@pytest.fixture(autouse=True)
def clean_model_environment(monkeypatch):
    import os

    for name in list(os.environ):
        if name.startswith(
            tuple(
                "WORKBENCH_" + role + "_"
                for role in ["CHAT", "EXTRACTION", "EMBEDDING", "RERANK", "VISION"]
            )
        ):
            monkeypatch.delenv(name)


@pytest.fixture
def platform(tmp_path):
    yield from enterprise_platform.__wrapped__(tmp_path)


def mock_http(monkeypatch, handler):
    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(handler), **kw),
    )


@pytest.mark.parametrize(
    "provider,endpoint",
    [("ollama", "http://127.0.0.1:11434/v1"), ("vllm", "http://127.0.0.1:8000/v1")],
)
def test_local_chat_presets_and_no_auth(monkeypatch, provider, endpoint):
    monkeypatch.setenv("WORKBENCH_CHAT_PROVIDER", provider)
    monkeypatch.setenv("WORKBENCH_CHAT_MODEL", "local-model:tag")
    config = ProviderConfig.from_env("chat")

    def respond(request):
        assert str(request.url) == endpoint + "/chat/completions"
        assert "authorization" not in request.headers
        body = json.loads(request.content)
        assert body["model"] == "local-model:tag"
        assert body["response_format"] == {"type": "json_object"}
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"ok":true}'}}]}
        )

    mock_http(monkeypatch, respond)
    assert (
        Provider(config).chat(
            [{"role": "user", "content": "Return JSON."}], json_mode=True
        )
        == '{"ok":true}'
    )
    with pytest.raises(ModelError, match="embedding_not_configured"):
        ProviderConfig.from_env("embedding").validate()


@pytest.mark.parametrize("provider", ["openai", "ollama", "vllm"])
def test_embeddings_custom_prefix_auth_dimensions_order(monkeypatch, provider):
    config = ProviderConfig(
        "embedding",
        "https://models.example.test/custom/v2/",
        "embed",
        "private-token",
        dimensions=2,
        batch_size=1,
        provider=provider,
        send_dimensions=True,
    )
    calls = []

    def respond(request):
        assert str(request.url) == "https://models.example.test/custom/v2/embeddings"
        assert request.headers["authorization"] == "Bearer private-token"
        body = json.loads(request.content)
        assert body["dimensions"] == 2 and body["encoding_format"] == "float"
        calls.append(body["input"])
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 0]}]})

    mock_http(monkeypatch, respond)
    model = Provider(config)
    assert model.embed(["one", "two"]) == [[1, 0], [1, 0]]
    assert calls == [["one"], ["two"]]
    assert "private-token" not in json.dumps(model.calls)
    assert "private-token" not in repr(config)


def test_vendor_chat_compatibility_options(monkeypatch):
    for key, value in {
        "BASE_URL": "https://vendor.example.test/api/v3",
        "MODEL": "reasoner",
        "TOKEN_PARAMETER": "max_completion_tokens",
        "TEMPERATURE": "omit",
        "JSON_MODE": "prompt",
    }.items():
        monkeypatch.setenv("WORKBENCH_CHAT_" + key, value)

    def respond(request):
        body = json.loads(request.content)
        assert body["max_completion_tokens"] == 1200
        assert not {"max_tokens", "temperature", "response_format"} & body.keys()
        assert "JSON" in body["messages"][0]["content"]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "{}", "reasoning_content": "hidden"}}
                ]
            },
        )

    mock_http(monkeypatch, respond)
    model = Provider(ProviderConfig.from_env("chat"))
    messages = [{"role": "user", "content": "answer"}]
    assert model.chat(messages, json_mode=True) == "{}"
    assert len(messages) == 1
    assert "hidden" not in json.dumps(model.calls)


def test_legacy_fingerprint_and_explicit_cloud_endpoint():
    config = ProviderConfig(
        "embedding", "https://example.test/v1", "embed", dimensions=2
    )
    assert config.key == fingerprint({
        "kind": "embedding",
        "endpoint": "https://example.test/v1",
        "model": "embed",
        "dimensions": 2,
        "timeout": 40,
        "batch_size": 16,
        "max_input_bytes": 24000,
        "max_output_tokens": 1200,
        "connect_retries": 1,
    })
    assert replace(config, send_dimensions=True).key != config.key
    assert replace(config, api_key="rotated").key == config.key
    with pytest.raises(ModelError, match="chat_not_configured"):
        ProviderConfig("chat", model="model").validate()
    assert (
        ProviderConfig("chat", "http://localhost:9000/", provider="ollama").base_url
        == "http://localhost:9000/v1"
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://user:password@example.test/v1",
        "http://example.test/v1?api_key=secret",
        "http://example.test:bad/v1",
        "http://[broken",
        "http://example.test/v1/chat/completions",
        "http://localhost:11434/api",
    ],
)
def test_invalid_endpoints(url):
    with pytest.raises(ModelError, match="invalid_endpoint"):
        ProviderConfig("chat", url, "model", provider="ollama").validate()


@pytest.mark.parametrize(
    "name,value",
    [
        ("TIMEOUT", "oops"),
        ("TIMEOUT", "nan"),
        ("BATCH_SIZE", "0"),
        ("PROVIDER", "typo"),
        ("JSON_MODE", "auto"),
        ("TOKEN_PARAMETER", "bad"),
        ("TEMPERATURE", "nan"),
        ("SEND_DIMENSIONS", "yes"),
    ],
)
def test_configuration_api_reports_errors_without_secrets(
    platform, monkeypatch, name, value
):
    client, *_ = platform
    monkeypatch.setenv("WORKBENCH_CHAT_PROVIDER", "ollama")
    monkeypatch.setenv("WORKBENCH_CHAT_MODEL", "local")
    monkeypatch.setenv("WORKBENCH_CHAT_API_KEY", "private-token")
    monkeypatch.setenv("WORKBENCH_CHAT_" + name, value)
    response = client.get("/api/rag/configuration")
    assert response.status_code == 200
    assert response.json()["providers"]["chat"]["status"] != "configured_unverified"
    assert "private-token" not in response.text


def test_configuration_api_mixed_providers(platform, monkeypatch):
    client, *_ = platform
    for role, provider in [("CHAT", "vllm"), ("EMBEDDING", "ollama")]:
        monkeypatch.setenv(f"WORKBENCH_{role}_PROVIDER", provider)
        monkeypatch.setenv(f"WORKBENCH_{role}_MODEL", "configured-model")
    monkeypatch.setenv("WORKBENCH_EMBEDDING_DIMENSIONS", "768")
    providers = client.get("/api/rag/configuration").json()["providers"]
    assert providers["chat"]["provider"] == "vllm"
    assert providers["embedding"]["provider"] == "ollama"
    assert providers["embedding"]["status"] == "configured_unverified"


@pytest.mark.parametrize(
    "payload",
    [[], {"choices": None}, {"choices": [None]}, {"choices": [{"message": None}]}],
)
def test_invalid_chat_responses_are_model_errors(monkeypatch, payload):
    mock_http(monkeypatch, lambda request: httpx.Response(200, json=payload))
    with pytest.raises(ModelError):
        Provider(ProviderConfig("chat", model="local", provider="ollama")).chat([
            {"role": "user", "content": "Hi"}
        ])


def test_model_check_invalid_environment_is_json(monkeypatch, capsys):
    from scripts.check_rag_models import main

    monkeypatch.setattr("sys.argv", ["model-check"])
    monkeypatch.setenv("WORKBENCH_CHAT_TIMEOUT", "bad")
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    output = json.loads(capsys.readouterr().out)
    assert output["model_calls"] == 0
    assert output["providers"]["chat"] == "invalid_provider_timeout"


def test_thinking_and_rate_limit_backoff_preserve_response_and_audit(monkeypatch):
    attempts, delays = [], []

    def respond(request):
        body = json.loads(request.content)
        assert body["enable_thinking"] is True
        attempts.append(body)
        if len(attempts) == 1:
            return httpx.Response(
                429, headers={"Retry-After": "2"}, json={"error": "limited"}
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "result",
                            "reasoning_content": "private reasoning",
                        }
                    }
                ]
            },
        )

    mock_http(monkeypatch, respond)
    monkeypatch.setattr("workbench.models.providers.time.sleep", delays.append)
    provider = Provider(
        ProviderConfig(
            "extraction",
            "http://test.invalid/v1",
            "small",
            timeout=300,
            enable_thinking=True,
            rate_limit_retries=3,
        )
    )
    assert provider.chat([{"role": "user", "content": "extract"}]) == "result"
    assert delays == [2] and len(attempts) == 2
    assert (
        provider.calls[0]["attempts"] == 2 and provider.calls[0]["status"] == "received"
    )
    assert "private reasoning" not in json.dumps(provider.calls)


@pytest.mark.parametrize("enabled", [False, True])
def test_ark_thinking_reaches_chat_and_stream(enabled):
    provider = Provider(ProviderConfig(
        "chat", "https://ark.cn-beijing.volces.com/api/plan/v3",
        "deepseek-v4-1-flash-261017", api_key="test", enable_thinking=enabled,
    ))
    messages = [{"role": "user", "content": "Return a JSON object."}]
    for stream in (False, True):
        body, _ = provider.prepare_chat(messages, "answer", json_mode=True, stream=stream)
        assert body["thinking"] == {"type": "enabled" if enabled else "disabled"}
        assert "enable_thinking" not in body
        assert body["response_format"] == {"type": "json_object"}


def test_rate_limit_retries_are_bounded_and_obey_guard(monkeypatch):
    requests, sleeps = [], []

    def respond(request):
        requests.append(request)
        return httpx.Response(429)

    mock_http(monkeypatch, respond)
    monkeypatch.setattr("workbench.models.providers.time.sleep", sleeps.append)
    cfg = ProviderConfig(
        "chat", "http://test.invalid/v1", "model", rate_limit_retries=2
    )
    with pytest.raises(ModelError, match="model_rate_limited"):
        Provider(cfg).chat([{"role": "user", "content": "test"}])
    assert len(requests) == 3 and sleeps == [1, 2]
    requests.clear()
    sleeps.clear()
    with pytest.raises(ModelError, match="model_retry_budget_exceeded"):
        Provider(cfg, guard=lambda: 0.5).chat([{"role": "user", "content": "test"}])
    assert len(requests) == 1 and not sleeps
