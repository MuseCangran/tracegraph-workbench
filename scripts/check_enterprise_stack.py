"""Explicit M0 compatibility probe using real stores and synthetic vectors only."""

import json
import os
import subprocess
import sys
import tempfile
from importlib.metadata import version
from typing import TypedDict
from uuid import uuid4

import lancedb
import psycopg
from lancedb.index import FTS
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from neo4j import GraphDatabase
from psycopg.rows import dict_row
from redis import Redis

from workbench.settings import Settings


def lance_probe():
    with tempfile.TemporaryDirectory(prefix="graphrag-lance-") as directory:
        connection = lancedb.connect(directory)
        table = connection.create_table(
            "compatibility",
            data=[
                {
                    "id": "a",
                    "kb_id": "alpha",
                    "revision": "r1",
                    "text": "设备维护要求：错误码E100，版本v2.3，型号ACME-7。",
                    "vector": [1.0, 0.0, 0.0],
                },
                {
                    "id": "b",
                    "kb_id": "beta",
                    "revision": "r1",
                    "text": "设备维护 E100 v2.3 ACME-7。其他知识库。",
                    "vector": [1.0, 0.0, 0.0],
                },
                {
                    "id": "c",
                    "kb_id": "alpha",
                    "revision": "r2",
                    "text": "设备维护 E100 v2.3 ACME-7。其他索引版本。",
                    "vector": [1.0, 0.0, 0.0],
                },
                {
                    "id": "d",
                    "kb_id": "alpha",
                    "revision": "r1",
                    "text": "食堂午餐安排。",
                    "vector": [0.0, 1.0, 0.0],
                },
            ],
        )
        table.create_index(
            "text",
            config=FTS(
                base_tokenizer="icu",
                stem=False,
                remove_stop_words=False,
                ascii_folding=False,
            ),
        )
        scope = "kb_id = 'alpha' AND revision = 'r1'"
        hits = {}
        for query in ("设备维护", "E100", "v2.3", "ACME-7"):
            rows = (
                table.search(query, query_type="fts")
                .where(scope, prefilter=True)
                .limit(10)
                .to_list()
            )
            hits[query] = [r["id"] for r in rows]
            assert hits[query] == ["a"], (query, hits[query])
            assert rows[0]["_score"] > 0
        dense = (
            table.search([1.0, 0.0, 0.0])
            .where(scope, prefilter=True)
            .limit(1)
            .to_list()
        )
        assert [row["id"] for row in dense] == ["a"]
        table.update(where="id = 'd'", values={"text": "替换后的维护流程 E200"})
        assert [
            row["id"]
            for row in table.search("E200", query_type="fts")
            .where(scope, prefilter=True)
            .to_list()
        ] == ["d"]
        table.delete("id = 'd'")
        assert (
            table.search("E200", query_type="fts")
            .where(scope, prefilter=True)
            .to_list()
            == []
        )
        # A fresh OS process reopens the embedded store; not just another handle.
        code = "import lancedb,json,sys; t=lancedb.connect(sys.argv[1]).open_table('compatibility'); print(json.dumps([r['id'] for r in t.search('E100',query_type='fts').where(\"kb_id = 'alpha' AND revision = 'r1'\",prefilter=True).to_list()]))"
        reopened = json.loads(
            subprocess.check_output([sys.executable, "-c", code, directory], text=True)
        )
        assert reopened == ["a"]
        return {
            "version": version("lancedb"),
            "tokenizer": "icu",
            "bm25_hits": hits,
            "dense": "passed_with_synthetic_vectors",
            "update_delete": "passed",
            "process_restart": "passed",
        }


class ProbeState(TypedDict):
    value: int


def checkpoint_probe(settings):
    schema = "checkpoint_probe_" + uuid4().hex
    url = settings.database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
        try:
            graph = StateGraph(ProbeState)
            graph.add_node("increment", lambda state: {"value": state["value"] + 1})
            graph.add_edge(START, "increment")
            graph.add_edge("increment", END)
            config = {"configurable": {"thread_id": uuid4().hex}}
            with psycopg.connect(
                url,
                autocommit=True,
                row_factory=dict_row,
                options=f"-csearch_path={schema}",
            ) as conn:
                saver = PostgresSaver(conn)
                saver.setup()
                assert (
                    graph.compile(checkpointer=saver).invoke({"value": 1}, config)[
                        "value"
                    ]
                    == 2
                )
            with psycopg.connect(
                url,
                autocommit=True,
                row_factory=dict_row,
                options=f"-csearch_path={schema}",
            ) as conn:
                assert (
                    graph.compile(checkpointer=PostgresSaver(conn))
                    .get_state(config)
                    .values["value"]
                    == 2
                )
        finally:
            admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
    return {
        "langgraph": version("langgraph"),
        "checkpoint_postgres": version("langgraph-checkpoint-postgres"),
        "state_after_reconnect": 2,
        "model_calls": 0,
    }


def graph_probe():
    identifier = uuid4().hex
    with GraphDatabase.driver(
        os.environ["WORKBENCH_NEO4J_URI"],
        auth=("neo4j", os.environ["NEO4J_PASSWORD"]),
        connection_timeout=5,
    ) as driver:
        driver.verify_connectivity()
        with driver.session() as session:
            try:
                session.run(
                    "CREATE (a:EnterpriseProbe {probe_id: $id, name: 'ACME-7'}), (b:EnterpriseProbe {probe_id: $id, name: '服务A'}), (a)-[:DEPENDS_ON {source_chunk: 'synthetic-chunk'}]->(b)",
                    id=identifier,
                ).consume()
                record = session.run(
                    "MATCH (a:EnterpriseProbe {probe_id: $id})-[r:DEPENDS_ON]->(b:EnterpriseProbe {probe_id: $id}) RETURN a.name AS source, b.name AS target, r.source_chunk AS evidence",
                    id=identifier,
                ).single()
                assert record["evidence"] == "synthetic-chunk"
                return {
                    "driver": version("neo4j"),
                    "path_with_source": dict(record),
                    "scope": "synthetic_connection_probe_only",
                }
            finally:
                session.run(
                    "MATCH (n:EnterpriseProbe {probe_id: $id}) DETACH DELETE n",
                    id=identifier,
                ).consume()


def main():
    settings = Settings.from_env()
    redis = Redis.from_url(settings.redis_url, socket_timeout=2)
    key = "graphrag:probe:" + uuid4().hex
    try:
        redis.set(key, "ready", ex=30)
        assert redis.get(key) == b"ready"
    finally:
        redis.delete(key)
        redis.close()
    result = {
        "synthetic": True,
        "model_calls": 0,
        "lancedb": lance_probe(),
        "langgraph": checkpoint_probe(settings),
        "neo4j": graph_probe(),
        "redis": "set_get_delete_passed",
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
