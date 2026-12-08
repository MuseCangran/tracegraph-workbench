"""Versioned multimodal provenance. Derived observations never become native text."""
from typing import Annotated, Literal
from pydantic import Field, model_validator

from workbench.domain.contracts import Contract
from workbench.ingestion.text import Block


class Region(Contract):
    bbox: tuple[float, float, float, float]

    def bounds(self, width, height):
        x0,y0,x1,y1=self.bbox
        if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
            raise ValueError('region_outside_source')
        return self


class PdfLocator(Region):
    kind: Literal['pdf'] = 'pdf'
    page: int = Field(ge=1)
    page_width: float = Field(gt=0, allow_inf_nan=False)
    page_height: float = Field(gt=0, allow_inf_nan=False)
    rotation: Literal[0,90,180,270] = 0
    coordinate_origin: Literal['top_left'] = 'top_left'
    coordinate_units: Literal['pt'] = 'pt'

    @model_validator(mode='after')
    def valid(self):
        return self.bounds(self.page_width,self.page_height)


class ImageLocator(Region):
    kind: Literal['image'] = 'image'
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    coordinate_origin: Literal['top_left'] = 'top_left'
    coordinate_units: Literal['px'] = 'px'

    @model_validator(mode='after')
    def valid(self):
        return self.bounds(self.width,self.height)


class DocxLocator(Contract):
    kind: Literal['docx'] = 'docx'
    element_id: str = Field(min_length=1)
    ordinal: int = Field(ge=0)


class SlideLocator(Contract):
    kind: Literal['pptx'] = 'pptx'
    slide: int = Field(ge=1)
    element_id: str | None = None


class TableLocator(Contract):
    kind: Literal['table'] = 'table'
    sheet: str
    cell_range: str = Field(pattern=r'^[A-Z]+[1-9][0-9]*(:[A-Z]+[1-9][0-9]*)?$')


SourceLocator=Annotated[PdfLocator|ImageLocator|DocxLocator|SlideLocator|TableLocator,Field(discriminator='kind')]


def rotate_point(x, y, width, height, rotation):
    if rotation == 0: return x,y
    if rotation == 90: return height-y,x
    if rotation == 180: return width-x,height-y
    if rotation == 270: return y,width-x
    raise ValueError('invalid_rotation')


class KnowledgeAssetScope(Contract):
    kind: Literal['knowledge'] = 'knowledge'
    user_id: str
    kb_id: str
    # None only for ingestion before an index snapshot exists; read requires a revision.
    revision_id: str | None = None
    permission_epoch: int


class SessionAssetScope(Contract):
    kind: Literal['session'] = 'session'
    user_id: str
    conversation_id: str


AssetScope=Annotated[KnowledgeAssetScope|SessionAssetScope,Field(discriminator='kind')]


class AssetRef(Contract):
    asset_id: str
    owner_scope: Literal['knowledge','session']
    document_version_id: str | None = None
    content_revision_id: str | None = None
    conversation_id: str | None = None
    sha256: str
    media_type: Literal['image/png','image/jpeg','image/webp']
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    parent_asset_id: str | None = None
    # [a,b,c,d,e,f]: parent x=a*x+c*y+e; parent y=b*x+d*y+f.
    parent_transform: tuple[float,float,float,float,float,float] | None = None
    locator: SourceLocator
    parser_fingerprint: str


class VisualObservation(Contract):
    observation_id: str
    asset_id: str
    region: ImageLocator | None = None
    question: str | None = None
    text: str
    method: Literal['native','ocr','vision']
    model_fingerprint: str | None = None
    uncertainty: Literal['unknown','low','medium','high'] = 'unknown'
    run_id: str | None = None


class TableCell(Contract):
    address: str
    value: str | float | None
    unit: str | None = None
    value_kind: Literal['native','cached_formula','unknown'] = 'native'


class TableEvidence(Contract):
    table_id: str
    document_version_id: str
    content_revision_id: str
    locator: SourceLocator
    cells: list[TableCell]
    headers: list[str] = Field(default_factory=list)
    merged_ranges: list[str] = Field(default_factory=list)
    hidden: bool = False


class ParsedDocument(Contract):
    parser_fingerprint: str | None = None
    blocks: list[Block]
    assets: list[AssetRef] = Field(default_factory=list)
    asset_data: dict[str, bytes] = Field(default_factory=dict, exclude=True)
    tables: list[TableEvidence] = Field(default_factory=list)
    observations: list[VisualObservation] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    status: Literal['complete','partial','failed']
