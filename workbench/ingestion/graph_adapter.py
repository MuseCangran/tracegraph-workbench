"""Adapters to Microsoft GraphRAG 3.3.0 (MIT), without upstream chunk/vector IO.

Reuses GraphExtractor, cluster_graph and CommunityReportsExtractor in packages/.
Exceptions are propagated: upstream empty-on-error is not a valid empty graph.
"""

import asyncio
import json
from types import SimpleNamespace

import pandas as pd
from graphrag.index.operations.cluster_graph import cluster_graph
from graphrag.index.operations.extract_graph.graph_extractor import GraphExtractor
from graphrag.index.operations.summarize_communities.community_reports_extractor import (
    CommunityReportsExtractor,
)
from graphrag.prompts.index.community_report import COMMUNITY_REPORT_PROMPT
from graphrag.prompts.index.extract_graph import GRAPH_EXTRACTION_PROMPT

from workbench.domain.contracts import fingerprint
from workbench.models.providers import ModelError


class CompletionBridge:
    def __init__(self, provider):
        self.provider = provider
        self.last_raw = ""

    async def completion_async(self, messages, response_format=None):
        if isinstance(messages, str):
            messages = [{"role": "user", "content": messages}]
        self.last_raw = self.provider.chat(
            messages,
            "community_report" if response_format else "graph_extract",
            json_mode=response_format is not None,
        )
        formatted = (
            response_format.model_validate_json(self.last_raw)
            if response_format
            else None
        )
        return SimpleNamespace(content=self.last_raw, formatted_response=formatted)


def fail(error, *args):
    raise error


def extract_graph(chunks, provider, guard=lambda: None, reports=True):
    bridge = CompletionBridge(provider)
    extractor = GraphExtractor(
        bridge, GRAPH_EXTRACTION_PROMPT, max_gleanings=0, on_error=fail
    )
    entities, relations = {}, {}
    for chunk in chunks:
        guard()
        es, rs = asyncio.run(
            extractor(
                chunk["text"],
                [
                    "PRODUCT",
                    "SERVICE",
                    "COMPONENT",
                    "PROCEDURE",
                    "ERROR",
                    "VERSION",
                    "ORGANIZATION",
                ],
                chunk["id"],
            )
        )
        if "<|COMPLETE|>" not in bridge.last_raw:
            raise ModelError("graph_output_incomplete")
        if es.empty and rs.empty and bridge.last_raw.strip() != "<|COMPLETE|>":
            raise ModelError("graph_output_unparseable")
        for e in es.to_dict("records"):
            name = e["title"].strip()
            if not name:
                raise ModelError("graph_empty_entity")
            row = entities.setdefault(
                name,
                {
                    "id": fingerprint(name)[:32],
                    "name": name,
                    "types": [],
                    "descriptions": [],
                    "sources": [],
                },
            )
            for key, value in [
                ("types", e["type"]),
                ("descriptions", e["description"]),
                ("sources", chunk["id"]),
            ]:
                if value not in row[key]:
                    row[key].append(value)
        for edge in rs.to_dict("records"):
            key = fingerprint([edge["source"], edge["target"], edge["description"]])[
                :32
            ]
            row = relations.setdefault(
                key,
                {
                    "id": key,
                    "source": edge["source"],
                    "target": edge["target"],
                    "description": edge["description"],
                    "weight": edge["weight"],
                    "sources": [],
                },
            )
            if chunk["id"] not in row["sources"]:
                row["sources"].append(chunk["id"])
    for edge in relations.values():
        if edge["source"] not in entities or edge["target"] not in entities:
            raise ModelError("graph_relationship_missing_entity")
    communities = []
    if relations and reports:
        groups = cluster_graph(
            pd.DataFrame(relations.values()),
            max_cluster_size=10,
            use_lcc=False,
            seed=42,
        )
        reporter = CommunityReportsExtractor(
            bridge, COMMUNITY_REPORT_PROMPT, max_report_length=400, on_error=fail
        )
        for level, number, parent, names in groups:
            guard()
            edges = [
                r
                for r in relations.values()
                if r["source"] in names and r["target"] in names
            ]
            sources = sorted(
                {s for r in edges for s in r["sources"]}
                | {s for n in names for s in entities[n]["sources"]}
            )
            report = asyncio.run(
                reporter(
                    json.dumps(
                        {
                            "Entities": [entities[n] for n in names],
                            "Relationships": edges,
                        },
                        ensure_ascii=False,
                    )
                )
            )
            if not report.structured_output:
                raise ModelError("community_report_invalid")
            communities.append({
                "id": fingerprint([level, number])[:32],
                "level": level,
                "number": number,
                "parent": parent,
                "members": names,
                "sources": sources,
                "title": report.structured_output.title,
                "report": report.output,
            })
    return {
        "entities": list(entities.values()),
        "relations": list(relations.values()),
        "communities": communities,
        "status": "ready" if entities or relations else "empty",
        "adapter": "microsoft-graphrag-3.3.0-v1",
    }
