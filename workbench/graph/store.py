"""Version-scoped Neo4j source graph; bounded expansion happens one hop at a time."""

import os

from neo4j import GraphDatabase, Query
from workbench.ingestion.batching import graph_batches


class GraphStore:
    def __init__(self):
        uri = os.getenv("WORKBENCH_NEO4J_URI", "")
        password = os.getenv("NEO4J_PASSWORD", "")
        if not uri or not password:
            raise ValueError("neo4j_not_configured")
        self.driver = GraphDatabase.driver(
            uri,
            auth=(os.getenv("WORKBENCH_NEO4J_USER", "neo4j"), password),
            connection_timeout=5,
        )

    def close(self):
        self.driver.close()

    def query(self, cypher, **params):
        with self.driver.session() as s:
            return s.run(Query(cypher, timeout=5), parameters=params).data()

    def build(self, kb, revision, graph):
        # Dedicated labels only. UUID revision makes retry targets independent.
        self.query(
            "CREATE CONSTRAINT rag_entity_scope IF NOT EXISTS FOR (n:RagEntity) REQUIRE (n.kb, n.revision, n.name) IS UNIQUE"
        )
        self.query(
            "CREATE CONSTRAINT rag_community_scope IF NOT EXISTS FOR (n:RagCommunity) REQUIRE (n.kb, n.revision, n.id) IS UNIQUE"
        )
        graph_batches(self,
            "UNWIND $rows AS row MERGE (n:RagEntity {kb:$kb, revision:$rev, name:row.name}) SET n += row",
            kb=kb,
            rev=revision,
            rows=graph["entities"],
        )
        graph_batches(self,
            "UNWIND $rows AS row MATCH (a:RagEntity {kb:$kb, revision:$rev, name:row.source}), (b:RagEntity {kb:$kb, revision:$rev, name:row.target}) MERGE (a)-[r:RAG_LINK {id:row.id}]->(b) SET r += row, r.kb=$kb, r.revision=$rev",
            kb=kb,
            rev=revision,
            rows=graph["relations"],
        )
        graph_batches(self,
            "UNWIND $rows AS row MERGE (n:RagCommunity {kb:$kb, revision:$rev, id:row.id}) SET n += row",
            kb=kb,
            rev=revision,
            rows=graph["communities"],
        )
        self.validate(kb, revision, graph)

    def validate(self, kb, revision, graph):
        entities = self.query(
            "MATCH (n:RagEntity {kb:$kb,revision:$rev}) RETURN n.id AS id,n.sources AS sources",
            kb=kb,
            rev=revision,
        )
        edges = self.query(
            "MATCH (:RagEntity {kb:$kb,revision:$rev})-[r:RAG_LINK]->(:RagEntity {kb:$kb,revision:$rev}) RETURN r.id AS id,r.sources AS sources",
            kb=kb,
            rev=revision,
        )
        communities = self.query(
            "MATCH (n:RagCommunity {kb:$kb,revision:$rev}) RETURN n.id AS id,n.sources AS sources",
            kb=kb,
            rev=revision,
        )
        for rows, expected in [
            (entities, graph["entities"]),
            (edges, graph["relations"]),
            (communities, graph["communities"]),
        ]:
            if {r["id"]: sorted(r["sources"]) for r in rows} != {
                r["id"]: sorted(r["sources"]) for r in expected
            }:
                raise ValueError("graph_manifest_mismatch")
            if any(not r["sources"] for r in rows):
                raise ValueError("graph_missing_sources")

    def search(
        self, kb, revision, query, max_seeds=4, max_degree=12, max_paths=40, hops=2
    ):
        if (
            not 1 <= hops <= 2
            or not 1 <= max_seeds <= 4
            or not 1 <= max_degree <= 20
            or not 1 <= max_paths <= 40
        ):
            raise ValueError("graph_budget_invalid")
        seeds = self.query(
            "MATCH (n:RagEntity {kb:$kb,revision:$rev}) WHERE size(n.name)>1 AND toLower($query) CONTAINS toLower(n.name) RETURN n.name AS name,n.sources AS sources ORDER BY size(n.name) DESC,n.name LIMIT $limit",
            kb=kb,
            rev=revision,
            query=query,
            limit=max_seeds,
        )
        paths = []
        queue = [(s["name"], []) for s in seeds]
        visited = set()
        expanded = 0
        truncated = False
        while queue and len(paths) < max_paths and expanded < 6:
            name, prior = queue.pop(0)
            if name in visited or len(prior) >= hops:
                continue
            visited.add(name)
            expanded += 1
            rows = self.query(
                "MATCH (a:RagEntity {kb:$kb,revision:$rev,name:$name})-[r:RAG_LINK]-(b:RagEntity {kb:$kb,revision:$rev}) RETURN b.name AS target,properties(r) AS edge ORDER BY r.id LIMIT $limit",
                kb=kb,
                rev=revision,
                name=name,
                limit=max_degree + 1,
            )
            truncated |= len(rows) > max_degree
            for row in rows[:max_degree]:
                edge = row["edge"]
                if not edge.get("sources"):
                    continue
                path = prior + [edge]
                paths.append(path)
                if len(paths) >= max_paths:
                    truncated = True
                    break
                queue.append((row["target"], path))
        return {
            "seeds": seeds,
            "paths": paths,
            "truncated": truncated or bool(queue),
            "expansions": expanded,
        }

    def communities(self, kb, revision, query, limit=5):
        return self.query(
            "MATCH (n:RagCommunity {kb:$kb,revision:$rev}) WHERE any(name IN n.members WHERE toLower($query) CONTAINS toLower(name)) RETURN properties(n) AS community ORDER BY n.level,n.id LIMIT $limit",
            kb=kb,
            rev=revision,
            query=query,
            limit=min(limit, 5),
        )

    def remove(self, kb, revision):
        self.query(
            "MATCH (n) WHERE (n:RagEntity OR n:RagCommunity OR n:RagKnowledge) AND n.kb=$kb AND n.revision=$rev DETACH DELETE n",
            kb=kb,
            rev=revision,
        )
