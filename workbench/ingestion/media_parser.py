"""CPU native text/OCR with retained page images and explicit partial results."""
import io
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import pdfplumber
from PIL import Image

from workbench.domain.contracts import fingerprint
from workbench.domain.media import AssetRef, ParsedDocument, VisualObservation
from workbench.ingestion.text import Block


@dataclass(frozen=True)
class ParseConfig:
    render_scale: float = 1.5
    timeout_seconds: int = 30
    max_pixels: int = 40000000
    max_pages: int = 300
    max_table_cells: int = 100000
    office_command: str = 'libreoffice'
    ocr_command: str = 'tesseract'
    ocr_language: str = 'eng'
    prompt_version: str = 'visual-transcription-v1'
    vision_enabled: bool = False

    @classmethod
    def from_env(cls):
        return cls(render_scale=float(os.getenv('WORKBENCH_MEDIA_RENDER_SCALE','1.5')),
            timeout_seconds=int(os.getenv('WORKBENCH_MEDIA_TIMEOUT_SECONDS','30')),
            max_pixels=int(os.getenv('WORKBENCH_MEDIA_MAX_PIXELS','40000000')),
            max_pages=int(os.getenv('WORKBENCH_MEDIA_MAX_PAGES','300')),
            max_table_cells=int(os.getenv('WORKBENCH_MEDIA_MAX_TABLE_CELLS','100000')),
            office_command=os.getenv('WORKBENCH_OFFICE_COMMAND','libreoffice'),
            ocr_command=os.getenv('WORKBENCH_OCR_COMMAND','tesseract'),
            ocr_language=os.getenv('WORKBENCH_OCR_LANGUAGE','eng'),
            vision_enabled=os.getenv('WORKBENCH_INGESTION_VISION','false').lower()=='true')


@dataclass
class ParseContext:
    document_version_id: str
    kb_id: str | None = None
    ingestion_job_id: str | None = None
    lease_token: str | None = None
    config: ParseConfig = field(default_factory=ParseConfig)
    provider: object | None = None
    guard: object | None = None

    @property
    def fingerprint(self):
        ocr=shutil.which(self.config.ocr_command)
        # Binary identity, not an unverified command/version declaration.
        ocr_hash=None
        if ocr:
            import hashlib
            ocr_hash=hashlib.sha256(Path(ocr).read_bytes()).hexdigest()
        office=shutil.which(self.config.office_command)
        import hashlib
        office_hash=hashlib.sha256(Path(office).read_bytes()).hexdigest() if office else None
        return fingerprint({'parser':'multimodal-v3','config':asdict(self.config),
            'pdfplumber':version('pdfplumber'),'pdfium':version('pypdfium2'),
            'pillow':version('pillow'),'docx':version('python-docx'),
            'ocr_binary_sha256':ocr_hash,'office_binary_sha256':office_hash,
            'openpyxl':version('openpyxl'),'python_pptx':version('python-pptx'),
            'vision':self.provider.config.key if self.provider else None})


def image_asset(data,locator,context,number):
    with Image.open(io.BytesIO(data)) as image:
        if image.width*image.height > context.config.max_pixels: raise ValueError('image_pixel_limit')
        image.load()
        output=io.BytesIO();image.convert('RGB').save(output,format='PNG')
        normalized=output.getvalue()
        import hashlib
        ref=AssetRef(asset_id=f'parsed-{number}',owner_scope='knowledge',
            document_version_id=context.document_version_id,sha256=hashlib.sha256(normalized).hexdigest(),
            media_type='image/png',width=image.width,height=image.height,
            locator=locator,parser_fingerprint=context.fingerprint)
        return ref,normalized


def _ocr(data,context):
    command=shutil.which(context.config.ocr_command)
    if not command: return '', 'ocr_unavailable'
    with TemporaryDirectory(prefix='workbench-ocr-') as temp:
        source=Path(temp)/'source.png';source.write_bytes(data)
        try:
            result=subprocess.run([command,str(source),'stdout','-l',context.config.ocr_language],
                timeout=context.config.timeout_seconds,capture_output=True,check=True,env=_cpu_env())
            text=result.stdout.decode('utf-8').strip()
            return text,None if text else 'ocr_no_text'
        except (subprocess.SubprocessError,UnicodeError,OSError):
            return '', 'ocr_failed'


def _cpu_env():
    return {**os.environ,'CUDA_VISIBLE_DEVICES':'','OMP_NUM_THREADS':'1','OPENBLAS_NUM_THREADS':'1','MKL_NUM_THREADS':'1','TOKENIZERS_PARALLELISM':'false'}


def _transcribe(ref,data,context):
    text,warning=_ocr(data,context)
    method='ocr'
    if not text and context.config.vision_enabled and context.provider:
        from workbench.models.vision import VisionImage, VisionRequest, inspect_images
        result=inspect_images(context.provider,VisionRequest(images=[VisionImage(ref.asset_id,data)],
            question='Transcribe visible content. Preserve numbers and uncertainty.',purpose='ingestion_vision'))
        return result[0],None
    return VisualObservation(observation_id='observation-'+ref.asset_id,asset_id=ref.asset_id,
        text=text,method=method,uncertainty='unknown'),warning


def parse_media(data:bytes,media_type:str,context:ParseContext)->ParsedDocument:
    if context.config.render_scale <= 0 or context.config.timeout_seconds <= 0:
        raise ValueError('invalid_parse_config')
    blocks=[];assets=[];blobs={};observations=[];warnings=[]
    if media_type.startswith('image/'):
        with Image.open(io.BytesIO(data)) as image:
            locator={'kind':'image','width':image.width,'height':image.height,'bbox':[0,0,image.width,image.height]}
        ref,raw=image_asset(data,locator,context,1);assets.append(ref);blobs[ref.asset_id]=raw
        observation,warning=_transcribe(ref,raw,context);observations.append(observation)
        if warning: warnings.append(warning)
        blocks.append(Block('image',observation.text or 'Image awaiting visual reading',None,None,[],
            {**locator,'asset_id':ref.asset_id},observation.method if observation.text else 'visual_proxy',
            'derived' if observation.text else 'partial'))
    elif media_type=='application/pdf':
        with TemporaryDirectory(prefix='workbench-pdf-') as temp:
            source=Path(temp)/'source.pdf';source.write_bytes(data)
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                if not pdf.pages or len(pdf.pages)>context.config.max_pages: raise ValueError('pdf_page_limit')
                for number,page in enumerate(pdf.pages,1):
                    if context.guard: context.guard()
                    text=page.extract_text() or ''
                    media_box=page.page_obj.mediabox
                    width,height=abs(media_box[2]-media_box[0]),abs(media_box[3]-media_box[1])
                    locator={'kind':'pdf','page':number,'page_width':width,'page_height':height,
                        'bbox':[0,0,width,height],'rotation':page.rotation % 360}
                    if text:
                        blocks.append(Block('paragraph',text,None,None,[],locator,'pdf_text_layer','reading_order_unverified'))
                    if not text or page.images or page.curves or page.rects or page.lines:
                        target=Path(temp)/f'page-{number}.png'
                        try:
                            subprocess.run([sys.executable,'-m','workbench.ingestion.render_page',str(source),str(target),
                                '--page',str(number),'--scale',str(context.config.render_scale),'--max-pixels',str(context.config.max_pixels)],
                                timeout=context.config.timeout_seconds,check=True,capture_output=True,env=_cpu_env())
                            ref,raw=image_asset(target.read_bytes(),locator,context,number)
                        except (subprocess.SubprocessError,OSError,ValueError):
                            warnings.append(f'page_{number}_render_failed');continue
                        assets.append(ref);blobs[ref.asset_id]=raw
                        observed='';method='visual_proxy'
                        if not text:
                            observation,warning=_transcribe(ref,raw,context);observations.append(observation)
                            observed=observation.text;method=observation.method if observed else 'visual_proxy'
                            if warning: warnings.append(warning)
                        blocks.append(Block('image',observed or f'Page {number} visual content; inspect original image',None,None,[],
                            {**locator,'asset_id':ref.asset_id},method,'derived' if observed else 'visual_available'))
                    page.close()
    else:
        raise ValueError('unsupported_media_type')
    return ParsedDocument(parser_fingerprint=context.fingerprint,blocks=blocks,assets=assets,asset_data=blobs,observations=observations,
        warnings=warnings,status='partial' if warnings else 'complete')
