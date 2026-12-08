"""Offline integration tests; model calls are replaced only at the official API boundary."""
import pandas as pd
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def workspace(tmp_path):
    output = tmp_path / "output"
    output.mkdir()
    tables = {
        "documents": [{"id": "doc-1", "human_readable_id": 0, "title": "public-example.txt", "text": "Alice works at Acme.", "text_unit_ids": ["unit-1"]}],
        "text_units": [{"id": "unit-1", "human_readable_id": 0, "document_id": "doc-1", "text": "Alice works at Acme.", "entity_ids": ["entity-a", "entity-b"], "relationship_ids": ["rel-1"], "n_tokens": 6}],
        "entities": [
            {"id": "entity-a", "human_readable_id": 0, "title": "ALICE", "type": "PERSON", "description": "A researcher", "text_unit_ids": ["unit-1"], "degree": 1, "frequency": 1},
            {"id": "entity-b", "human_readable_id": 1, "title": "ACME", "type": "ORGANIZATION", "description": "A company", "text_unit_ids": ["unit-1"], "degree": 1, "frequency": 1}],
        "relationships": [{"id": "rel-1", "human_readable_id": 0, "source": "ALICE", "target": "ACME", "description": "works at", "weight": 1., "text_unit_ids": ["unit-1"]}],
        "communities": [{"id": "community-id", "community": 0, "level": 0, "parent": -1, "children": [], "title": "Research", "entity_ids": ["entity-a", "entity-b"], "relationship_ids": ["rel-1"], "text_unit_ids": ["unit-1"]}],
        "community_reports": [{"id": "report-id", "community": 0, "level": 0, "title": "Research", "summary": "Alice and Acme", "full_content": "# Research\nAlice works at Acme.", "rank": 5.}],
    }
    for name, rows in tables.items():
        pd.DataFrame(rows).to_parquet(output / f"{name}.parquet")
    return tmp_path


def client(root):
    from workbench.app import create_app
    return TestClient(create_app(root))


def test_empty_workspace_has_actionable_health_and_no_fake_graph(tmp_path):
    api = client(tmp_path)
    health = api.get("/api/health").json()
    assert health["index_ready"] is False
    assert "graphrag index" in health["detail"]
    assert api.get("/api/graph").status_code == 409


def test_graph_retains_official_ids_and_resolves_relationship_titles(workspace):
    api = client(workspace)
    graph = api.get("/api/graph").json()
    assert graph["nodes"][0]["id"] == "entity-a"
    assert graph["edges"][0]["source"] == "entity-a"
    assert graph["edges"][0]["target"] == "entity-b"
    assert graph["edges"][0]["text_unit_ids"] == ["unit-1"]
    assert graph["edges"][0]["evidence"][0]["source_path"] == "public-example.txt"
    assert graph["communities"][0]["entity_ids"] == ["entity-a", "entity-b"]
    assert graph["revision"] == api.get("/api/health").json()["index_version"]


def test_tables_sources_pagination_and_unknown_names(workspace):
    api = client(workspace)
    data = api.get("/api/database/entities?offset=0&limit=1&query=alice").json()
    assert data["total"] == 1 and data["rows"][0]["id"] == "entity-a"
    assert api.get("/api/database/not-a-table").status_code == 404
    assert api.get("/api/database/entities?limit=1001").status_code == 422
    source = api.get("/api/sources/unit-1").json()
    assert source["text"] == "Alice works at Acme."
    assert source["document"]["id"] == "doc-1"
    assert api.get("/api/sources/no-such-unit").status_code == 404
    assert api.get("/api/database/community_reports").json()["rows"][0]["full_content"].startswith("# Research")


def test_conversation_routes_persist_rename_branch_and_delete(workspace):
    api = client(workspace)
    version = api.get("/api/health").json()["index_version"]
    created = api.post("/api/conversations", json={"index_version": version}).json()
    identifier = created["id"]
    assert created["turns"] == []
    assert api.patch(f"/api/conversations/{identifier}", json={"title": "项目线索"}).json()["title"] == "项目线索"
    assert api.get("/api/conversations?query=项目").json()[0]["id"] == identifier
    branch = api.post(f"/api/conversations/{identifier}/branches", json={"turn_index": 0}).json()
    assert branch["parent_id"] == identifier
    assert api.get(f"/api/conversations/{branch['id']}").json()["branch_turn"] == 0
    assert api.delete(f"/api/conversations/{identifier}").status_code == 204
    assert api.get(f"/api/conversations/{identifier}").status_code == 404
    assert api.get(f"/api/conversations/{branch['id']}").status_code == 200


def test_new_conversation_rejects_stale_index(workspace):
    api = client(workspace)
    assert api.post("/api/conversations", json={"index_version": "old-revision"}).status_code == 409


def test_conversation_turns_use_prior_history_and_store_only_success(workspace, monkeypatch):
    from workbench import query

    seen = []

    async def fake_ask(root, snapshot, question, method, level, history=None):
        seen.append(history)
        if question == "失败":
            raise RuntimeError("synthetic model failure")
        return {"answer": f"回答：{question}", "native_answer": f"回答：{question}",
                "context": {}, "sources": [], "node_ids": [], "edge_ids": [], "method": method,
                "engine": "synthetic-test", "index_version": snapshot.revision, "synthetic": True}

    monkeypatch.setattr(query, "ask", fake_ask)
    api = client(workspace)
    version = api.get("/api/health").json()["index_version"]
    identifier = api.post("/api/conversations", json={"index_version": version}).json()["id"]
    url = f"/api/conversations/{identifier}/turns"
    first = api.post(url, json={"question": "Alice 是谁？", "method": "local", "index_version": version})
    second = api.post(url, json={"question": "她在哪里工作？", "method": "local", "index_version": version})
    assert first.status_code == 201 and second.status_code == 201
    assert seen[0] is None
    assert [turn.content for turn in seen[1].turns] == ["Alice 是谁？", "回答：Alice 是谁？"]
    assert second.json()["context_state"]["included_turns"] == 1
    assert api.post(url, json={"question": "失败", "method": "local", "index_version": version}).status_code == 503
    assert len(api.get(f"/api/conversations/{identifier}").json()["turns"]) == 2
    assert api.post(url, json={"question": "新问题", "method": "local", "index_version": "wrong"}).status_code == 409


def test_followup_query_passes_native_history_and_preserves_sources(workspace, monkeypatch):
    import asyncio
    from graphrag.query.context_builder.conversation_history import ConversationHistory
    from workbench import query
    from workbench.index import IndexRepository

    history = ConversationHistory.from_list([{"role": "user", "content": "Alice 是谁？"}])
    seen = []

    async def fake_search(config, tables, question, method, level, conversation_history):
        seen.append((question, method, conversation_history))
        return "Alice works at Acme.", {"sources": [{"id": 0}]}

    monkeypatch.setattr(query, "load_config", lambda root: object())
    monkeypatch.setattr(query, "search_with_history", fake_search)
    snapshot = IndexRepository(workspace).load()
    result = asyncio.run(query.ask(workspace, snapshot, "她在哪里工作？", "local", history=history))
    assert seen == [("她在哪里工作？", "local", history)]
    assert result["answer"] == "Alice works at Acme."
    assert result["sources"][0]["id"] == "unit-1"


def test_changed_index_rejects_old_browser_version(workspace):
    api = client(workspace)
    version = api.get("/api/graph").json()["revision"]
    path = workspace / "output/entities.parquet"
    table = pd.read_parquet(path)
    table.loc[0, "description"] = "Updated description"
    table.to_parquet(path)
    result = api.post("/api/chat", json={"question": "Who?", "method": "local", "index_version": version})
    assert result.status_code == 409
    assert "刷新" in result.json()["detail"]


def test_invalid_index_is_not_reported_ready(workspace):
    path = workspace / "output/relationships.parquet"
    table = pd.read_parquet(path)
    table.loc[0, "target"] = "MISSING"
    table.to_parquet(path)
    assert client(workspace).get("/api/health").json()["index_ready"] is False


@pytest.mark.parametrize("method", ["basic", "local", "global", "drift"])
def test_chat_uses_official_query_and_returns_native_context(workspace, monkeypatch, method):
    from workbench import query
    from graphrag.api import query as official
    seen = []
    async def search(**kwargs):
        seen.append(kwargs)
        return "Alice works at Acme. [Data: Sources (0)]", {"sources": pd.DataFrame([{"id": 0, "text": "Alice works at Acme."}])}
    monkeypatch.setattr(official, method + "_search", search)
    monkeypatch.setattr(query, "load_config", lambda root: object())
    api = client(workspace)
    version = api.get("/api/graph").json()["revision"]
    result = api.post("/api/chat", json={"question": "Where does Alice work?", "method": method, "index_version": version})
    assert result.status_code == 200, result.text
    data = result.json()
    assert seen[0]["query"] == "Where does Alice work?"
    assert seen[0]["text_units"]["id"].tolist() == ["unit-1"] if method != "global" else "text_units" not in seen[0]
    assert data["answer"] == data["native_answer"]
    assert data["context"]["sources"][0]["id"] == 0
    assert data["sources"][0]["id"] == "unit-1"
    assert data["index_version"] == version
    assert data["method"] == method


def test_query_without_model_configuration_is_explicit(workspace):
    response = client(workspace).post("/api/chat", json={"question": "Who?", "method": "local"})
    assert response.status_code == 503
    assert "settings" in response.json()["detail"]


def test_rejects_legacy_query_modes(workspace):
    assert client(workspace).post("/api/chat", json={"question": "Who?", "method": "graph_lexical"}).status_code == 422


def test_reuses_tables_until_files_change(workspace, monkeypatch):
    from workbench.index import IndexRepository
    original = pd.read_parquet
    calls = []
    def read(path):
        calls.append(path)
        return original(path)
    monkeypatch.setattr(pd, "read_parquet", read)
    repository = IndexRepository(workspace)
    first = repository.load()
    assert repository.load() is first
    assert len(calls) == 6


def test_official_configuration_resolves_paths_without_changing_cwd(workspace):
    from pathlib import Path
    from workbench.query import load_config
    (workspace / "settings.yaml").write_text("""
completion_models:
  default_completion_model:
    type: mock
    model_provider: openai
    model: gpt-4o
    mock_responses: [test]
embedding_models:
  default_embedding_model:
    type: mock
    model_provider: openai
    model: text-embedding-3-small
    mock_responses: [0.1]
vector_store:
  type: lancedb
  db_uri: output/lancedb
""", encoding="utf-8")
    before = Path.cwd()
    config = load_config(workspace)
    assert Path.cwd() == before
    assert config.vector_store.db_uri == str(workspace / "output/lancedb")
    assert config.output_storage.base_dir == str(workspace / "output")


def test_invalid_settings_gives_actionable_health(workspace):
    (workspace / "settings.yaml").write_text("output_storage: [unterminated", encoding="utf-8")
    response = client(workspace).get("/api/health")
    assert response.status_code == 200
    assert response.json()["index_ready"] is False
    assert "settings" in response.json()["detail"]


def test_output_directory_uses_workspace_dotenv(workspace):
    (workspace / "settings.yaml").write_text('output_storage:\n  base_dir: ${WB_FIXTURE_OUTPUT}\n', encoding="utf-8")
    (workspace / ".env").write_text('WB_FIXTURE_OUTPUT=output\n', encoding="utf-8")
    assert client(workspace).get("/api/health").json()["index_ready"] is True


def test_covariates_updates_invalidate_cached_snapshot(workspace):
    from workbench.index import IndexRepository
    repository = IndexRepository(workspace)
    first = repository.load()
    path = workspace / "output/covariates.parquet"
    pd.DataFrame([{"id": "claim-1", "description": "A claim"}]).to_parquet(path)
    second = repository.load()
    assert second.revision != first.revision
    assert second.tables["covariates"].iloc[0]["id"] == "claim-1"
    path.unlink()
    assert repository.load().revision != second.revision
