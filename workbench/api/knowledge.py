"""Authenticated knowledge management and durable asynchronous ingestion."""

import hashlib
import os
from pathlib import Path
from typing import Literal

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from workbench.security import (
    COOKIE_NAME,
    current_user,
    membership,
    new_session,
    token_hash,
    verify_password,
)
from workbench.storage.schema import (
    AuditEvent,
    AuthSession,
    Chunk,
    ContentBlock,
    Document,
    DocumentVersion,
    Job,
    JobAttempt,
    KnowledgeBase,
    LegacyConversation,
    Membership,
    OutboxEvent,
    User,
    uid,
    utcnow,
)
from workbench.workers.ingest import finish


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Login(StrictModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=1024)
    model_config = ConfigDict(extra="forbid")


class CreateKB(StrictModel):
    name: str = Field(min_length=1, max_length=120)


class MemberChange(StrictModel):
    email: str = Field(min_length=3, max_length=254)
    role: Literal["admin", "editor", "reader"]


def job_payload(job):
    return {
        key: getattr(job, key)
        for key in (
            "id",
            "kb_id",
            "document_version_id",
            "kind",
            "status",
            "stage",
            "attempt_count",
            "cancel_requested",
            "error_code",
            "error_message",
            "created_at",
            "finished_at",
        )
    }


def version_payload(version):
    return {
        key: getattr(version, key)
        for key in (
            "id",
            "number",
            "sha256",
            "byte_size",
            "status",
            "media_type",
            "parser_version",
            "created_at",
        )
    }


def router(database, settings):
    routes = APIRouter(prefix="/api")

    def session():
        with database.transaction() as db:
            yield db

    def user(request: Request, db=Depends(session, scope="function")):
        return current_user(db, request.cookies.get(COOKIE_NAME))

    def audit(db, actor, action, identifier, kb_id=None):
        db.add(
            AuditEvent(
                user_id=actor.id, kb_id=kb_id, action=action, object_id=identifier
            )
        )

    def version_ready(db, version):
        from workbench.storage.schema import IndexRevision, RevisionDocument

        kb = db.get(KnowledgeBase, version.kb_id)
        if not kb or not kb.active_index_revision_id:
            return False
        revision = db.get(IndexRevision, kb.active_index_revision_id)
        mapping = db.get(
            RevisionDocument, (kb.active_index_revision_id, version.document_id)
        )
        return bool(
            revision
            and revision.status == "ready"
            and mapping
            and mapping.document_version_id == version.id
            and mapping.content_revision_id == version.content_revision_id
        )

    def document_access(db, actor, document_id, write=False):
        document = db.scalar(
            select(Document)
            .where(Document.id == document_id)
            .execution_options(populate_existing=True)
        )
        if document is None or document.deleted_at:
            raise HTTPException(404, "文档不存在或已删除")
        membership(db, actor.id, document.kb_id, write=write)
        return document

    def version_access(db, actor, version_id):
        version = db.get(DocumentVersion, version_id)
        if version is None:
            raise HTTPException(404, "版本不存在")
        return version, document_access(db, actor, version.document_id)

    @routes.post("/session")
    def login(body: Login, response: Response, request: Request, db=Depends(session, scope="function")):
        from workbench.runtime.admission import AdmissionPolicy,AdmissionError,admit_request,release_request
        key=hashlib.sha256((request.client.host if request.client else 'unknown').encode()).hexdigest()
        try:
            with database.transaction() as rate_db:
                request_id=uid()
                token=admit_request(rate_db,'login',key,request_id,AdmissionPolicy(
                    window_seconds=settings.request_window_seconds,window_requests=settings.login_window_requests,
                    user_slots=100,global_slots=1000,lease_seconds=30))
                release_request(rate_db,'login',request_id,token)
        except AdmissionError as exc:raise HTTPException(429,str(exc),headers={'Retry-After':str(settings.request_window_seconds)}) from None
        actor = db.scalar(
            select(User).where(
                User.email == body.email.strip().lower(), User.disabled.is_(False)
            )
        )
        if actor is None or not verify_password(body.password, actor.password_hash):
            raise HTTPException(401, "账号或密码错误")
        token = new_session(db, actor, settings.session_hours)
        # Commit before setting a successful cookie/response.
        db.flush()
        response.set_cookie(
            COOKIE_NAME,
            token,
            max_age=settings.session_hours * 3600,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="strict",
            path="/",
        )
        return {"id": actor.id, "email": actor.email}

    @routes.get("/session")
    def get_session(actor=Depends(user)):
        return {"id": actor.id, "email": actor.email}

    @routes.delete("/session", status_code=204)
    def logout(
        request: Request,
        response: Response,
        db=Depends(session, scope="function"),
        actor=Depends(user),
    ):
        row = db.get(AuthSession, token_hash(request.cookies[COOKIE_NAME]))
        db.delete(row)
        response.delete_cookie(COOKIE_NAME, path="/")

    @routes.get("/knowledge-bases")
    def list_kbs(db=Depends(session, scope="function"), actor=Depends(user)):
        rows = db.execute(
            select(KnowledgeBase, Membership.role)
            .join(Membership, KnowledgeBase.id == Membership.kb_id)
            .where(Membership.user_id == actor.id)
            .order_by(KnowledgeBase.created_at)
        ).all()
        return [
            {"id": kb.id, "name": kb.name, "role": role, "created_at": kb.created_at}
            for kb, role in rows
        ]

    @routes.post("/knowledge-bases", status_code=201)
    def create_kb(
        body: CreateKB, db=Depends(session, scope="function"), actor=Depends(user)
    ):
        kb = KnowledgeBase(id=uid(), name=body.name, created_by=actor.id)
        db.add(kb)
        db.flush()
        db.add(Membership(kb_id=kb.id, user_id=actor.id, role="admin"))
        audit(db, actor, "knowledge_base.created", kb.id, kb.id)
        return {"id": kb.id, "name": kb.name, "role": "admin"}

    @routes.get("/knowledge-bases/{kb_id}/members")
    def members(kb_id: str, db=Depends(session, scope="function"), actor=Depends(user)):
        membership(db, actor.id, kb_id, admin=True)
        rows = db.execute(
            select(User, Membership.role)
            .join(Membership, User.id == Membership.user_id)
            .where(Membership.kb_id == kb_id)
        ).all()
        return [
            {"user_id": person.id, "email": person.email, "role": role}
            for person, role in rows
        ]

    @routes.put("/knowledge-bases/{kb_id}/members")
    def set_member(
        kb_id: str,
        body: MemberChange,
        db=Depends(session, scope="function"),
        actor=Depends(user),
    ):
        db.scalar(
            select(KnowledgeBase).where(KnowledgeBase.id == kb_id).with_for_update()
        )
        membership(db, actor.id, kb_id, admin=True)
        target = db.scalar(
            select(User).where(
                User.email == body.email.lower(), User.disabled.is_(False)
            )
        )
        if target is None:
            raise HTTPException(404, "账号不存在，请先由管理员创建账号")
        row = db.get(Membership, (kb_id, target.id))
        if row and row.role == "admin" and body.role != "admin":
            ensure_other_admin(db, kb_id, target.id)
        if row:
            row.role = body.role
        else:
            db.add(Membership(kb_id=kb_id, user_id=target.id, role=body.role))
        db.get(KnowledgeBase, kb_id).permission_epoch += 1
        audit(db, actor, "membership.updated", target.id, kb_id)
        return {"user_id": target.id, "email": target.email, "role": body.role}

    def ensure_other_admin(db, kb_id, user_id):
        others = db.scalar(
            select(func.count())
            .select_from(Membership)
            .where(
                Membership.kb_id == kb_id,
                Membership.role == "admin",
                Membership.user_id != user_id,
            )
        )
        if not others:
            raise HTTPException(409, "知识库必须保留至少一名管理员")

    @routes.delete("/knowledge-bases/{kb_id}/members/{user_id}", status_code=204)
    def remove_member(
        kb_id: str,
        user_id: str,
        db=Depends(session, scope="function"),
        actor=Depends(user),
    ):
        db.scalar(
            select(KnowledgeBase).where(KnowledgeBase.id == kb_id).with_for_update()
        )
        membership(db, actor.id, kb_id, admin=True)
        row = db.get(Membership, (kb_id, user_id))
        if row is None:
            raise HTTPException(404, "成员不存在")
        if row.role == "admin":
            ensure_other_admin(db, kb_id, user_id)
        db.delete(row)
        db.get(KnowledgeBase, kb_id).permission_epoch += 1
        audit(db, actor, "membership.revoked", user_id, kb_id)

    @routes.get("/knowledge-bases/{kb_id}/documents")
    def list_documents(
        kb_id: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=100),
        db=Depends(session, scope="function"),
        actor=Depends(user),
    ):
        membership(db, actor.id, kb_id)
        where = (Document.kb_id == kb_id, Document.deleted_at.is_(None))
        documents = db.scalars(
            select(Document)
            .where(*where)
            .order_by(Document.created_at.desc())
            .offset(offset)
            .limit(limit)
        ).all()
        items = []
        for document in documents:
            version = db.scalar(
                select(DocumentVersion)
                .where(DocumentVersion.document_id == document.id)
                .order_by(DocumentVersion.number.desc())
                .limit(1)
            )
            job = db.scalar(
                select(Job).where(
                    Job.document_version_id == version.id, Job.kind == "ingest"
                )
            )
            items.append({
                "id": document.id,
                "name": document.name,
                "created_at": document.created_at,
                "version": version_payload(version),
                "job": job_payload(job),
                "query_ready": version_ready(db, version),
            })
        return {
            "items": items,
            "total": db.scalar(
                select(func.count()).select_from(Document).where(*where)
            ),
            "offset": offset,
            "limit": limit,
        }

    def upload(kb_id, file, db, actor, document_id=None):
        db.scalar(
            select(KnowledgeBase).where(KnowledgeBase.id == kb_id).with_for_update()
        )
        membership(db, actor.id, kb_id, write=True)
        name = (file.filename or "").replace("\\", "/").split("/")[-1]
        suffix = Path(name).suffix.lower()
        if (
            suffix not in {".txt", ".md", ".markdown", ".csv", ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".docx", ".xlsx", ".pptx"}
            or len(name) > 255
        ):
            raise HTTPException(
                415,
                "支持 TXT / Markdown / CSV / PDF / PNG / JPEG / WebP / DOCX / XLSX / PPTX；扫描内容需要 OCR 或视觉配置",
            )
        from workbench.runtime.uploads import read_upload
        try:data=read_upload(file.file,settings.max_upload_bytes)
        except ValueError:raise HTTPException(413,'文件超过大小限制') from None
        if not data:
            raise HTTPException(422, "文件为空")
        try:
            if suffix == ".pdf":
                if not data.startswith(b"%PDF-"):
                    raise ValueError("invalid_pdf_signature")
                text = "validated_pdf_signature"
            elif suffix in {'.png','.jpg','.jpeg','.webp'}:
                import io
                from PIL import Image
                with Image.open(io.BytesIO(data)) as image:
                    expected={'.png':'PNG','.jpg':'JPEG','.jpeg':'JPEG','.webp':'WEBP'}[suffix]
                    if image.format!=expected: raise ValueError('invalid_image_format')
                    image.verify()
                text='validated_image'
            elif suffix in {'.docx','.xlsx','.pptx'}:
                from workbench.ingestion.office import validate_office_zip, OFFICE_PARTS
                validate_office_zip(data)
                import io, zipfile
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    if OFFICE_PARTS[suffix] not in archive.namelist():raise ValueError('office_format_mismatch')
                text='validated_office_archive'
            else:
                text = data.decode("utf-8-sig")
            if "\x00" in text or any(ord(c) < 32 and c not in "\n\r\t" for c in text):
                raise ValueError("binary")
        except (UnicodeError, ValueError, OSError):
            raise HTTPException(
                415, "文件必须是 UTF-8 文本，不能用修改后缀的二进制文件"
            ) from None
        digest = hashlib.sha256(data).hexdigest()
        document = (
            document_access(db, actor, document_id, write=True) if document_id else None
        )
        duplicate = db.scalar(
            select(DocumentVersion).where(
                DocumentVersion.kb_id == kb_id, DocumentVersion.sha256 == digest
            )
        )
        if duplicate:
            existing = db.get(Document, duplicate.document_id)
            if existing.deleted_at:
                raise HTTPException(409, "相同内容已有删除记录，请使用修订后的文件")
            if document and duplicate.document_id != document.id:
                raise HTTPException(409, "相同内容属于知识库中的另一份文档")
            job = db.scalar(
                select(Job).where(
                    Job.document_version_id == duplicate.id, Job.kind == "ingest"
                )
            )
            return {
                "duplicate": True,
                "document_id": duplicate.document_id,
                "version_id": duplicate.id,
                "job_id": job.id,
            }
        if document is None:
            document = Document(id=uid(), kb_id=kb_id, name=name)
            db.add(document)
            db.flush()
        number = (
            db.scalar(
                select(func.max(DocumentVersion.number)).where(
                    DocumentVersion.document_id == document.id
                )
            )
            or 0
        ) + 1
        version_id, job_id = uid(), uid()
        relative = f"{kb_id}/{version_id}{suffix}"
        target = settings.asset_root / relative
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # New UUID asset: never overwrite an existing document/version.
        from workbench.runtime.uploads import copy_upload
        file.file.seek(0)
        copied_digest,copied_size=copy_upload(file.file,target,settings.max_upload_bytes)
        if copied_digest!=digest:
            target.unlink(missing_ok=True)
            raise HTTPException(409,'上传内容发生变化')
        from sqlalchemy import event as sql_event
        sql_event.listen(db,'after_rollback',lambda session:target.unlink(missing_ok=True),once=True)
        db.add(
            DocumentVersion(
                id=version_id,
                document_id=document.id,
                kb_id=kb_id,
                number=number,
                sha256=digest,
                asset_path=relative,
                byte_size=len(data),
                media_type={
                    ".txt": "text/plain",
                    ".csv": "text/csv",
                    ".pdf": "application/pdf",
                    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
                    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                }.get(suffix, "text/markdown"),
            )
        )
        db.flush()
        db.add(Job(id=job_id, kb_id=kb_id, document_version_id=version_id))
        db.flush()
        db.add(OutboxEvent(job_id=job_id))
        db.get(KnowledgeBase, kb_id).generation += 1
        audit(db, actor, "document.uploaded", version_id, kb_id)
        return {
            "duplicate": False,
            "document_id": document.id,
            "version_id": version_id,
            "job_id": job_id,
        }

    @routes.post("/knowledge-bases/{kb_id}/documents", status_code=202)
    def create_document(
        kb_id: str,
        file: UploadFile,
        db=Depends(session, scope="function"),
        actor=Depends(user),
    ):
        return upload(kb_id, file, db, actor)

    @routes.post("/documents/{document_id}/versions", status_code=202)
    def new_version(
        document_id: str,
        file: UploadFile,
        db=Depends(session, scope="function"),
        actor=Depends(user),
    ):
        document = document_access(db, actor, document_id, write=True)
        return upload(document.kb_id, file, db, actor, document_id)

    @routes.get("/documents/{document_id}/versions")
    def versions(
        document_id: str, db=Depends(session, scope="function"), actor=Depends(user)
    ):
        document_access(db, actor, document_id)
        return [
            version_payload(v)
            for v in db.scalars(
                select(DocumentVersion)
                .where(DocumentVersion.document_id == document_id)
                .order_by(DocumentVersion.number.desc())
            )
        ]

    @routes.get("/document-versions/{version_id}/blocks")
    def blocks(
        version_id: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
        db=Depends(session, scope="function"),
        actor=Depends(user),
    ):
        version, document = version_access(db, actor, version_id)
        rows = db.scalars(
            select(ContentBlock)
            .where(
                ContentBlock.document_version_id == version_id,
                ContentBlock.content_revision_id == version.content_revision_id,
            )
            .order_by(ContentBlock.ordinal)
            .offset(offset)
            .limit(limit)
        )
        return {
            "version": version_payload(version),
            "document_name": document.name,
            "query_ready": version_ready(db, version),
            "items": [
                {
                    "id": b.id,
                    "kind": b.kind,
                    "text": b.text,
                    "locator": b.locator,
                    "heading_path": b.heading_path,
                    "quality_status": b.quality_status,
                }
                for b in rows
            ],
            "total": db.scalar(
                select(func.count())
                .select_from(ContentBlock)
                .where(
                    ContentBlock.document_version_id == version_id,
                    ContentBlock.content_revision_id == version.content_revision_id,
                )
            ),
            "chunk_count": db.scalar(
                select(func.count())
                .select_from(Chunk)
                .where(
                    Chunk.document_version_id == version_id,
                    Chunk.content_revision_id == version.content_revision_id,
                    Chunk.role == "leaf",
                )
            ),
        }

    @routes.get("/document-versions/{version_id}/original")
    def original(
        version_id: str, db=Depends(session, scope="function"), actor=Depends(user)
    ):
        version, document = version_access(db, actor, version_id)
        path = (settings.asset_root / version.asset_path).resolve()
        if not path.is_relative_to(settings.asset_root.resolve()) or not path.is_file():
            raise HTTPException(404, "原件不可用")
        return FileResponse(
            path,
            filename=document.name,
            media_type="application/octet-stream",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @routes.delete("/documents/{document_id}", status_code=202)
    def delete_document(
        document_id: str, db=Depends(session, scope="function"), actor=Depends(user)
    ):
        document = document_access(db, actor, document_id, write=True)
        db.scalar(
            select(KnowledgeBase)
            .where(KnowledgeBase.id == document.kb_id)
            .with_for_update()
        )
        membership(db, actor.id, document.kb_id, write=True)
        versions = db.scalars(
            select(DocumentVersion).where(DocumentVersion.document_id == document_id)
        ).all()
        # Worker commits lock job before document; acquire in that same order.
        jobs = db.scalars(
            select(Job)
            .where(Job.document_version_id.in_([v.id for v in versions]))
            .order_by(Job.id)
            .with_for_update()
        ).all()
        db.scalar(select(Document).where(Document.id == document_id).with_for_update())
        document.deleted_at = utcnow()
        kb = db.get(KnowledgeBase, document.kb_id)
        kb.generation += 1
        kb.permission_epoch += 1
        from workbench.ingestion.artifact_cache import invalidate_kb
        invalidate_kb(db, document.kb_id)
        # Invalidate the entire derived snapshot: reports may contain deleted sources.
        kb.active_index_revision_id = None
        from workbench.storage.schema import IndexRevision, RevisionDocument

        affected = db.scalars(
            select(IndexRevision)
            .join(RevisionDocument, RevisionDocument.revision_id == IndexRevision.id)
            .where(RevisionDocument.document_id == document_id)
        ).all()
        for revision in affected:
            revision.status = "invalidated"
            # Request receipts can contain source text too. A deleted snapshot
            # must never supply replay payloads to a later build.
            from workbench.storage.schema import ModelCall
            for call in db.scalars(select(ModelCall).where(ModelCall.revision_id == revision.id)):
                call.details = {k: v for k, v in call.details.items()
                                if k not in {"request", "response", "replay_response"}}
            build_job = db.get(Job, revision.job_id) if revision.job_id else None
            if build_job and build_job.status not in {"queued", "running"}:
                purge_kind = "purge_" + revision.id
                if not db.scalar(select(Job.id).where(Job.kind == purge_kind)):
                    purge = Job(
                        id=uid(),
                        kb_id=document.kb_id,
                        document_version_id=versions[0].id,
                        kind=purge_kind,
                    )
                    db.add(purge)
                    db.flush()
                    db.add(OutboxEvent(job_id=purge.id))
        for job in jobs:
            if job.status in {"queued", "running"}:
                job.cancel_requested = True
                if job.status == "queued":
                    finish(db, job, "cancelled")
        cleanup = []
        for version in versions:
            version.status = "deleted"
            job = Job(
                id=uid(),
                kb_id=document.kb_id,
                document_version_id=version.id,
                kind="cleanup",
            )
            db.add(job)
            db.flush()
            db.add(OutboxEvent(job_id=job.id))
            cleanup.append(job.id)
        audit(db, actor, "document.deleted", document_id, document.kb_id)
        return {"deleted": True, "cleanup_job_ids": cleanup}

    @routes.get("/jobs/{job_id}")
    def get_job(
        job_id: str, db=Depends(session, scope="function"), actor=Depends(user)
    ):
        job = db.get(Job, job_id)
        if job is None:
            raise HTTPException(404, "任务不存在")
        membership(db, actor.id, job.kb_id)
        attempts = db.scalars(
            select(JobAttempt)
            .where(JobAttempt.job_id == job_id)
            .order_by(JobAttempt.number)
        ).all()
        pending = db.scalar(
            select(func.count())
            .select_from(OutboxEvent)
            .where(OutboxEvent.job_id == job_id, OutboxEvent.sent_at.is_(None))
        )
        from workbench.models.workload import summarize_requests
        from workbench.storage.schema import ModelCall
        model_usage = summarize_requests(db.scalars(select(ModelCall).where(ModelCall.ingestion_job_id == job.id)).all())
        return {
            **job_payload(job),
            "model_usage": model_usage,
            "pending_delivery": bool(pending),
            "attempts": [
                {
                    "number": a.number,
                    "status": a.status,
                    "error_code": a.error_code,
                    "started_at": a.created_at,
                    "finished_at": a.finished_at,
                }
                for a in attempts
            ],
        }

    @routes.post("/jobs/{job_id}/{action}")
    def control_job(
        job_id: str,
        action: Literal["retry", "cancel"],
        db=Depends(session, scope="function"),
        actor=Depends(user),
    ):
        job = db.get(Job, job_id)
        if job is None:
            raise HTTPException(404, "任务不存在")
        db.scalar(
            select(KnowledgeBase).where(KnowledgeBase.id == job.kb_id).with_for_update()
        )
        job = db.scalar(
            select(Job)
            .where(Job.id == job_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        membership(db, actor.id, job.kb_id, write=True)
        version = db.get(DocumentVersion, job.document_version_id)
        document = db.get(Document, version.document_id)
        if action == "cancel":
            if job.kind == "cleanup" or job.kind.startswith("purge_"):
                raise HTTPException(409, "删除清理任务不能取消")
            if job.status in {"queued", "running"}:
                job.cancel_requested = True
                if job.status == "queued":
                    finish(db, job, "cancelled")
                    if job.kind == "ingest":
                        version.status = "cancelled"
        else:
            if (
                document.deleted_at
                and job.kind != "cleanup"
                and not job.kind.startswith("purge_")
            ) or job.status not in {
                "failed",
                "cancelled",
            }:
                raise HTTPException(409, "当前任务不能重试")
            if job.attempt_count >= settings.max_attempts:
                raise HTTPException(409, "已达到最大尝试次数，请检查文件后上传新版本")
            job.status, job.stage, job.cancel_requested, job.finished_at = (
                "queued",
                "queued",
                False,
                None,
            )
            job.error_code, job.error_message = None, None
            if job.kind == "ingest":
                version.status = "queued"
            db.add(OutboxEvent(job_id=job.id))
        audit(db, actor, f"job.{action}", job.id, job.kb_id)
        return job_payload(job)

    @routes.get("/legacy/conversations")
    def legacy_conversations(
        db=Depends(session, scope="function"), actor=Depends(user)
    ):
        rows = db.scalars(
            select(LegacyConversation)
            .where(LegacyConversation.user_id == actor.id)
            .order_by(LegacyConversation.created_at)
        )
        return [
            {
                "id": row.id,
                "original_id": row.original_id,
                "payload": row.payload,
                "reference_status": "historical_unavailable",
            }
            for row in rows
        ]

    return routes
