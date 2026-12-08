"""Source-bound vision and deterministic, unit-preserving table operations."""
import io
import operator
import re
from decimal import Decimal

from PIL import Image
from sqlalchemy import select

from workbench.domain.media import ImageLocator, KnowledgeAssetScope, SessionAssetScope, TableCell, TableEvidence
from workbench.domain.scope import ScopeError, check_scope
from workbench.media.store import get_asset, read_asset_bytes
from workbench.models.vision import VisionImage, VisionRequest, inspect_images
from workbench.storage.schema import (ContentBlock, ContentRevision, Document, DocumentVersion,
    MediaAsset, RevisionDocument, TableRecord)


def asset_scope(db, scope, asset_id):
    row = db.get(MediaAsset, asset_id)
    if not row:
        raise ScopeError('source_unavailable')
    if row.owner_scope == 'session':
        if asset_id not in scope.attachment_ids or not scope.conversation_id:
            raise ScopeError('source_outside_scope')
        return SessionAssetScope(user_id=scope.user_id, conversation_id=scope.conversation_id)
    if scope.document_ids:
        version = db.get(DocumentVersion, row.document_version_id)
        if not version or version.document_id not in scope.document_ids:
            raise ScopeError('source_outside_scope')
    if row.kb_id not in scope.revisions:
        raise ScopeError('source_outside_scope')
    return KnowledgeAssetScope(user_id=scope.user_id, kb_id=row.kb_id,
        revision_id=scope.revisions[row.kb_id], permission_epoch=scope.permission_epochs[row.kb_id])


def document_identity(db, scope, version_id, content_id):
    check_scope(db, scope)
    version = db.get(DocumentVersion, version_id)
    document = db.get(Document, version.document_id) if version else None
    content = db.get(ContentRevision, content_id)
    rid = scope.revisions.get(document.kb_id) if document else None
    mapping = db.get(RevisionDocument, (rid, document.id)) if rid else None
    if scope.document_ids and (not document or document.id not in scope.document_ids):
        raise ScopeError('source_outside_scope')
    if (not document or document.deleted_at or not content or content.status != 'ready'
        or content.document_version_id != version_id or not mapping
        or mapping.document_version_id != version_id or mapping.content_revision_id != content_id):
        raise ScopeError('source_unavailable')
    from workbench.domain.source_identity import bound_metadata
    metadata = bound_metadata(scope, document, version)
    return dict(**({'source_metadata': metadata} if metadata else {}),
        kb_id=document.kb_id, index_revision=rid, document_id=document.id,
        document_version_id=version_id, content_revision_id=content_id,
        document_name=document.name, document_sha256=version.sha256)


def read_image(context, action):
    images, refs, regions, identities = [], [], [], []
    with context.database.transaction() as db:
        db.info['asset_root'] = context.settings.asset_root
        for asset_id, bbox in zip(action.asset_ids, action.regions or [None]*len(action.asset_ids)):
            scoped = asset_scope(db, context.scope, asset_id)
            ref = get_asset(db, scoped, asset_id)
            region = ImageLocator(width=ref.width, height=ref.height, bbox=bbox) if bbox else None
            raw = read_asset_bytes(db, scoped, asset_id)
            if region:
                # Integer pixel boundaries avoid an unrecorded fractional crop transform.
                if any(int(x) != x for x in region.bbox):
                    raise ValueError('region_requires_pixel_boundaries')
                with Image.open(io.BytesIO(raw)) as image:
                    output = io.BytesIO()
                    image.crop(tuple(int(x) for x in region.bbox)).save(output, format='PNG')
                    raw = output.getvalue()
            images.append(VisionImage(asset_id, raw, 'image/png' if region else ref.media_type))
            refs.append(ref); regions.append(region)
            identities.append(document_identity(db, context.scope, ref.document_version_id, ref.content_revision_id)
                if ref.owner_scope == 'knowledge' else dict(document_name='Conversation image'))
    observations = inspect_images(context.provider('vision'), VisionRequest(images=images, question=action.question))
    observations = [o.model_copy(update={'region':region}) for o,region in zip(observations,regions)]
    evidence = []
    for ref, observation, identity in zip(refs, observations, identities):
        evidence.append(dict(evidence_id='V'+observation.observation_id, source_kind='image', **identity,
            excerpt='', retrieval_text=observation.text, spans=[], retrieved_by=['read_image'],
            asset_refs=[ref.asset_id], observation_refs=[observation.observation_id],
            observations=[observation.model_dump(mode='json')], locator=ref.locator.model_dump(mode='json')))
    return dict(evidence=evidence, asset_ids=action.asset_ids, observations=observations,
        status='partial' if any(o.uncertainty in {'unknown','high'} for o in observations) else 'ok')


def _column(index):
    result = ''
    while index:
        index, rem = divmod(index-1, 26); result = chr(65+rem)+result
    return result


def load_table(db, scope, table_id):
    record = db.get(TableRecord, table_id)
    if record:
        identity = document_identity(db, scope, record.document_version_id, record.content_revision_id)
        table = TableEvidence.model_validate(record.payload)
        if table.table_id != record.id or table.document_version_id != record.document_version_id or table.content_revision_id != record.content_revision_id:
            raise ScopeError('source_unavailable')
        return header_units(table), identity
    # CSV legacy blocks retain one source row each, all in the same content snapshot.
    block = db.get(ContentBlock, table_id)
    if not block or block.locator.get('format') != 'csv':
        raise ScopeError('source_unavailable')
    content = db.get(ContentRevision, block.content_revision_id)
    identity = document_identity(db, scope, content.document_version_id, content.id)
    blocks = list(db.scalars(select(ContentBlock).where(ContentBlock.content_revision_id==content.id).order_by(ContentBlock.ordinal)))
    cells = []; headers = []
    for item in blocks:
        if item.locator.get('format') != 'csv': continue
        row_headers, values = item.locator['headers'], item.locator['cells']
        if not headers:
            headers = row_headers
            cells.extend(TableCell(address=_column(i)+'1',value=v) for i,v in enumerate(headers,1))
        row = item.locator['row_start']
        cells.extend(TableCell(address=_column(i)+str(row),value=v) for i,v in enumerate(values,1))
    table = TableEvidence(table_id=table_id, document_version_id=content.document_version_id,content_revision_id=content.id,
        locator={'kind':'table','sheet':'CSV','cell_range':f'A1:{_column(len(headers))}{max(int(re.search(r"\d+$",c.address)[0]) for c in cells)}'},cells=cells,headers=headers)
    return header_units(table), identity


def header_units(table):
    units = {}
    for i, header in enumerate(table.headers, 1):
        match = re.search(r'[（(]([^()（）]+)[)）]\s*$', header)
        if match: units[_column(i)] = match[1].strip()
    return table.model_copy(update={'cells':[
        c.model_copy(update={'unit':units.get(re.match('[A-Z]+',c.address)[0])})
        if not c.unit and re.search(r'\d+$',c.address)[0] != '1' else c for c in table.cells]})


def quantity(cell):
    if cell.value is None or cell.value_kind == 'unknown': raise ValueError('unknown_cell_value')
    match = re.fullmatch(r'\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(.*?)\s*',str(cell.value))
    if not match: raise ValueError('non_numeric_cell')
    unit = cell.unit or match[2] or None
    if cell.unit and match[2] and cell.unit != match[2]: raise ValueError('mixed_units')
    return Decimal(match[1]), unit


def query_table(context, action):
    with context.database.transaction() as db:
        table, identity = load_table(db, context.scope, action.table_id)
    columns = {re.match('[A-Z]+',c.address)[0] for c in table.cells}
    if set(action.columns)-columns or any(f.column not in columns for f in action.filters):
        raise ValueError('unknown_column')
    rows = {}
    for cell in table.cells:
        col, row = re.fullmatch(r'([A-Z]+)([1-9][0-9]*)',cell.address).groups()
        if table.headers and row == '1': continue
        rows.setdefault(row,{})[col] = cell
    operations = {'eq':operator.eq,'ne':operator.ne,'lt':operator.lt,'le':operator.le,'gt':operator.gt,'ge':operator.ge}
    selected, filter_cells = [], []
    for row in rows.values():
        accepted = True
        for rule in action.filters:
            cell = row.get(rule.column)
            if cell is None: raise ValueError('unknown_cell_value')
            if rule.operator in {'eq','ne'}:
                matched = operations[rule.operator](str(cell.value), rule.value)
            else:
                left,unit = quantity(cell); right,other = quantity(TableCell(address=cell.address,value=rule.value))
                if unit != other: raise ValueError('mixed_units')
                matched = operations[rule.operator](left,right)
            filter_cells.append(cell.model_dump())
            accepted = accepted and matched
        if accepted:
            selected.extend(c for col,c in row.items() if not action.columns or col in action.columns)
    result = dict(operation=action.operation, cells=[c.model_dump() for c in selected], filter_cells=filter_cells,
        value=None, unit=None, table_id=table.table_id, hidden=table.hidden, merged_ranges=table.merged_ranges, headers=table.headers, locator=table.locator.model_dump(mode='json'))
    if action.operation == 'count': result.update(value=str(sum(1 for _ in {re.search(r'\d+$',c.address)[0] for c in selected})),unit='rows')
    elif action.operation != 'select':
        if not selected: raise ValueError('no_matching_cells')
        numbers = [quantity(c) for c in selected]
        units = {u for _,u in numbers}
        if None in units: raise ValueError('missing_unit')
        if len(units) != 1: raise ValueError('mixed_units')
        values = [v for v,_ in numbers]
        if action.operation == 'compare':
            if len(values) != 2: raise ValueError('compare_requires_two_cells')
            value = 'equal' if values[0] == values[1] else 'less' if values[0] < values[1] else 'greater'
        else: value = str({'sum':sum,'min':min,'max':max}[action.operation](values))
        result.update(value=value,unit=numbers[0][1])
    from workbench.domain.contracts import fingerprint
    evidence = dict(evidence_id='T'+fingerprint([action.model_dump(),result]),source_kind='table',**identity,
        excerpt='',retrieval_text=str(result),spans=[],retrieved_by=['query_table'],table_result=result,locator=result['locator'])
    return dict(evidence=[evidence], data=result)
