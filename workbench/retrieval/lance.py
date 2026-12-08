"""One immutable directory per revision; Dense/BM25 share the same prefilter."""

import re
import time
from pathlib import Path

import lancedb
import pyarrow as pa
from lancedb.index import FTS
from workbench.ingestion.batching import arrow_batches

from workbench.domain.contracts import RetrievalHit, fingerprint

FTS_CONFIG = {
    "base_tokenizer": "icu",
    "stem": False,
    "remove_stop_words": False,
    "ascii_folding": False,
}


def identifier(value):
    if not re.fullmatch(r"[a-f0-9]{32}", value):
        raise ValueError("invalid_revision_identifier")
    return value


class LanceStore:
    def __init__(self, root):
        self.root = Path(root)

    def path(self, revision_id):
        return self.root / identifier(revision_id)

    def build(self, revision_id, rows):
        rows = iter(rows)
        first = next(rows, None)
        if first is None:
            raise ValueError("empty_or_duplicate_index_rows")
        dimensions = len(first["vector"])
        schema = pa.schema([(k, pa.string()) for k in ["id", "kb_id", "revision", "text"]]
                           + [("vector", pa.list_(pa.float32(), dimensions))])
        seen = set()
        def checked():
            from itertools import chain
            for row in chain([first], rows):
                if row["id"] in seen:
                    raise ValueError("empty_or_duplicate_index_rows")
                seen.add(row["id"])
                yield row
        path = self.path(revision_id)
        path.mkdir(mode=0o700, parents=True, exist_ok=False)
        db = lancedb.connect(path)
        table = db.create_table("chunks", data=arrow_batches(checked(), schema), schema=schema)
        table.create_index("text", config=FTS(**FTS_CONFIG))
        if table.count_rows() != len(seen):
            raise ValueError("index_count_mismatch")
        return {
            "rows": len(seen),
            "fts": FTS_CONFIG,
            "dimensions": dimensions,
        }

    def validate(self, revision_id, expected_ids):
        table = lancedb.connect(self.path(revision_id)).open_table("chunks")
        actual = set(table.to_arrow().column("id").to_pylist())
        if actual != set(expected_ids):
            raise ValueError("index_manifest_mismatch")
        if not any(i.index_type == "FTS" for i in table.list_indices()):
            raise ValueError("fts_missing")

    def search(self, scope, query, config, query_vector=None, round=1):
        hits = []
        for kb, rid in sorted(scope.revisions.items()):
            table = lancedb.connect(self.path(rid)).open_table("chunks")
            where = f"kb_id = '{identifier(kb)}' AND revision = '{identifier(rid)}'"
            if scope.document_ids:
                if not scope.allowed_chunk_ids:
                    continue
                scoped_ids = ','.join("'" + identifier(cid) + "'" for cid in scope.allowed_chunk_ids)
                where += f" AND id IN ({scoped_ids})"
            channels = ["dense", "bm25"] if config.mode == "hybrid" else [config.mode]
            for channel in channels:
                started = time.monotonic()
                if channel == "dense":
                    if query_vector is None:
                        raise ValueError("query_vector_required")
                    request = table.search(
                        query_vector, query_type="vector"
                    ).distance_type("cosine")
                else:
                    request = table.search(query, query_type="fts")
                rows = (
                    request.where(where, prefilter=True).limit(config.top_k).to_list()
                )
                elapsed = (time.monotonic() - started) * 1000
                for rank, row in enumerate(rows, 1):
                    hits.append(
                        RetrievalHit(
                            query_id=fingerprint(query),
                            round=round,
                            channel=channel,
                            kb_id=kb,
                            index_revision=rid,
                            chunk_id=row["id"],
                            rank=rank,
                            score=float(
                                row["_distance"]
                                if channel == "dense"
                                else row["_score"]
                            ),
                            elapsed_ms=elapsed,
                            config_fingerprint=fingerprint(
                                {"config": config.model_dump(), "fts": FTS_CONFIG}
                            ),
                        )
                    )
        return hits
