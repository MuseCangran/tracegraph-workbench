"""Real SQL + LanceDB/ICU lexical preview; no vectors, models or publication."""

import argparse
import json
import tempfile

import lancedb
from lancedb.index import FTS
from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from workbench.domain.evidence import source_parts
from workbench.retrieval.lance import FTS_CONFIG
from workbench.security import membership
from workbench.settings import Settings
from workbench.storage.database import Database
from workbench.storage.schema import Chunk, Document, DocumentVersion, User


def preview(database, email, kb_id, query):
    with database.transaction() as db:
        actor = db.scalar(
            select(User).where(User.email == email, User.disabled.is_(False))
        )
        if not actor:
            raise ValueError("account_not_found")
        membership(db, actor.id, kb_id)
        latest = aliased(DocumentVersion)
        chunks = db.scalars(
            select(Chunk)
            .join(
                DocumentVersion,
                DocumentVersion.content_revision_id == Chunk.content_revision_id,
            )
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(
                Document.kb_id == kb_id,
                Document.deleted_at.is_(None),
                DocumentVersion.status == "parsed",
                DocumentVersion.number == select(func.max(latest.number)).where(latest.document_id == Document.id).correlate(Document).scalar_subquery(),
            )
        ).all()
        rows = [{"id": c.id, "text": c.retrieval_text, "kb_id": kb_id} for c in chunks]
        if not rows:
            return {"status": "no_parsed_content", "model_calls": 0, "hits": []}
        with tempfile.TemporaryDirectory(prefix="graphrag-bm25-preview-") as directory:
            table = lancedb.connect(directory).create_table("preview", data=rows)
            table.create_index("text", config=FTS(**FTS_CONFIG))
            hits = table.search(query, query_type="fts").limit(20).to_list()
        results = []
        for rank, hit in enumerate(hits, 1):
            chunk = db.get(Chunk, hit["id"])
            spans, excerpt = source_parts(db, chunk)
            results.append(
                {
                    "chunk_id": chunk.id,
                    "content_revision_id": chunk.content_revision_id,
                    "document_version_id": chunk.document_version_id,
                    "rank": rank,
                    "bm25_score": hit["_score"],
                    "excerpt": excerpt,
                    "spans": [s.model_dump() for s in spans],
                }
            )
        membership(db, actor.id, kb_id)
        return {
            "status": "lexical_preview_only",
            "published": False,
            "model_calls": 0,
            "query": query,
            "indexed_chunks": len(rows),
            "tokenizer": FTS_CONFIG,
            "hits": results,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--kb-id", required=True)
    parser.add_argument("--query", required=True)
    args = parser.parse_args()
    database = Database(Settings.from_env().database_url)
    try:
        print(
            json.dumps(
                preview(database, args.email, args.kb_id, args.query),
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        database.engine.dispose()


if __name__ == "__main__":
    main()
