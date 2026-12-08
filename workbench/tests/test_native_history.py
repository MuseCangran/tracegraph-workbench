"""Check the adapter against the installed GraphRAG v3.3.0 factory signatures."""

import asyncio
import inspect
from types import SimpleNamespace

import pytest


def test_basic_followup_rewrite_uses_configured_model_and_recent_context(monkeypatch):
    from graphrag_llm import completion
    from graphrag.query.context_builder.conversation_history import ConversationHistory
    from workbench.query import rewrite_followup

    seen = []

    class Model:
        async def completion_async(self, **kwargs):
            seen.append(kwargs)
            return SimpleNamespace(content="  Alice 在哪家公司工作？  ")

    monkeypatch.setattr(completion, "create_completion", lambda settings: Model())
    settings = SimpleNamespace(call_args={})
    config = SimpleNamespace(
        basic_search=SimpleNamespace(completion_model_id="basic-model"),
        get_completion_model_config=lambda identifier: settings if identifier == "basic-model" else None,
    )
    history = ConversationHistory.from_list([
        {"role": "user", "content": "Alice 是研究员"},
        {"role": "assistant", "content": "她在 Acme 工作"},
    ])
    rewritten = asyncio.run(rewrite_followup(config, "她在哪里工作？", "basic", history))
    assert rewritten == "Alice 在哪家公司工作？"
    assert "Acme" in str(seen[0]["messages"])
    assert "她在哪里工作？" in str(seen[0]["messages"])


@pytest.mark.parametrize("method", ["local", "global", "drift", "basic"])
def test_followup_builds_official_engine_and_passes_history(monkeypatch, method):
    from graphrag.query import factory, indexer_adapters
    from graphrag.utils import api
    from workbench import query as workbench_query
    from workbench.query import search_with_history

    seen = []

    class Engine:
        async def search(self, query, conversation_history):
            seen.append((query, conversation_history))
            return SimpleNamespace(response="official answer", context_data={"sources": []})

    factory_name = f"get_{method}_search_engine"
    signature = inspect.signature(getattr(factory, factory_name))

    def fake_factory(*args, **kwargs):
        signature.bind(*args, **kwargs)
        return Engine()

    monkeypatch.setattr(factory, factory_name, fake_factory)
    for name in ("read_indexer_communities", "read_indexer_covariates", "read_indexer_entities",
                 "read_indexer_relationships", "read_indexer_reports", "read_indexer_text_units"):
        monkeypatch.setattr(indexer_adapters, name, lambda *args, **kwargs: [])
    monkeypatch.setattr(indexer_adapters, "read_indexer_report_embeddings", lambda *args: None)
    monkeypatch.setattr(api, "get_embedding_store", lambda *args, **kwargs: object())
    monkeypatch.setattr(api, "load_search_prompt", lambda *args: "prompt")
    async def rewrite(config, question, method, history):
        assert method in ("basic", "drift")
        return "独立问题"
    monkeypatch.setattr(workbench_query, "rewrite_followup", rewrite, raising=False)
    config = SimpleNamespace(
        vector_store=object(),
        basic_search=SimpleNamespace(prompt="basic"),
        local_search=SimpleNamespace(prompt="local"),
        global_search=SimpleNamespace(map_prompt="map", reduce_prompt="reduce", knowledge_prompt="knowledge"),
        drift_search=SimpleNamespace(prompt="drift", reduce_prompt="reduce"),
    )
    tables = {key: object() for key in ("text_units", "entities", "communities", "community_reports", "relationships")}
    history = object()
    answer, context = asyncio.run(search_with_history(config, tables, "后续问题", method, 0, history))
    assert (answer, context) == ("official answer", {"sources": []})
    assert seen == [("独立问题" if method in ("basic", "drift") else "后续问题", history)]
