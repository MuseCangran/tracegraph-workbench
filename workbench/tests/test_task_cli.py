"""CLI protocol and credential boundaries; no live API/model calls."""
import json
import stat

import httpx
import pytest

from workbench.task_cli import CliError, TaskClient, main


def test_login_stores_private_origin_bound_cookie(tmp_path):
    path = tmp_path / 'session.json'
    def handler(request):
        assert request.headers['X-Requested-With'] == 'GraphRAG'
        assert json.loads(request.content) == {'email': 'user@example.test', 'password': 'secret'}
        return httpx.Response(200, json={'email': 'user@example.test'}, headers={'set-cookie': 'graphrag_session=private-token; Path=/; HttpOnly'})
    with TaskClient('http://127.0.0.1:8020', path, transport=httpx.MockTransport(handler)) as client:
        client.login('user@example.test', 'secret')
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert 'secret' not in path.read_text()
    with pytest.raises(CliError, match='地址'):
        TaskClient('http://localhost:8020', path)


def test_reuses_session_and_removes_expired_token(tmp_path):
    path = tmp_path / 'session.json'
    path.write_text(json.dumps({'base_url': 'http://127.0.0.1:8020', 'token': 'private-token'}))
    path.chmod(0o600)
    def handler(request):
        assert request.headers['cookie'] == 'graphrag_session=private-token'
        return httpx.Response(401, json={'detail': 'expired'})
    with TaskClient('http://127.0.0.1:8020', path, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CliError, match='登录'):
            client.request('GET', '/tasks')
    assert not path.exists()


def test_session_symlinks_and_unsafe_remote_http_are_rejected(tmp_path):
    target = tmp_path / 'target'
    target.write_text('{}')
    link = tmp_path / 'session'
    link.symlink_to(target)
    with pytest.raises(CliError):
        TaskClient('http://127.0.0.1:8020', link)
    with pytest.raises(CliError, match='HTTPS'):
        TaskClient('http://example.test:8020', tmp_path / 'unused')


def test_cli_cancel_uses_shared_api_and_watch_does_not_cancel(monkeypatch, capsys):
    seen = []
    class Client:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def request(self, method, path, **kwargs):
            seen.append((method, path, kwargs))
            return {'id': 'abc', 'kind': 'ragas', 'status': 'cancelled', 'stage': 'cancelled'}
    monkeypatch.setattr('workbench.task_cli.TaskClient', Client)
    assert main(['cancel', 'ragas/abc']) == 0
    assert seen[0][:2] == ('POST', '/tasks/ragas/abc/cancel')
    seen.clear()
    assert main(['watch', 'ragas/abc', '--interval', '0.1']) == 0
    assert seen[0][:2] == ('GET', '/tasks/ragas/abc')
    assert len(seen) == 1


def test_execute_requires_positive_budget_before_any_request(monkeypatch):
    def forbidden(*a, **kw):
        raise AssertionError('must validate before constructing client')
    monkeypatch.setattr('workbench.task_cli.TaskClient', forbidden)
    assert main(['ragas', '--sample', 'batch/samples.jsonl', '--execute']) == 2


def test_submitting_ragas_uses_one_idempotency_key(monkeypatch, capsys):
    seen = []
    class Client:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def request(self, method, path, **kwargs):
            seen.append((method, path, kwargs))
            return {'id': 'abc', 'kind': 'ragas', 'status': 'queued'}
    monkeypatch.setattr('workbench.task_cli.TaskClient', Client)
    assert main(['ragas', '--sample', 'batch/samples.jsonl', '--request-key', 'test-request-123']) == 0
    assert seen == [('POST', '/tasks/ragas', {'json': {'sample_id': 'batch/samples.jsonl', 'execute': False, 'max_calls': 0, 'request_key': 'test-request-123'}})]


@pytest.mark.parametrize('url', ['http://[bad', 'http://127.0.0.1:invalid', 'http://127.0.0.1:99999'])
def test_bad_url_returns_cli_error_without_traceback(tmp_path, url, capsys):
    assert main(['--url', url, '--session-file', str(tmp_path / 'session'), 'list']) == 2
    assert 'Traceback' not in capsys.readouterr().err


def test_unexpected_html_success_is_a_clear_protocol_error(tmp_path):
    with TaskClient('http://127.0.0.1:8020', tmp_path / 'session',
                    transport=httpx.MockTransport(lambda req: httpx.Response(200, text='<html>wrong service</html>'))) as client:
        with pytest.raises(CliError, match='JSON'):
            client.request('GET', '/tasks')


def test_watch_interrupt_exits_without_cancelling(monkeypatch, capsys):
    from workbench import task_cli
    seen = []
    class Client:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def request(self, method, path, **kwargs):
            seen.append((method, path))
            return {'id': 'abc', 'kind': 'query', 'status': 'running'}
    monkeypatch.setattr(task_cli, 'TaskClient', Client)
    def interrupt(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(task_cli.time, 'sleep', interrupt)
    assert main(['watch', 'query/abc']) == 130
    assert seen == [('GET', '/tasks/query/abc')]
    assert '继续运行' in capsys.readouterr().err


def test_session_permissions_fail_closed(tmp_path):
    path = tmp_path / 'session'
    path.write_text(json.dumps({'base_url': 'http://127.0.0.1:8020', 'token': 'private-token'}))
    path.chmod(0o644)
    with pytest.raises(CliError, match='600'):
        TaskClient('http://127.0.0.1:8020', path)


def test_session_special_files_cannot_block_reader(tmp_path, monkeypatch):
    from workbench import task_cli
    path = tmp_path / 'session'
    task_cli.os.mkfifo(path, 0o600)
    original = task_cli.os.open
    def nonblocking_open(filename, flags, *args):
        assert flags & task_cli.os.O_NONBLOCK
        return original(filename, flags, *args)
    monkeypatch.setattr(task_cli.os, 'open', nonblocking_open)
    with pytest.raises(CliError, match='600'):
        TaskClient('http://127.0.0.1:8020', path)


def test_redirect_does_not_forward_credentials(tmp_path):
    path = tmp_path / 'session'
    path.write_text(json.dumps({'base_url': 'http://127.0.0.1:8020', 'token': 'private-token'}))
    path.chmod(0o600)
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(307, headers={'location': 'https://other.test/api/tasks'})
    with TaskClient('http://127.0.0.1:8020', path, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CliError, match='307'):
            client.request('GET', '/tasks')
    assert len(requests) == 1
    assert requests[0].url.host == '127.0.0.1'


@pytest.mark.parametrize('budget,execute', [('1', False), ('10001', True), ('-1', False)])
def test_ragas_budget_contract_checked_before_client(monkeypatch, budget, execute):
    def forbidden(*a, **kw):
        raise AssertionError('invalid budget must not create client')
    monkeypatch.setattr('workbench.task_cli.TaskClient', forbidden)
    args = ['ragas', '--sample', 'samples.jsonl', '--max-calls', budget]
    if execute:
        args.append('--execute')
    assert main(args) == 2


@pytest.mark.parametrize('payload', [None, True, 17, 'unexpected'])
def test_successful_json_scalars_are_rejected(tmp_path, payload):
    with TaskClient('http://127.0.0.1:8020', tmp_path / 'session',
                    transport=httpx.MockTransport(lambda req: httpx.Response(200, content=json.dumps(payload)))) as client:
        with pytest.raises(CliError, match='JSON'):
            client.request('GET', '/tasks')
