"""Server-derived, pinned scope. Recheck at each external call and response."""

from fastapi import HTTPException
from sqlalchemy import select

from workbench.domain.contracts import QueryScope
from workbench.security import membership
from workbench.storage.schema import (
    Document,
    IndexRevision,
    KnowledgeBase,
    RevisionDocument,
    User,
)


class ScopeError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def resolve_scope(db, user_id, kb_ids):
    if not kb_ids or len(set(kb_ids)) > 8:
        raise ScopeError("invalid_scope")
    revisions, epochs = {}, {}
    for kb_id in sorted(set(kb_ids)):
        membership(db, user_id, kb_id)
        kb = db.get(KnowledgeBase, kb_id)
        if not kb.active_index_revision_id:
            raise ScopeError("not_indexed")
        revisions[kb_id] = kb.active_index_revision_id
        epochs[kb_id] = kb.permission_epoch
    scope = QueryScope(user_id=user_id, revisions=revisions, permission_epochs=epochs)
    check_scope(db, scope)
    return scope


def check_scope(db, scope):
    actor = db.get(User, scope.user_id, populate_existing=True)
    if not actor or actor.disabled:
        raise ScopeError("scope_invalid")
    if scope.attachment_ids:
        from workbench.domain.media import SessionAssetScope
        from workbench.media.store import get_asset, MediaError
        if not scope.conversation_id:
            raise ScopeError('scope_invalid')
        media_scope=SessionAssetScope(user_id=scope.user_id,conversation_id=scope.conversation_id)
        for asset_id in scope.attachment_ids:
            try:
                get_asset(db,media_scope,asset_id)
            except MediaError:
                raise ScopeError('scope_invalid') from None
    for kb_id, rid in scope.revisions.items():
        try:
            membership(db, scope.user_id, kb_id)
        except HTTPException:
            raise ScopeError("scope_invalid") from None
        kb = db.get(KnowledgeBase, kb_id, populate_existing=True)
        rev = db.get(IndexRevision, rid, populate_existing=True)
        if (
            not kb
            or not rev
            or rev.kb_id != kb_id
            or rev.status != "ready"
            or kb.permission_epoch != scope.permission_epochs.get(kb_id)
        ):
            raise ScopeError("scope_invalid")
        deleted = db.scalar(
            select(Document.id)
            .join(RevisionDocument, RevisionDocument.document_id == Document.id)
            .where(
                RevisionDocument.revision_id == rid, Document.deleted_at.is_not(None)
            )
            .limit(1)
        )
        if deleted:
            raise ScopeError("scope_invalid")

    if scope.document_ids:
        if scoped_chunk_ids(db, scope, scope.document_ids) != scope.allowed_chunk_ids:
            raise ScopeError('source_scope_chunk_mismatch')
    elif scope.allowed_chunk_ids:
        raise ScopeError('source_scope_chunk_mismatch')
    if scope.source_manifest_id:
        from workbench.domain.source_identity import load_source_manifest, bound_metadata
        from workbench.storage.schema import DocumentVersion
        try:
            manifest = load_source_manifest(scope.source_manifest_id)
            for kb_id, rid in scope.revisions.items():
                mappings = list(db.execute(select(RevisionDocument, Document, DocumentVersion)
                    .join(Document, Document.id == RevisionDocument.document_id)
                    .join(DocumentVersion, DocumentVersion.id == RevisionDocument.document_version_id)
                    .where(RevisionDocument.revision_id == rid)))
                rows = [row for row in manifest['documents'] if row['kb_id'] == kb_id]
                if len(rows) != len(mappings) or {r['document_id'] for r in rows} != {m.document_id for m, _, _ in mappings}:
                    raise ValueError('source_manifest_inventory_mismatch')
                for mapping, document, version in mappings:
                    bound_metadata(scope, document, version, manifest)
        except (ValueError, KeyError, TypeError):
            raise ScopeError('source_manifest_binding_mismatch') from None


def scoped_chunk_ids(db, scope, document_ids):
    from workbench.storage.schema import Chunk, RevisionChunk
    rows = db.execute(select(RevisionDocument.document_id, RevisionDocument.revision_id)
        .where(RevisionDocument.revision_id.in_(scope.revisions.values()),
               RevisionDocument.document_id.in_(document_ids))).all()
    if {row[0] for row in rows} != set(document_ids):
        raise ScopeError('source_outside_scope')
    return sorted(db.scalars(select(Chunk.id).join(RevisionChunk, RevisionChunk.chunk_id == Chunk.id)
        .join(RevisionDocument, (RevisionDocument.revision_id == RevisionChunk.revision_id)
              & (RevisionDocument.document_version_id == Chunk.document_version_id)
              & (RevisionDocument.content_revision_id == Chunk.content_revision_id))
        .where(RevisionChunk.revision_id.in_(scope.revisions.values()),
               RevisionDocument.document_id.in_(document_ids))).all())


def bind_source_scope(db, scope, document_ids=(), source_manifest_id=None):
    check_scope(db, scope)
    documents = sorted(set(document_ids))
    chunks = scoped_chunk_ids(db, scope, documents) if documents else []
    if documents and not chunks:
        raise ScopeError('provided_document_has_no_published_chunks')
    result = scope.model_copy(update={'document_ids': documents, 'allowed_chunk_ids': chunks,
                                      'source_manifest_id': source_manifest_id})
    check_scope(db, result)
    return result
