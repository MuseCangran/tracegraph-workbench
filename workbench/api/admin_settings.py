"""System administrator configuration API; library roles never grant access."""
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from workbench.configuration.service import ConfigError, ConfigService
from workbench.security import COOKIE_NAME, current_user


class SecretIntent(BaseModel):
    model_config = ConfigDict(extra='forbid')
    intent: Literal['keep','replace','clear']
    value: str | None = Field(default=None,max_length=32768)


class Draft(BaseModel):
    model_config = ConfigDict(extra='forbid')
    base_revision: str = Field(min_length=1,max_length=128)
    request_id: str | None = Field(default=None,max_length=100)
    patch: dict[str,Any] = Field(default_factory=dict,max_length=180)
    secrets: dict[str,SecretIntent] = Field(default_factory=dict,max_length=180)
    inherit_extraction: bool = False


class Restore(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: str = Field(min_length=64,max_length=64)


class ApplyPlan(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')


def router(database,service=None):
    service=service or ConfigService()
    routes=APIRouter(prefix='/api/admin/settings')

    def session():
        with database.transaction() as db:yield db

    def actor(request:Request,db=Depends(session,scope='function')):
        return current_user(db,request.cookies.get(COOKIE_NAME))

    def administrator(user=Depends(actor)):
        if not service.is_admin(user.id):raise HTTPException(403,'仅系统管理员可访问配置中心')
        return user

    def call(action,*args):
        try:return action(*args)
        except ConfigError as exc:
            detail={'code':exc.code,'message':exc.message}
            if exc.code=='conflict':detail['latest']=service.snapshot()
            raise HTTPException(exc.status,detail) from None
        except (OSError,ValueError):
            raise HTTPException(503,{'code':'unavailable','message':'配置文件或版本记录不可用，请检查部署权限'}) from None

    @routes.get('/access')
    def access(user=Depends(actor)):
        return {'is_system_admin':service.is_admin(user.id)}

    @routes.get('/schema')
    def schema(user=Depends(administrator)):
        return service.schema()

    @routes.get('')
    def snapshot(response:Response,user=Depends(administrator)):
        value=call(service.snapshot)
        if value.get('base_revision'):response.headers['ETag']='"'+value['base_revision']+'"'
        return value

    @routes.post('/validate')
    def validate(body:Draft,user=Depends(administrator)):
        return call(service.validate,body.model_dump(exclude_none=True))

    @routes.patch('')
    def save(body:Draft,request:Request,response:Response,user=Depends(administrator)):
        match=request.headers.get('if-match','').strip('"')
        if match!=body.base_revision:raise HTTPException(428,{'code':'precondition_required','message':'保存需要匹配的配置版本'})
        value=call(service.save,body.model_dump(exclude_none=True),user.id)
        if value.get('base_revision'):response.headers['ETag']='"'+value['base_revision']+'"'
        return value

    @routes.get('/history')
    def history(offset:int=Query(0,ge=0),limit:int=Query(30,ge=1,le=100),user=Depends(administrator)):
        return call(service.history,offset,limit)

    @routes.post('/restore-draft')
    def restore(body:Restore,user=Depends(administrator)):
        return call(service.restore,body.revision)

    @routes.post('/apply')
    def apply(body:ApplyPlan | None=None,user=Depends(administrator)):
        if body is None:
            raise HTTPException(409,{'code':'revision_required','message':'请指定已保存版本，以获取受控重载命令'})
        return call(service.apply_plan,body.revision)

    @routes.post('/probe')
    def probe(user=Depends(administrator)):
        raise HTTPException(409,{'code':'probe_unavailable','message':'当前部署未启用受控模型连接测试；配置校验不会调用模型'})

    return routes
