"""Synthetic file-backed settings tests; never open deployment configuration."""
import json
import os
from pathlib import Path

import pytest

from workbench.configuration.service import ConfigError, ConfigService, parse_env


@pytest.fixture
def config(tmp_path):
    path = tmp_path / '.env'
    path.write_text('# keep comment\nUNKNOWN=value\nWORKBENCH_CHAT_API_KEY=synthetic-private\nWORKBENCH_CHAT_TIMEOUT=40\n')
    return ConfigService(path)


def test_parser_rejects_shell_duplicate_and_multiline():
    for raw in ['X=$(touch /tmp/no)\n', 'X=1\nX=2\n', 'source /tmp/no\n', 'X="a\nb"\n', 'X=`id`\n', 'X=a;true\n']:
        with pytest.raises(ConfigError):
            parse_env(raw)
    assert parse_env("# ok\nexport X='a b' # literal\nY=\n") == {'X': 'a b', 'Y': ''}


def test_save_preserves_unknown_comments_redacts_and_requires_cas(config):
    before = config.snapshot()
    assert before['secrets']['WORKBENCH_CHAT_API_KEY']['is_set']
    assert 'synthetic-private' not in json.dumps(before)
    result = config.save({'base_revision':before['base_revision'], 'request_id':'request-0001', 'patch':{'WORKBENCH_CHAT_TIMEOUT':50}}, 'user-a')
    assert result['values']['WORKBENCH_CHAT_TIMEOUT'] == 50
    assert result['apply_status'] == 'pending_reload'
    assert result['effective_revision'] is None
    assert '# keep comment\nUNKNOWN=value\n' in config.path.read_text()
    assert config.path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ConfigError) as error:
        config.save({'base_revision':before['base_revision'], 'request_id':'request-0002', 'patch':{'WORKBENCH_CHAT_TIMEOUT':60}}, 'user-a')
    assert error.value.code == 'conflict'
    assert 'synthetic-private' not in json.dumps(config.history())


def test_idempotency_secret_intents_and_restore(config):
    base = config.snapshot()['base_revision']
    command = {'base_revision':base,'request_id':'request-0001','patch':{},'secrets':{'WORKBENCH_CHAT_API_KEY':{'intent':'replace','value':'new-private'}}}
    result = config.save(command,'user-a')
    assert config.save(command,'user-a')['base_revision'] == result['base_revision']
    assert 'new-private' not in json.dumps(result)
    draft = config.restore(base)
    assert draft['secrets'] == {}
    assert 'synthetic-private' not in json.dumps(draft)
    assert config.path.read_text().count('new-private') == 1
    with pytest.raises(ConfigError):
        config.save({**command,'patch':{'WORKBENCH_CHAT_TIMEOUT':70}},'user-a')


def test_external_changes_invalid_file_and_conflict(config):
    base = config.snapshot()['base_revision']
    config.path.write_text(config.path.read_text()+'WORKBENCH_MAX_UPLOAD_BYTES=1024\n')
    assert config.snapshot()['base_revision'] != base
    assert config.history()['items'][0]['source'] == 'file'
    config.path.write_text('X=$(id)\n')
    snap = config.snapshot()
    assert snap['sync_status'] == 'invalid_file'
    assert '$(id)' not in json.dumps(snap)
    with pytest.raises(ConfigError):
        config.save({'base_revision':base,'request_id':'request-0003','patch':{}},'user-a')


def test_maintenance_and_validation_never_write(config):
    before = config.path.read_bytes()
    base = config.snapshot()['base_revision']
    for patch in [{'WORKBENCH_CHAT_TIMEOUT':601}, {'WORKBENCH_CHUNK_CHILD_TOKENS':4096}, {'WORKBENCH_CHAT_BASE_URL':'https://unknown.example/v1'}, {'CUDA_VISIBLE_DEVICES':'0'}]:
        assert not config.validate({'base_revision':base,'patch':patch})['valid']
    draft = {'base_revision':base,'request_id':'request-0004','patch':{'WORKBENCH_CHAT_TIMEOUT':50},'secrets':{'WORKBENCH_DATABASE_URL':{'intent':'replace','value':'postgresql+psycopg://other/local'}}}
    assert config.validate(draft)['maintenance_required']
    with pytest.raises(ConfigError) as exc:
        config.save(draft,'user-a')
    assert exc.value.code == 'maintenance_required'
    assert config.path.read_bytes() == before


def test_extraction_inheritance_removes_all_overrides(config):
    config.path.write_text(config.path.read_text()+'WORKBENCH_EXTRACTION_MODEL=separate\nWORKBENCH_EXTRACTION_BASE_URL=http://localhost/v1\nWORKBENCH_EXTRACTION_TIMEOUT=12\n')
    base = config.snapshot()['base_revision']
    config.save({'base_revision':base,'request_id':'request-0005','patch':{},'inherit_extraction':True},'user-a')
    assert not any(k.startswith('WORKBENCH_EXTRACTION_') for k in parse_env(config.path.read_text()))


def test_admin_bootstrap_is_explicit_and_scope_independent(config):
    assert not config.is_admin('library-admin')
    config.grant_admin('user-a')
    assert config.is_admin('user-a')
    assert not config.is_admin('library-admin')
    assert config.state_dir.stat().st_mode & 0o777 == 0o700


def test_coverage_tracks_inventory(config):
    inventory = json.loads((Path(__file__).parents[2]/'docs/design/2026-11-13-product-ui/config-inventory.json').read_text())
    assert {i['key'] for i in inventory['items']} <= {f['key'] for f in config.schema()['fields']}


def test_parser_matches_shell_subset_without_executing():
    assert parse_env('X=value#part\nY="has # text" # note\nZ= # blank\n') == {'X':'value#part','Y':'has # text','Z':''}
    for raw in ['X =value\n','X= command\n']:
        with pytest.raises(ConfigError):parse_env(raw)


def test_update_keeps_inline_comment(config):
    config.path.write_text('WORKBENCH_CHAT_TIMEOUT=40 # seconds\n')
    config.save({'base_revision':config.snapshot()['base_revision'],'request_id':'comments-0001','patch':{'WORKBENCH_CHAT_TIMEOUT':50}},'user-a')
    assert '# seconds' in config.path.read_text()


def test_authenticated_api_denies_library_admin_and_enforces_cas(config,tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from workbench.enterprise import create_enterprise_app
    from workbench.settings import Settings
    from workbench.storage.database import Database
    from workbench.storage.schema import Base, User
    from workbench.security import new_session
    import workbench.api.admin_settings as api
    monkeypatch.setattr(api,'ConfigService',lambda:config)
    settings=Settings(database_url=f'sqlite:///{tmp_path}/api.sqlite',asset_root=tmp_path/'assets')
    database=Database(settings.database_url);Base.metadata.create_all(database.engine)
    with database.transaction() as db:
        user=User(email='admin@example.test',password_hash='unused');db.add(user);db.flush()
        identifier=user.id;token=new_session(db,user,12)
    with TestClient(create_enterprise_app(settings,database,static=tmp_path/'absent')) as client:
        assert client.get('/api/admin/settings').status_code==401
        client.cookies.set('graphrag_session',token)
        assert client.get('/api/admin/settings/access').json()=={'is_system_admin':False}
        assert client.get('/api/admin/settings').status_code==403
        config.grant_admin(identifier)
        snap=client.get('/api/admin/settings').json();base=snap['base_revision']
        body={'base_revision':base,'request_id':'api-00000001','patch':{'WORKBENCH_CHAT_TIMEOUT':45}}
        assert client.patch('/api/admin/settings',json=body).status_code==403
        client.headers['X-Requested-With']='GraphRAG'
        assert client.patch('/api/admin/settings',json=body).status_code==428
        result=client.patch('/api/admin/settings',headers={'If-Match':base},json=body)
        assert result.status_code==200,result.text
        assert result.json()['values']['WORKBENCH_CHAT_TIMEOUT']==45
        assert 'synthetic-private' not in result.text
        assert client.post('/api/admin/settings/probe').status_code==409
        assert client.post('/api/admin/settings/apply').status_code==409
        for secret in [{'intent':'replace','value':{'accidental_object':'SYNTHETIC_SECRET_SHOULD_NOT_ECHO'}}, {'intent':'replace','value':'SYNTHETIC_SECRET_SHOULD_NOT_ECHO'*2000}, {'intent':'replace','value':'SYNTHETIC_SECRET_SHOULD_NOT_ECHO','unexpected':'SYNTHETIC_SECRET_SHOULD_NOT_ECHO'}]:
            invalid={**body,'secrets':{'WORKBENCH_CHAT_API_KEY':secret}}
            for method,path in [('post','/api/admin/settings/validate'),('patch','/api/admin/settings')]:
                rejected=getattr(client,method)(path,headers={'If-Match':base},json=invalid)
                assert rejected.status_code==422
                assert 'SYNTHETIC_SECRET_SHOULD_NOT_ECHO' not in rejected.text

    database.engine.dispose()


def test_invalid_external_limits_do_not_become_saved_revision(config):
    base=config.snapshot()['base_revision']
    config.path.write_text('WORKBENCH_CHAT_TIMEOUT=999\n')
    assert config.snapshot()['sync_status']=='invalid_file'
    assert config.history()['items'][0]['revision']==base


def test_startup_parser_executes_only_validated_environment(tmp_path,monkeypatch):
    import workbench.configuration.launch as launcher
    path=tmp_path/'safe.env';path.write_text("WORKBENCH_CHAT_MODEL='synthetic model'\nCUDA_VISIBLE_DEVICES=0\n")
    monkeypatch.setattr(launcher,'DEFAULT_PATH',path)
    calls=[]
    monkeypatch.setattr(launcher.os,'execvpe',lambda command,args,env:calls.append((command,args,env)))
    assert launcher.main(['--','python','-V'])==0
    assert calls[0][2]['WORKBENCH_CHAT_MODEL']=='synthetic model'
    assert calls[0][2]['CUDA_VISIBLE_DEVICES']==''
    path.write_text('X=$(whoami)\n')
    assert launcher.main(['--','python','-V'])==2
    assert len(calls)==1


def test_secret_revisions_change_without_disclosing_values(config):
    first=config.snapshot()['secrets']['WORKBENCH_CHAT_API_KEY']
    config.path.write_text(config.path.read_text().replace('synthetic-private','other-private'))
    second=config.snapshot()['secrets']['WORKBENCH_CHAT_API_KEY']
    assert first['is_set'] and second['is_set']
    assert first['revision'] != second['revision']
    assert 'private' not in json.dumps(second)


def test_atomic_guard_catches_editor_during_fsync(config,monkeypatch):
    import workbench.configuration.service as service
    base=config.snapshot()['base_revision'];original_fsync=service.os.fsync;edited=False
    def racing_fsync(fd):
        nonlocal edited
        original_fsync(fd)
        # Inject exactly while the new startup file is staged, after its write.
        try:target=os.readlink(f'/proc/self/fd/{fd}')
        except OSError:return
        if Path(target).parent==config.path.parent and Path(target).name.startswith('..env.') and not edited:
            config.path.write_text('# external edit\nWORKBENCH_CHAT_TIMEOUT=77\n');edited=True
    monkeypatch.setattr(service.os,'fsync',racing_fsync)
    with pytest.raises(ConfigError) as exc:
        config.save({'base_revision':base,'request_id':'race-0000001','patch':{'WORKBENCH_CHAT_TIMEOUT':55}},'user-a')
    assert exc.value.code=='conflict'
    assert 'TIMEOUT=77' in config.path.read_text()
    assert list(config.state_dir.glob('drift-*.env'))


@pytest.mark.parametrize('patch',[
    {'WORKBENCH_SPECIALIZED_LOCAL_REPAIRS':1},
    {'WORKBENCH_HEAVY_RATIO':0},
    {'WORKBENCH_SELECTION_CANDIDATES':1},
    {'WORKBENCH_WRITE_BATCH_BYTES':1},
    {'WORKBENCH_HEAVY_TOKEN_BUDGET':100},
])
def test_runtime_build_constraints_match_form(config,patch):
    assert not config.validate({'base_revision':config.snapshot()['base_revision'],'patch':patch})['valid']


def test_query_defaults_preserve_only_declared_fields():
    from workbench.configuration.service import query_defaults
    from workbench.domain.contracts import AgentConfig
    defaults=query_defaults('{"schema_version":1,"retrieval":{"top_k":17},"agent":{}}')
    assert defaults['retrieval']=={'top_k':17}
    assert defaults['agent']=={}
    assert AgentConfig.model_validate({**defaults['agent'],'profile':'fast'}).profile=='fast'


def test_crlf_unknown_content_and_cas_are_byte_preserving(config):
    config.path.write_bytes(b'# Windows file\r\nUNKNOWN=preserve\r\nWORKBENCH_CHAT_TIMEOUT=40\r\n')
    base=config.snapshot()['base_revision']
    config.save({'base_revision':base,'request_id':'crlf-0000001','patch':{'WORKBENCH_CHAT_TIMEOUT':50}},'user-a')
    assert config.path.read_bytes().startswith(b'# Windows file\r\nUNKNOWN=preserve\r\n')


def test_startup_preserves_declared_deployment_overrides(tmp_path,monkeypatch):
    import workbench.configuration.launch as launcher
    path=tmp_path/'safe.env';path.write_text('WORKBENCH_CHAT_TIMEOUT=45\nWORKBENCH_CONFIG_LOCKED_KEYS=\n')
    monkeypatch.setattr(launcher,'DEFAULT_PATH',path)
    monkeypatch.setenv('WORKBENCH_CONFIG_LOCKED_KEYS','WORKBENCH_CHAT_TIMEOUT')
    monkeypatch.setenv('WORKBENCH_CHAT_TIMEOUT','12')
    calls=[]
    monkeypatch.setattr(launcher.os,'execvpe',lambda command,args,env:calls.append(env))
    launcher.main(['--','python','-V'])
    assert calls[0]['WORKBENCH_CHAT_TIMEOUT']=='12'
    assert calls[0]['WORKBENCH_CONFIG_LOCKED_KEYS']=='WORKBENCH_CHAT_TIMEOUT'
