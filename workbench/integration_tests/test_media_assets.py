"""Explicitly gated PostgreSQL migration test; never run with ordinary offline tests."""
import os
import subprocess
import sys
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

pytestmark=pytest.mark.skipif(os.environ.get('WORKBENCH_MEDIA_INTEGRATION')!='1',
    reason='requires explicit isolated PostgreSQL authorization')


def test_upgrade_preserves_legacy_model_rows_and_adds_media():
    url=os.environ['WORKBENCH_DATABASE_URL']
    schema='media_integration_'+uuid4().hex
    engine=create_engine(url)
    with engine.begin() as db:
        db.execute(text(f'CREATE SCHEMA "{schema}"'))
    scoped=make_url(url).update_query_dict({'options':f'-csearch_path={schema}'}).render_as_string(hide_password=False)
    database=create_engine(scoped)
    env={**os.environ,'WORKBENCH_DATABASE_URL':scoped,'CUDA_VISIBLE_DEVICES':''}
    try:
        subprocess.run([sys.executable,'-m','alembic','upgrade','c826f014f502'],env=env,check=True,capture_output=True)
        with database.begin() as db:
            db.execute(text("INSERT INTO model_calls (id,created_at,purpose,config_fingerprint,request_hash,status,details) VALUES (:id,NOW(),'legacy','x','x','response_unknown','{}')"),{'id':'legacy-owner-unknown'})
        subprocess.run([sys.executable,'-m','alembic','upgrade','head'],env=env,check=True,capture_output=True)
        assert {'media_assets','media_observations','media_tables','session_attachments'} <= set(inspect(database).get_table_names())
        with database.connect() as db:
            row=db.execute(text("SELECT id,ingestion_job_id FROM model_calls WHERE id='legacy-owner-unknown'")).one()
            assert row == ('legacy-owner-unknown',None)
        with pytest.raises(IntegrityError):
            with database.begin() as db:
                db.execute(text("INSERT INTO model_calls (id,created_at,purpose,config_fingerprint,request_hash,status,details) VALUES ('invalid-new',NOW(),'vision','x','x','started','{}')"))
    finally:
        database.dispose()
        with engine.begin() as db:
            db.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()
