"""One authorized task view over existing query/build records and RAGAS jobs."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer

from workbench.agent.runs import TERMINAL as QUERY_TERMINAL, event
from workbench.configuration.service import ConfigService
from workbench.domain.contracts import QueryScope
from workbench.domain.scope import ScopeError, check_scope
from workbench.evaluation.files import sha
from workbench.security import COOKIE_NAME, current_user, membership
from workbench.storage.schema import AuditEvent, DocumentVersion, Job, KnowledgeBase, Membership, QueryRun, RagasTask, uid, utcnow
from workbench.tasks.catalog import execute_configuration, list_samples, snapshot


class RagasSubmit(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    sample_id: str = Field(min_length=1, max_length=512)
    execute: bool = False
    max_calls: int = Field(default=0, ge=0, le=10000)
    request_key: str = Field(min_length=8, max_length=80)

    @model_validator(mode='after')
    def bounded_execution(self):
        if (self.execute and self.max_calls < 1) or (not self.execute and self.max_calls != 0):
            raise ValueError('execute_requires_positive_budget_preflight_requires_zero')
        return self


def router(database, settings):
    routes = APIRouter(prefix='/api/tasks')

    def session():
        with database.transaction() as db:
            yield db

    def actor(request: Request, db=Depends(session, scope='function')):
        return current_user(db, request.cookies.get(COOKIE_NAME))

    def administrator(user):
        if not ConfigService().is_admin(user.id):
            raise HTTPException(403, '仅系统管理员可访问服务器评测样本')

    def query_access(db, user, row):
        if row.user_id != user.id:
            raise HTTPException(404, '任务不存在')
        try:
            scope = QueryScope.model_validate(row.scope)
            if scope.user_id != user.id:
                raise ScopeError('scope_invalid')
            check_scope(db, scope)
        except (ScopeError, ValueError):
            raise HTTPException(410, '来源权限或版本已失效，任务内容不可读取') from None

    def payload(db, user, row, kind, *, redacted=False, include_result=True):
        links = {}
        result = None
        if kind == 'query':
            title, stage = row.question[:160], row.status
            links = {'conversation_id': row.conversation_id}
            can_cancel = row.status not in QUERY_TERMINAL
            if include_result and row.status in QUERY_TERMINAL:
                result = {'answer': row.answer, 'citations': row.citations, 'verification': row.verification}
            error = row.status if row.status in {'tool_error', 'scope_invalid', 'not_indexed'} else None
        elif kind == 'ingestion':
            member = membership(db, user.id, row.kb_id)
            title, stage = '知识库任务：' + row.kind, row.stage
            links = {'kb_id': row.kb_id}
            can_cancel = member.role != 'reader' and row.status in {'queued', 'running'} and row.kind != 'cleanup' and not row.kind.startswith('purge_')
            # Error codes are controlled worker strings; do not expose stored driver messages.
            error = 'ingestion_failed' if row.status == 'failed' else None
            if include_result and row.status == 'succeeded':
                result = {'kind': row.kind, 'document_version_id': row.document_version_id}
        else:
            title = ('RAGAS 正式评测：' if row.execute else 'RAGAS 样本检查：') + row.sample_id
            stage, error = row.stage, row.error_code
            result = row.result if include_result else None
            can_cancel = row.status in {'queued', 'running'}
        if redacted:
            title, result, links, error = '权限已失效的问答任务', None, {}, None
        return {'id': row.id, 'kind': kind, 'title': title, 'status': row.status, 'stage': stage,
                'created_at': row.created_at, 'finished_at': row.finished_at,
                'cancel_requested': row.cancel_requested, 'can_cancel': bool(can_cancel and not row.cancel_requested),
                'result': result, 'error': error, 'links': links}

    def locate(db, user, kind, task_id, *, cancelling=False):
        model = {'query': QueryRun, 'ingestion': Job, 'ragas': RagasTask}[kind]
        row = db.scalar(select(model).where(model.id == task_id).with_for_update().execution_options(populate_existing=True)) if cancelling else db.get(model, task_id)
        if row is None:
            raise HTTPException(404, '任务不存在')
        if kind == 'query':
            if row.user_id != user.id:
                raise HTTPException(404, '任务不存在')
            if not cancelling:
                query_access(db, user, row)
        elif kind == 'ingestion':
            membership(db, user.id, row.kb_id, write=cancelling)
        else:
            administrator(user)
            if row.user_id != user.id:
                raise HTTPException(404, '任务不存在')
        return row

    @routes.get('')
    def listing(limit: int = Query(default=100, ge=1, le=200), include_ragas: bool = True, db=Depends(session, scope='function'), user=Depends(actor)):
        result = []
        # Scope checks happen before serialization: revoked questions and answers never leave SQL.
        for row in db.scalars(select(QueryRun).options(*(defer(column) for column in [QueryRun.answer, QueryRun.citations, QueryRun.context_bundle, QueryRun.verification, QueryRun.usage, QueryRun.config])).where(QueryRun.user_id == user.id).order_by(QueryRun.created_at.desc()).limit(limit)):
            try:
                query_access(db, user, row)
            except HTTPException:
                continue
            result.append(payload(db, user, row, 'query', include_result=False))
        for row in db.scalars(select(Job).join(Membership, Membership.kb_id == Job.kb_id).where(Membership.user_id == user.id).order_by(Job.created_at.desc()).limit(limit)):
            result.append(payload(db, user, row, 'ingestion', include_result=False))
        if include_ragas and ConfigService().is_admin(user.id):
            for row in db.scalars(select(RagasTask).options(defer(RagasTask.sample_snapshot), defer(RagasTask.result), defer(RagasTask.judge_config)).where(RagasTask.user_id == user.id).order_by(RagasTask.created_at.desc()).limit(limit)):
                result.append(payload(db, user, row, 'ragas', include_result=False))
        result.sort(key=lambda item: (item['created_at'], item['id']), reverse=True)
        return {'items': result[:limit]}

    # Register catalog before the kind/id route to avoid treating 'catalog' as a task id.
    @routes.get('/ragas/catalog')
    def catalog(user=Depends(actor)):
        administrator(user)
        config, reason = execute_configuration()
        return {'samples': list_samples(), 'can_execute': config is not None, 'unavailable_reason': reason}

    @routes.post('/ragas', status_code=202)
    def create(body: RagasSubmit, db=Depends(session, scope='function'), user=Depends(actor)):
        administrator(user)

        def existing():
            return db.scalar(select(RagasTask).where(RagasTask.user_id == user.id, RagasTask.request_key == body.request_key))

        def repeated(row):
            if (row.sample_id, row.execute, row.max_calls) != (body.sample_id, body.execute, body.max_calls):
                raise HTTPException(409, '幂等键已用于不同评测请求')
            return payload(db, user, row, 'ragas')

        old = existing()
        if old:
            return repeated(old)
        judge = {}
        if body.execute:
            judge, reason = execute_configuration()
            if judge is None:
                raise HTTPException(409, reason)
        try:
            frozen = snapshot(body.sample_id)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise HTTPException(422, '样本路径、格式或来源校验无效') from None
        row = RagasTask(id=uid(), user_id=user.id, request_key=body.request_key,
                        sample_id=body.sample_id, sample_snapshot=frozen, sample_sha256=sha(frozen),
                        execute=body.execute, max_calls=body.max_calls, judge_config=judge)
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
        except IntegrityError:
            old = existing()
            if old is None:
                raise
            return repeated(old)
        db.add(AuditEvent(user_id=user.id, action='ragas.submit', object_id=row.id))
        return payload(db, user, row, 'ragas')

    @routes.get('/{kind}/{task_id}')
    def detail(kind: Literal['query', 'ingestion', 'ragas'], task_id: str, db=Depends(session, scope='function'), user=Depends(actor)):
        return payload(db, user, locate(db, user, kind, task_id), kind)

    @routes.post('/{kind}/{task_id}/cancel')
    def cancel(kind: Literal['query', 'ingestion', 'ragas'], task_id: str, db=Depends(session, scope='function'), user=Depends(actor)):
        # Match ingestion's KB-before-job lock ordering to avoid publication deadlocks.
        if kind == 'ingestion':
            previous = db.get(Job, task_id)
            if previous:
                db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == previous.kb_id).with_for_update())
        row = locate(db, user, kind, task_id, cancelling=True)
        redacted = False
        if kind == 'query':
            if row.status not in QUERY_TERMINAL and not row.cancel_requested:
                row.cancel_requested = True
                event(db, row.id, 'cancel_requested', {'provider_stop_status': 'not_confirmed'})
            # Existing cancellation remains owner-accessible after scope revocation, with no content leak.
            try:
                query_access(db, user, row)
            except HTTPException:
                redacted = True
        elif kind == 'ingestion':
            if row.kind == 'cleanup' or row.kind.startswith('purge_'):
                raise HTTPException(409, '删除清理任务不能取消')
            if row.status in {'queued', 'running'}:
                row.cancel_requested = True
                if row.status == 'queued':
                    from workbench.workers.ingest import finish
                    finish(db, row, 'cancelled')
                    if row.kind == 'ingest':
                        db.get(DocumentVersion, row.document_version_id).status = 'cancelled'
        elif row.status in {'queued', 'running'}:
            row.cancel_requested = True
            if row.status == 'queued':
                row.status, row.stage, row.finished_at = 'cancelled', 'cancelled', utcnow()
        db.add(AuditEvent(user_id=user.id, kb_id=row.kb_id if kind == 'ingestion' else None,
                          action=kind + '.cancel', object_id=row.id))
        return payload(db, user, row, kind, redacted=redacted)

    return routes
