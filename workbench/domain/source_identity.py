"""Immutable server-side source identity overlays; never mix metadata into body spans."""
import json
import os
from pathlib import Path
import re

from workbench.domain.contracts import fingerprint

FIELDS = ('title', 'url', 'source', 'published_at')


def source_identity(doc):
    meta = doc.get('metadata') or {}
    return {key: value for key in FIELDS
            if isinstance(value := doc.get(key, meta.get(key)), str) and value.strip()}


def manifest_root(asset_root=None):
    return Path(asset_root or os.environ.get('WORKBENCH_ASSET_ROOT', 'workbench-data/enterprise/assets')) / 'source-identities'


def install_source_manifest(payload, asset_root=None):
    if payload.get('schema') != 'source-identity-v1':
        raise ValueError('invalid_source_manifest_schema')
    mid = fingerprint(payload)
    root = manifest_root(asset_root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root / (mid + '.json')
    if path.exists():
        if load_source_manifest(mid, asset_root) != payload:
            raise ValueError('source_manifest_hash_mismatch')
        return mid
    with path.open('x', encoding='utf-8') as stream:
        json.dump(payload, stream, ensure_ascii=False, sort_keys=True)
        stream.write('\n')
    path.chmod(0o400)
    return mid


def load_source_manifest(mid, asset_root=None):
    if not re.fullmatch('[a-f0-9]{64}', mid):
        raise ValueError('invalid_source_manifest_identifier')
    root = manifest_root(asset_root).resolve()
    path = root / (mid + '.json')
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError('invalid_source_manifest_path')
    try:
        payload = json.loads(path.read_text())
    except (OSError, ValueError):
        raise ValueError('source_manifest_unavailable') from None
    if fingerprint(payload) != mid:
        raise ValueError('source_manifest_hash_mismatch')
    if payload.get('schema') != 'source-identity-v1':
        raise ValueError('invalid_source_manifest_schema')
    return payload


def bound_metadata(scope, document, version, manifest=None):
    if not scope.source_manifest_id:
        return {}
    manifest = manifest if manifest is not None else load_source_manifest(scope.source_manifest_id)
    rows = [row for row in manifest['documents'] if row['document_id'] == document.id]
    if len(rows) != 1:
        raise ValueError('source_manifest_document_missing')
    row = rows[0]
    if (row['kb_id'] != document.kb_id or row['revision_id'] != scope.revisions.get(document.kb_id)
            or row['version_id'] != version.id or row['sha256'] != version.sha256):
        raise ValueError('source_manifest_binding_mismatch')
    metadata = row['source_metadata']
    if set(metadata) - set(FIELDS) or any(not isinstance(v, str) for v in metadata.values()):
        raise ValueError('invalid_source_metadata')
    return metadata
