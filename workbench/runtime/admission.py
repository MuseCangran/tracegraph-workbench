"""Serialize admission in SQL before counting; no process-local rate counters."""
from dataclasses import dataclass
from datetime import timedelta,timezone
from sqlalchemy import select,update,func,delete
from workbench.storage.schema import AdmissionGate,AdmissionLease,utcnow,uid

class AdmissionError(ValueError):pass

@dataclass(frozen=True)
class AdmissionPolicy:
    window_seconds:int=60
    window_requests:int=30
    user_slots:int=2
    global_slots:int=8
    lease_seconds:int=360

    def __post_init__(self):
        if min(self.window_seconds,self.window_requests,self.user_slots,self.global_slots,self.lease_seconds)<1:
            raise ValueError('invalid_admission_policy')


def _utc(value):return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def admit_request(db,kind,user_key,request_id,policy,now=None):
    now=now or utcnow()
    # INSERT ON CONFLICT + UPDATE acquires the same gate on PG and explicit test SQLite.
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert
    insert=sqlite_insert if db.bind.dialect.name=='sqlite' else pg_insert
    db.execute(insert(AdmissionGate).values(kind=kind,version=0).on_conflict_do_nothing(index_elements=['kind']))
    db.execute(update(AdmissionGate).where(AdmissionGate.kind==kind).values(version=AdmissionGate.version+1))
    old=db.get(AdmissionLease,(kind,request_id),populate_existing=True)
    if old and old.user_key!=user_key:raise AdmissionError('request_owner_mismatch')
    if old and not old.released and _utc(old.expires_at)>now:return old.token
    # Keep window records after release; retain active leases regardless of age.
    db.execute(delete(AdmissionLease).where(AdmissionLease.kind==kind,
        AdmissionLease.request_id!=request_id,AdmissionLease.created_at<now-timedelta(seconds=policy.window_seconds),AdmissionLease.expires_at<=now).execution_options(synchronize_session=False))
    base=select(func.count()).select_from(AdmissionLease).where(AdmissionLease.kind==kind)
    if not old and db.scalar(base.where(AdmissionLease.user_key==user_key,
        AdmissionLease.created_at>=now-timedelta(seconds=policy.window_seconds)))>=policy.window_requests:
        raise AdmissionError('request_window_limit')
    active=base.where(AdmissionLease.released.is_(False),AdmissionLease.expires_at>now)
    if db.scalar(active.where(AdmissionLease.user_key==user_key))>=policy.user_slots:raise AdmissionError('user_active_limit')
    if db.scalar(active)>=policy.global_slots:raise AdmissionError('global_active_limit')
    token=uid()
    if old and old in db:
        old.token=token;old.released=False;old.expires_at=now+timedelta(seconds=policy.lease_seconds)
    else:db.add(AdmissionLease(kind=kind,request_id=request_id,user_key=user_key,token=token,
        created_at=now,expires_at=now+timedelta(seconds=policy.lease_seconds),released=False))
    db.flush()
    return token


def release_request(db,kind,request_id,token):
    # None is never an authorization to release someone else's slot.
    if token is None:return False
    return bool(db.execute(update(AdmissionLease).where(AdmissionLease.kind==kind,
        AdmissionLease.request_id==request_id,AdmissionLease.token==token,AdmissionLease.released.is_(False)).values(released=True)).rowcount)


def require_admission(db,kind,request_id,token):
    lease=db.get(AdmissionLease,(kind,request_id),populate_existing=True)
    if not lease or lease.released or lease.token!=token or _utc(lease.expires_at)<=utcnow():
        raise AdmissionError('admission_lease_expired')


def heartbeat(database,name):
    from workbench.storage.schema import RuntimeHeartbeat
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert
    with database.transaction() as db:
        insert=sqlite_insert if db.bind.dialect.name=='sqlite' else pg_insert
        db.execute(insert(RuntimeHeartbeat).values(name=name,seen_at=utcnow()).on_conflict_do_update(index_elements=['name'],set_={'seen_at':utcnow()}))
