"""Version/session-bound image bytes with reauthorization on every read."""
import hashlib
import io
import os
import math
from pathlib import Path

from fastapi import HTTPException
from PIL import Image
from sqlalchemy import event
from sqlalchemy.orm import Session

from workbench.domain.contracts import QueryScope
from workbench.domain.media import AssetRef, KnowledgeAssetScope
from workbench.domain.scope import ScopeError, check_scope
from workbench.security import membership
from workbench.storage.schema import (ContentRevision, Conversation, Document, DocumentVersion,
    KnowledgeBase, MediaAsset, RevisionDocument, SessionAttachment, User, uid)


class MediaError(ValueError):
    pass


@event.listens_for(Session, 'after_rollback')
def rollback_assets(session):
    for path in session.info.pop('new_media_paths', []):
        path.unlink(missing_ok=True)


@event.listens_for(Session, 'after_commit')
def commit_assets(session):
    session.info.pop('new_media_paths', None)


def _path(db, storage_key):
    root = Path(db.info['asset_root']).resolve()
    path = root / storage_key
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        raise MediaError('invalid_asset_path')
    return path


def _actor(db, scope, write=False):
    actor = db.get(User, scope.user_id, populate_existing=True)
    if not actor or actor.disabled:
        raise MediaError('asset_unavailable')
    if isinstance(scope, KnowledgeAssetScope):
        try:
            membership(db, scope.user_id, scope.kb_id, write=write)
        except HTTPException:
            raise MediaError('asset_unavailable') from None
        kb = db.get(KnowledgeBase, scope.kb_id, populate_existing=True)
        if not kb or kb.permission_epoch != scope.permission_epoch:
            raise MediaError('asset_unavailable')
    else:
        conversation = db.get(Conversation, scope.conversation_id, populate_existing=True)
        if not conversation or conversation.user_id != scope.user_id:
            raise MediaError('asset_unavailable')


def _ref(row):
    return AssetRef(**{field: getattr(row, field) for field in AssetRef.model_fields if field != 'asset_id'}, asset_id=row.id)


def get_asset(db, scope, asset_id):
    _actor(db, scope)
    row = db.get(MediaAsset, asset_id, populate_existing=True)
    if not row or row.deleted_at or row.owner_scope != scope.kind:
        raise MediaError('asset_unavailable')
    if isinstance(scope, KnowledgeAssetScope):
        if row.kb_id != scope.kb_id or not scope.revision_id:
            raise MediaError('asset_unavailable')
        try:
            check_scope(db, QueryScope(user_id=scope.user_id, revisions={scope.kb_id:scope.revision_id}, permission_epochs={scope.kb_id:scope.permission_epoch}))
        except ScopeError:
            raise MediaError('asset_unavailable') from None
        version = db.get(DocumentVersion,row.document_version_id)
        document = db.get(Document,version.document_id) if version else None
        content = db.get(ContentRevision,row.content_revision_id)
        mapping = db.get(RevisionDocument,(scope.revision_id,document.id)) if document else None
        if (not document or document.deleted_at or document.kb_id != scope.kb_id or not mapping
            or mapping.document_version_id != row.document_version_id
            or mapping.content_revision_id != row.content_revision_id
            or not content or content.document_version_id != version.id or content.status != 'ready'):
            raise MediaError('asset_unavailable')
    else:
        attachment = db.get(SessionAttachment,asset_id,populate_existing=True)
        if (row.user_id != scope.user_id or row.conversation_id != scope.conversation_id
            or not attachment or attachment.deleted_at or attachment.user_id != scope.user_id
            or attachment.conversation_id != scope.conversation_id):
            raise MediaError('asset_unavailable')
    return _ref(row)


def read_asset_bytes(db, scope, asset_id):
    ref = get_asset(db,scope,asset_id)
    row = db.get(MediaAsset,asset_id)
    try:
        data = _path(db,row.storage_key).read_bytes()
    except OSError:
        raise MediaError('asset_unavailable') from None
    if hashlib.sha256(data).hexdigest() != ref.sha256:
        raise MediaError('asset_integrity_failed')
    return data


def put_asset(db, scope, data: bytes, metadata: dict) -> AssetRef:
    _actor(db,scope,write=True)
    allowed={'document_version_id','content_revision_id','media_type','width','height','parent_asset_id','parent_transform','locator','parser_fingerprint'}
    if set(metadata) - allowed:
        raise MediaError('unsupported_asset_metadata')
    try:
        with Image.open(io.BytesIO(data)) as image:
            actual = {'PNG':'image/png','JPEG':'image/jpeg','WEBP':'image/webp'}.get(image.format)
            if actual != metadata['media_type'] or image.size != (metadata['width'],metadata['height']):
                raise MediaError('image_metadata_mismatch')
            image.verify()
    except (OSError,KeyError):
        raise MediaError('invalid_image') from None
    if isinstance(scope,KnowledgeAssetScope):
        version=db.get(DocumentVersion,metadata.get('document_version_id'))
        content=db.get(ContentRevision,metadata.get('content_revision_id'))
        document=db.get(Document,version.document_id) if version else None
        if (not version or not document or document.deleted_at or document.kb_id != scope.kb_id
            or not content or content.document_version_id != version.id):
            raise MediaError('asset_unavailable')
        ownership=dict(kb_id=scope.kb_id)
    else:
        if metadata.get('document_version_id') or metadata.get('content_revision_id'):
            raise MediaError('session_asset_has_document_identity')
        ownership=dict(conversation_id=scope.conversation_id)
    asset_id=uid()
    ref=AssetRef(asset_id=asset_id,owner_scope=scope.kind,sha256=hashlib.sha256(data).hexdigest(),
        **metadata, **({'conversation_id':scope.conversation_id} if scope.kind=='session' else {}))
    if ref.parent_asset_id:
        parent=db.get(MediaAsset,ref.parent_asset_id)
        if (not parent or parent.deleted_at or parent.owner_scope != scope.kind
            or parent.document_version_id != ref.document_version_id
            or parent.content_revision_id != ref.content_revision_id
            or parent.conversation_id != ref.conversation_id or ref.parent_transform is None):
            raise MediaError('invalid_parent_asset')
        a,b,c,d,e,f=ref.parent_transform
        if not all(math.isfinite(v) for v in ref.parent_transform) or abs(a*d-b*c)<1e-12:
            raise MediaError('invalid_parent_transform')
        for x,y in ((0,0),(ref.width,0),(0,ref.height),(ref.width,ref.height)):
            if not (0 <= a*x+c*y+e <= parent.width and 0 <= b*x+d*y+f <= parent.height):
                raise MediaError('crop_outside_parent')
    fields=ref.model_dump(mode='json',exclude={'asset_id','conversation_id'})
    row=MediaAsset(id=asset_id,user_id=scope.user_id,storage_key=f'media/{asset_id}',**ownership,**fields)
    path=_path(db,row.storage_key)
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    # No hash-based path sharing: deleting one identity cannot erase another.
    db.info.setdefault('new_media_paths',[]).append(path)
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as output:
        output.write(data)
    db.add(row); db.flush()
    if scope.kind=='session':
        db.add(SessionAttachment(asset_id=asset_id,conversation_id=scope.conversation_id,user_id=scope.user_id))
        db.flush()
    return ref
