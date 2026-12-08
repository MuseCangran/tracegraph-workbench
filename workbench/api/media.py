"""Authenticated media responses. Never expose filesystem paths."""
import io
import os

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, File
from pydantic import BaseModel, ConfigDict
from pathlib import Path
from fastapi.responses import Response
from PIL import Image
from sqlalchemy import select

from workbench.domain.media import KnowledgeAssetScope, SessionAssetScope
from workbench.media.store import MediaError, get_asset, put_asset, read_asset_bytes
from workbench.security import COOKIE_NAME, current_user, membership
from workbench.storage.schema import (Document, DocumentVersion, IndexRevision, KnowledgeBase, MediaAsset, RevisionDocument,
    Conversation, SessionAttachment, MediaCleanup, Job, OutboxEvent, uid, utcnow)


class ImportAttachment(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kb_id: str


def router(database, settings):
    routes=APIRouter(prefix='/api')

    def session():
        with database.transaction() as db:
            db.info['asset_root']=settings.asset_root
            yield db

    def actor(request:Request,db=Depends(session,scope='function')):
        return current_user(db,request.cookies.get(COOKIE_NAME))

    def load(db,user,asset_id,revision_id):
        row=db.get(MediaAsset,asset_id)
        if not row: raise HTTPException(404,'图片不可访问')
        if row.owner_scope=='session':
            scope=SessionAssetScope(user_id=user.id,conversation_id=row.conversation_id)
        else:
            kb=db.get(KnowledgeBase,row.kb_id)
            version=db.get(DocumentVersion,row.document_version_id)
            if not kb or not version: raise HTTPException(404,'图片不可访问')
            if revision_id is None:
                revision_id=db.scalar(select(RevisionDocument.revision_id).join(IndexRevision,IndexRevision.id==RevisionDocument.revision_id).where(
                    RevisionDocument.document_version_id==row.document_version_id,
                    RevisionDocument.content_revision_id==row.content_revision_id,IndexRevision.status=='ready').order_by(IndexRevision.created_at.desc()))
            scope=KnowledgeAssetScope(user_id=user.id,kb_id=row.kb_id,revision_id=revision_id,permission_epoch=kb.permission_epoch)
        try:
            ref=get_asset(db,scope,asset_id)
            return ref,read_asset_bytes(db,scope,asset_id)
        except MediaError:
            raise HTTPException(404,'图片不可访问') from None

    @routes.get('/media/{asset_id}')
    def original(asset_id:str,revision_id:str|None=None,db=Depends(session,scope='function'),user=Depends(actor)):
        ref,data=load(db,user,asset_id,revision_id)
        return Response(data,media_type=ref.media_type,headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})

    @routes.get('/media/{asset_id}/preview')
    def preview(asset_id:str,revision_id:str|None=None,db=Depends(session,scope='function'),user=Depends(actor)):
        _,data=load(db,user,asset_id,revision_id)
        with Image.open(io.BytesIO(data)) as image:
            image.thumbnail((1024,1024))
            output=io.BytesIO(); image.convert('RGB').save(output,format='PNG')
        return Response(output.getvalue(),media_type='image/png',headers={'Cache-Control':'no-store'})
    def conversation_scope(db,user,conversation_id):
        conversation=db.get(Conversation,conversation_id)
        if not conversation or conversation.user_id!=user.id or conversation.legacy_id:
            raise HTTPException(404,'会话不存在')
        return SessionAssetScope(user_id=user.id,conversation_id=conversation_id)

    @routes.post('/conversations',status_code=201)
    def new_conversation(db=Depends(session,scope='function'),user=Depends(actor)):
        conversation=Conversation(id=uid(),user_id=user.id,title='图片会话')
        db.add(conversation);db.flush()
        return {'id':conversation.id}

    @routes.post('/conversations/{conversation_id}/attachments',status_code=201)
    def upload_attachment(conversation_id:str,file:UploadFile=File(...),db=Depends(session,scope='function'),user=Depends(actor)):
        scope=conversation_scope(db,user,conversation_id)
        maximum=settings.max_upload_bytes or 50*1024*1024
        data=file.file.read(maximum+1)
        if not data or len(data)>maximum: raise HTTPException(413,'图片为空或超过上传限制')
        try:
            with Image.open(io.BytesIO(data)) as image:
                if image.width*image.height>40000000: raise ValueError('image_pixel_limit')
                media_type={'PNG':'image/png','JPEG':'image/jpeg','WEBP':'image/webp'}.get(image.format)
                if not media_type: raise ValueError('image_format_not_supported')
                metadata={'media_type':media_type,'width':image.width,'height':image.height,
                    'locator':{'kind':'image','width':image.width,'height':image.height,'bbox':[0,0,image.width,image.height]},
                    'parser_fingerprint':'session-upload-v1'}
            ref=put_asset(db,scope,data,metadata)
        except (ValueError,OSError):
            raise HTTPException(415,'图片格式无效') from None
        return ref.model_dump(mode='json')

    @routes.get('/conversations/{conversation_id}/attachments')
    def list_attachments(conversation_id:str,db=Depends(session,scope='function'),user=Depends(actor)):
        scope=conversation_scope(db,user,conversation_id)
        ids=db.scalars(select(SessionAttachment.asset_id).where(SessionAttachment.conversation_id==conversation_id,
            SessionAttachment.deleted_at.is_(None))).all()
        return [get_asset(db,scope,asset_id).model_dump(mode='json') for asset_id in ids]

    @routes.delete('/conversations/{conversation_id}/attachments/{asset_id}',status_code=202)
    def delete_attachment(conversation_id:str,asset_id:str,db=Depends(session,scope='function'),user=Depends(actor)):
        conversation_scope(db,user,conversation_id)
        row=db.get(SessionAttachment,asset_id)
        if not row or row.conversation_id!=conversation_id or row.user_id!=user.id:
            raise HTTPException(404,'图片不存在')
        row.deleted_at=utcnow();db.get(MediaAsset,asset_id).deleted_at=row.deleted_at
        if not db.get(MediaCleanup,asset_id): db.add(MediaCleanup(asset_id=asset_id))
        return {'asset_id':asset_id,'status':'cleanup_pending'}

    @routes.post('/conversations/{conversation_id}/attachments/{asset_id}/import',status_code=202)
    def import_attachment(conversation_id:str,asset_id:str,body:ImportAttachment,db=Depends(session,scope='function'),user=Depends(actor)):
        scope=conversation_scope(db,user,conversation_id)
        try:
            ref=get_asset(db,scope,asset_id);data=read_asset_bytes(db,scope,asset_id)
        except MediaError:
            raise HTTPException(404,'图片不可访问') from None
        membership(db,user.id,body.kb_id,write=True)
        kb=db.scalar(select(KnowledgeBase).where(KnowledgeBase.id==body.kb_id).with_for_update())
        if db.scalar(select(DocumentVersion.id).where(DocumentVersion.kb_id==kb.id,DocumentVersion.sha256==ref.sha256)):
            raise HTTPException(409,'知识库已包含相同内容')
        extension={'image/png':'.png','image/jpeg':'.jpg','image/webp':'.webp'}[ref.media_type]
        document=Document(id=uid(),kb_id=kb.id,name='attachment-'+asset_id[:8]+extension)
        db.add(document);db.flush()
        version_id=uid();relative=f'{kb.id}/{version_id}{extension}'
        target=settings.asset_root/relative;target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        db.info.setdefault('new_media_paths',[]).append(target)
        with os.fdopen(os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as output: output.write(data)
        version=DocumentVersion(id=version_id,document_id=document.id,kb_id=kb.id,number=1,sha256=ref.sha256,
            asset_path=relative,byte_size=len(data),media_type=ref.media_type)
        db.add(version);db.flush()
        job=Job(id=uid(),kb_id=kb.id,document_version_id=version_id)
        db.add(job);db.flush();db.add(OutboxEvent(job_id=job.id));kb.generation+=1
        return {'document_id':document.id,'version_id':version_id,'job_id':job.id}
    return routes
