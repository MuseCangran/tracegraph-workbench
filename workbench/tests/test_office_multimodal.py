"""Real Office parsers with generated, non-private synthetic documents."""
import io
import zipfile
import pytest
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from PIL import Image
from workbench.ingestion.office import parse_office, validate_office_zip
from workbench.ingestion.media_parser import ParseContext, ParseConfig

XLSX='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
PPTX='application/vnd.openxmlformats-officedocument.presentationml.presentation'

def workbook():
    book=Workbook();sheet=book.active;sheet.title='Latency'
    sheet.merge_cells('A1:B1');sheet['A1']='Latency (ms)'
    sheet['A2']=10;sheet['B2']=20;sheet['A3']='=SUM(A2:B2)'
    hidden=book.create_sheet('Internal');hidden.sheet_state='hidden';hidden.append(['Name','Value']);hidden.append(['x',1])
    out=io.BytesIO();book.save(out);return out.getvalue()

def slides():
    deck=Presentation();slide=deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1),Inches(1),Inches(3),Inches(1)).text='Synthetic latency'
    png=io.BytesIO();Image.new('RGB',(30,20),'blue').save(png,format='PNG');png.seek(0)
    slide.shapes.add_picture(png, Inches(1), Inches(2))
    data=CategoryChartData();data.categories=['A','B'];data.add_series('ms',[10,20])
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(3), Inches(2), Inches(3), Inches(3),data)
    out=io.BytesIO();deck.save(out);return out.getvalue()

def test_xlsx_preserves_merged_headers_hidden_sheets_and_unknown_formulas():
    parsed=parse_office(workbook(),XLSX,ParseContext(document_version_id='v'))
    table=parsed.tables[0]
    assert table.headers==['Latency (ms)','Latency (ms)']
    assert table.merged_ranges==['A1:B1']
    assert parsed.tables[1].hidden
    assert table.locator.sheet=='Latency'
    formula=next(c for c in table.cells if c.address=='A3')
    assert formula.value is None and formula.value_kind=='unknown'
    assert parsed.status=='partial' and 'formula_cache_missing' in parsed.warnings
    assert not any('=SUM' in b.text for b in parsed.blocks)

def test_xlsx_cell_limit_prevents_sparse_dimension_explosion():
    with pytest.raises(ValueError,match='office_cell_limit'):
        parse_office(workbook(),XLSX,ParseContext(document_version_id='v',config=ParseConfig(max_table_cells=2)))

def test_pptx_keeps_native_picture_and_reports_unrendered_chart():
    parsed=parse_office(slides(),PPTX,ParseContext(document_version_id='v',config=ParseConfig(office_command='missing-renderer-fixture')))
    assert parsed.status=='partial' and 'slide_1_render_unavailable' in parsed.warnings
    assert parsed.assets[0].locator.slide==1 and parsed.assets[0].locator.element_id
    assert parsed.asset_data[parsed.assets[0].asset_id].startswith(b'\x89PNG')
    assert any(b.text=='Synthetic latency' for b in parsed.blocks)

def test_pptx_render_retains_slide_identity(monkeypatch):
    import workbench.ingestion.office as office
    png=io.BytesIO();Image.new('RGB',(100,80),'white').save(png,format='PNG')
    monkeypatch.setattr(office,'render_slides',lambda data,context,numbers:{n:png.getvalue() for n in numbers})
    parsed=parse_office(slides(),PPTX,ParseContext(document_version_id='v'))
    assert parsed.status=='complete' and len(parsed.assets)==2
    assert parsed.assets[-1].locator.element_id=='rendered-slide'
    assert parsed.assets[-1].parser_fingerprint==parsed.parser_fingerprint

@pytest.mark.parametrize('name,error',[('huge.xml','office_expansion_limit'),('xl/vbaProject.bin','office_macros_not_supported')])
def test_office_archive_rejects_expansion_and_macros(name,error):
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w') as archive:archive.writestr(name,b'x'*100)
    with pytest.raises(ValueError,match=error):validate_office_zip(out.getvalue(),max_expanded_bytes=10 if name=='huge.xml' else 1000)

from workbench.tests.test_media_contracts import media_platform
from workbench.tests.test_agent_media_tools import tool_context

def test_xlsx_cells_reach_tool_and_run_source_api(tool_context,media_platform):
    from workbench.agent.tools import execute_tool
    from workbench.storage.schema import TableRecord,uid
    from fastapi.testclient import TestClient
    from workbench.enterprise import create_enterprise_app
    database,settings,ids,_,_,token,_=media_platform
    parsed=parse_office(workbook(),XLSX,ParseContext(document_version_id=ids['v1']))
    table=parsed.tables[0].model_copy(update={'table_id':uid(),'content_revision_id':ids['c1']})
    with database.transaction() as db:db.add(TableRecord(id=table.table_id,document_version_id=ids['v1'],content_revision_id=ids['c1'],payload=table.model_dump()))
    result=execute_tool(tool_context,{'name':'query_table','table_id':table.table_id,'operation':'select'})
    assert result.status=='ok' and result.data['merged_ranges']==['A1:B1']
    assert result.data['cells'][0]['unit']=='ms'
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token)
        source=client.get(f'/api/runs/{tool_context.run_id}/sources/{result.evidence_ids[0]}')
        assert source.status_code==200 and source.json()['table_result']['locator']['sheet']=='Latency'
    result=execute_tool(tool_context,{'name':'query_table','table_id':table.table_id,'operation':'sum'})
    assert result.status=='error' and result.stop_reason=='unknown_cell_value'

@pytest.mark.parametrize('suffix,factory',[('xlsx',workbook),('pptx',slides)])
def test_office_upload_accepts_actual_archive_only(media_platform,suffix,factory):
    from fastapi.testclient import TestClient
    from workbench.enterprise import create_enterprise_app
    database,settings,ids,_,_,token,_=media_platform
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token)
        url=f'/api/knowledge-bases/{ids["kb"]}/documents'
        valid=client.post(url,files={'file':('synthetic.'+suffix,factory())},headers={'X-Requested-With':'GraphRAG'})
        assert valid.status_code in {200,201,202},valid.text
        invalid=client.post(url,files={'file':('invalid.'+suffix,b'not office')},headers={'X-Requested-With':'GraphRAG'})
        assert invalid.status_code==415

def test_external_slide_relationship_is_not_rendered(tmp_path,monkeypatch):
    from workbench.ingestion.office import render_slides
    import subprocess
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**k:pytest.fail('converter must not start'))
    raw=io.BytesIO()
    with zipfile.ZipFile(raw,'w') as archive:
        archive.writestr('ppt/_rels/slide1.xml.rels','<Relationships><Relationship TargetMode="External" Target="https://example.invalid/picture"/></Relationships>')
    with pytest.raises(ValueError,match='render_external_relationship'):
        render_slides(raw.getvalue(),ParseContext(document_version_id='v'),[1])

def test_embedded_workbook_macros_cannot_reach_slide_renderer(monkeypatch):
    from workbench.ingestion.office import render_slides
    import subprocess
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**k:pytest.fail('converter must not start'))
    nested=io.BytesIO()
    with zipfile.ZipFile(nested,'w') as archive:archive.writestr('xl/vbaProject.bin',b'fixture')
    raw=io.BytesIO()
    with zipfile.ZipFile(raw,'w') as archive:archive.writestr('ppt/embeddings/chart.xlsx',nested.getvalue())
    with pytest.raises(ValueError,match='office_macros_not_supported'):
        render_slides(raw.getvalue(),ParseContext(document_version_id='v'),[1])
