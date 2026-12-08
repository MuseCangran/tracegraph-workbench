"""Ordered Office content. ZIP validation precedes any XML/image parsing."""
import io
import zipfile
from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from workbench.domain.media import ParsedDocument, TableCell, TableEvidence
from workbench.ingestion.media_parser import image_asset
from workbench.ingestion.text import Block

DOCX='application/vnd.openxmlformats-officedocument.wordprocessingml.document'


def validate_office_zip(data,max_expanded_bytes=100*1024*1024):
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError('invalid_office_archive') from None
    with archive:
        total=0
        for item in archive.infolist():
            total+=item.file_size
            if total>max_expanded_bytes or item.flag_bits & 1:
                raise ValueError('office_expansion_limit')
            if 'vbaproject' in item.filename.lower(): raise ValueError('office_macros_not_supported')


def parse_office(data:bytes,media_type:str,context)->ParsedDocument:
    if media_type not in OFFICE_TYPES: raise ValueError('office_format_not_supported')
    validate_office_zip(data)
    if media_type==XLSX:return parse_xlsx(data,context)
    if media_type==PPTX:return parse_pptx(data,context)
    document=Document(io.BytesIO(data));blocks=[];assets=[];blobs={};tables=[];warnings=[];seen_drawings=set()
    for ordinal,element in enumerate(document.element.body):
        locator={'kind':'docx','element_id':f'element-{ordinal}','ordinal':ordinal}
        if element.tag==qn('w:p'):
            paragraph=Paragraph(element,document)
            # Walk runs so an inline image stays between preceding/following text.
            for run_element in element.xpath("./w:r | ./w:hyperlink/w:r"):
                pending=''
                for child in run_element:
                    if child.tag==qn('w:t'): pending+=child.text or ''
                    elif child.tag in {qn('w:tab'),qn('w:br')}: pending+='\n'
                    elif child.tag==qn('w:drawing'):
                        if pending:
                            blocks.append(Block('paragraph',pending,None,None,[],locator));pending=''
                        embedded=child.xpath('.//a:blip')
                        if not embedded: warnings.append('docx_drawing_unparsed')
                        for blip in embedded:
                            rid=blip.get(qn('r:embed'))
                            if not rid:
                                warnings.append('docx_external_image_not_loaded');continue
                            try:
                                ref,raw=image_asset(document.part.related_parts[rid].blob,locator,context,len(assets)+1)
                                assets.append(ref);blobs[ref.asset_id]=raw
                                blocks.append(Block('image','Embedded image; inspect original',None,None,[],
                                    {**locator,'asset_id':ref.asset_id},'visual_proxy','visual_available'))
                            except (KeyError,ValueError,OSError): warnings.append('docx_image_unparsed')
                if pending: blocks.append(Block('paragraph',pending,None,None,[],locator))
            if element.xpath('.//w:pict'): warnings.append('docx_legacy_drawing_unparsed')
        elif element.tag==qn('w:tbl'):
            table=Table(element,document);cells=[];rows=[];cell_images=[]
            for row_index,row in enumerate(table.rows,1):
                rows.append([cell.text for cell in row.cells])
                for col,cell in enumerate(row.cells,1):
                    label='';n=col
                    while n: n,r=divmod(n-1,26);label=chr(65+r)+label
                    cells.append(TableCell(address=f'{label}{row_index}',value=cell.text))
                    cell_locator={**locator,'element_id':f'element-{ordinal}:cell-{label}{row_index}'}
                    if cell._tc.xpath('.//w:tbl'):warnings.append('docx_nested_table_unparsed')
                    if cell._tc.xpath('.//w:pict'):warnings.append('docx_legacy_drawing_unparsed')
                    drawings=cell._tc.xpath('.//w:drawing')
                    for drawing in drawings:
                        if drawing in seen_drawings:continue
                        seen_drawings.add(drawing)
                        blips=drawing.xpath('.//a:blip')
                        if not blips:warnings.append('docx_table_drawing_unparsed')
                        for blip in blips:
                            rid=blip.get(qn('r:embed'))
                            if not rid:warnings.append('docx_external_image_not_loaded');continue
                            try:
                                ref,raw=image_asset(document.part.related_parts[rid].blob,cell_locator,context,len(assets)+1)
                                assets.append(ref);blobs[ref.asset_id]=raw
                                cell_images.append(Block('image',f'Table cell {label}{row_index} image; inspect original',None,None,[],
                                    {**cell_locator,'asset_id':ref.asset_id},'visual_proxy','visual_available'))
                            except (KeyError,ValueError,OSError):warnings.append('docx_image_unparsed')
            tables.append(TableEvidence(table_id=f'table-{len(tables)+1}',document_version_id=context.document_version_id,
                content_revision_id='pending',locator=locator,cells=cells,headers=rows[0] if rows else []))
            blocks.append(Block('table','\n'.join('| '+' | '.join(row)+' |' for row in rows),None,None,[],{**locator,'table_id':tables[-1].table_id},'table_serialization'))
            blocks.extend(cell_images)
        elif element.tag!=qn('w:sectPr'):
            warnings.append('docx_body_element_unparsed')
    if not blocks: warnings.append('docx_empty')
    return ParsedDocument(parser_fingerprint=context.fingerprint,blocks=blocks,assets=assets,asset_data=blobs,tables=tables,warnings=warnings,
        status='partial' if warnings else 'complete')

XLSX='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
PPTX='application/vnd.openxmlformats-officedocument.presentationml.presentation'
OFFICE_TYPES={DOCX,XLSX,PPTX}
OFFICE_PARTS={'.docx':'word/document.xml','.xlsx':'xl/workbook.xml','.pptx':'ppt/presentation.xml'}


def _serialize_table(table):
    return '\n'.join(f'{cell.address}: {cell.value if cell.value is not None else "unknown"}' for cell in table.cells)


def parse_xlsx(data,context):
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter
    source=load_workbook(io.BytesIO(data),data_only=False,keep_links=False)
    cached=load_workbook(io.BytesIO(data),data_only=True,keep_links=False)
    tables=[];blocks=[];warnings=[];total=0
    try:
        for sheet in source:
            if context.guard:context.guard()
            total+=sheet.max_row*sheet.max_column
            if total>context.config.max_table_cells:raise ValueError('office_cell_limit')
            cells=[]
            for row in sheet:
                for cell in row:
                    value=cell.value;kind='native'
                    if cell.data_type=='f':
                        value=cached[sheet.title][cell.coordinate].value
                        kind='cached_formula' if value is not None else 'unknown'
                        if value is None:warnings.append('formula_cache_missing')
                    if value is not None and not isinstance(value,(str,int,float)):value=str(value)
                    cells.append(TableCell(address=cell.coordinate,value=value,value_kind=kind))
            headers=[str(sheet.cell(1,col).value or '') for col in range(1,sheet.max_column+1)]
            for merged in sheet.merged_cells.ranges:
                if merged.min_row==1:
                    for col in range(merged.min_col,merged.max_col+1):headers[col-1]=headers[merged.min_col-1]
            locator={'kind':'table','sheet':sheet.title,'cell_range':f'A1:{get_column_letter(sheet.max_column)}{sheet.max_row}'}
            table=TableEvidence(table_id=f'table-{len(tables)+1}',document_version_id=context.document_version_id,
                content_revision_id='pending',locator=locator,cells=cells,headers=headers,
                merged_ranges=[str(m) for m in sheet.merged_cells.ranges],hidden=sheet.sheet_state!='visible')
            tables.append(table)
            blocks.append(Block('table',_serialize_table(table),None,None,[],{**locator,'table_id':table.table_id},'table_serialization'))
    finally:source.close();cached.close()
    return ParsedDocument(parser_fingerprint=context.fingerprint,blocks=blocks,tables=tables,
        warnings=sorted(set(warnings)),status='partial' if warnings else 'complete')


def render_slides(data,context,numbers):
    """Only our isolated converter process group; never connects to an existing office."""
    import os, signal, shutil, subprocess, sys
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from xml.etree import ElementTree as ET
    from workbench.ingestion.media_parser import _cpu_env
    command=shutil.which(context.config.office_command)
    if not command:raise ValueError('render_unavailable')
    # Embedded workbooks also need validation before an office process sees them.
    def safe_archive(payload,depth=0):
        if depth>1:raise ValueError('render_nested_embedding')
        validate_office_zip(payload)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            for name in archive.namelist():
                if '/embeddings/' in name:
                    if not name.endswith('.xlsx'):raise ValueError('render_unsafe_embedding')
                    safe_archive(archive.read(name),depth+1)
                if name.endswith('.rels'):
                    if any(r.get('TargetMode')=='External' for r in ET.fromstring(archive.read(name))):
                        raise ValueError('render_external_relationship')
                if depth and name.endswith('.xml'):
                    if any(e.tag.rsplit('}',1)[-1]=='f' for e in ET.fromstring(archive.read(name)).iter()):
                        raise ValueError('render_embedded_formula')
    safe_archive(data)
    def run(args):
        process=subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True,env=_cpu_env())
        try:
            process.communicate(timeout=context.config.timeout_seconds)
            if process.returncode:raise ValueError('render_failed')
        except subprocess.TimeoutExpired:
            os.killpg(process.pid,signal.SIGKILL);process.communicate();raise ValueError('render_timeout') from None
    with TemporaryDirectory(prefix='workbench-slides-') as temp:
        root=Path(temp);source=root/'source.pptx';source.write_bytes(data)
        run([command,'-env:UserInstallation='+ (root/'profile').as_uri(),'--headless','--nologo','--nodefault','--norestore',
            '--convert-to','pdf:impress_pdf_Export','--outdir',temp,str(source)])
        rendered={}
        for number in numbers:
            if context.guard:context.guard()
            output=root/f'slide-{number}.png'
            run([sys.executable,'-m','workbench.ingestion.render_page',str(root/'source.pdf'),str(output),
                 '--page',str(number),'--scale',str(context.config.render_scale),'--max-pixels',str(context.config.max_pixels)])
            rendered[number]=output.read_bytes()
        return rendered


def parse_pptx(data,context):
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from openpyxl.utils import get_column_letter
    deck=Presentation(io.BytesIO(data));blocks=[];assets=[];blobs={};tables=[];warnings=[];render=[];total=0
    if len(deck.slides)>context.config.max_pages:raise ValueError('office_page_limit')
    for number,slide in enumerate(deck.slides,1):
        if context.guard:context.guard()
        complex_content=False
        for shape in slide.shapes:
            locator={'kind':'pptx','slide':number,'element_id':str(shape.shape_id)}
            if shape.has_text_frame and shape.text:
                blocks.append(Block('paragraph',shape.text,None,None,[],locator))
            if shape.shape_type==MSO_SHAPE_TYPE.PICTURE:
                try:
                    ref,raw=image_asset(shape.image.blob,locator,context,len(assets)+1)
                    assets.append(ref);blobs[ref.asset_id]=raw
                    blocks.append(Block('image','Slide picture; inspect original',None,None,[],{**locator,'asset_id':ref.asset_id},'visual_proxy','visual_available'))
                except (ValueError,OSError):complex_content=True
            elif shape.has_table:
                table=shape.table;total+=len(table.rows)*len(table.columns)
                if total>context.config.max_table_cells:raise ValueError('office_cell_limit')
                cells=[TableCell(address=f'{get_column_letter(c+1)}{r+1}',value=table.cell(r,c).text)
                       for r in range(len(table.rows)) for c in range(len(table.columns))]
                record=TableEvidence(table_id=f'table-{len(tables)+1}',document_version_id=context.document_version_id,
                    content_revision_id='pending',locator=locator,cells=cells,headers=[c.text for c in table.rows[0].cells])
                tables.append(record);blocks.append(Block('table',_serialize_table(record),None,None,[],{**locator,'table_id':record.table_id},'table_serialization'))
            elif shape.shape_type not in {MSO_SHAPE_TYPE.TEXT_BOX,MSO_SHAPE_TYPE.PLACEHOLDER}:complex_content=True
            if shape.has_chart:complex_content=True
        if complex_content:render.append(number)
    if render:
        try:
            for number,raw in render_slides(data,context,render).items():
                locator={'kind':'pptx','slide':number,'element_id':'rendered-slide'}
                ref,raw=image_asset(raw,locator,context,len(assets)+1);assets.append(ref);blobs[ref.asset_id]=raw
                blocks.append(Block('image','Rendered slide; inspect chart and layout',None,None,[],{**locator,'asset_id':ref.asset_id},'visual_proxy','visual_available'))
        except (ValueError,OSError) as exc:
            code=str(exc) if isinstance(exc,ValueError) else 'render_failed'
            warnings += [f'slide_{n}_{code}' for n in render]
    if not blocks:warnings.append('pptx_empty')
    return ParsedDocument(parser_fingerprint=context.fingerprint,blocks=blocks,assets=assets,asset_data=blobs,tables=tables,
        warnings=warnings,status='partial' if warnings else 'complete')
