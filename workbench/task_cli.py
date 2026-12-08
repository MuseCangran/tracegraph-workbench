"""Authenticated task commands shared with the web task center."""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx

DEFAULT_URL = 'http://127.0.0.1:8020'
DEFAULT_SESSION = Path(__file__).resolve().parents[1] / '.local-tmp/task-cli/session.json'
ACTIVE = {'queued', 'running', 'cancelling', 'cancel_requested'}


class CliError(Exception):
    pass


def origin(value):
    try:
        parsed = urlsplit(value)
        parsed.port  # Validate invalid and out-of-range ports before HTTP client creation.
        httpx.URL(value)
    except (ValueError, httpx.InvalidURL):
        raise CliError('--url 服务地址格式无效') from None
    if (parsed.scheme not in {'http', 'https'} or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in {'', '/'}):
        raise CliError('--url 必须是服务地址，例如 http://127.0.0.1:8020')
    if parsed.scheme == 'http' and parsed.hostname not in {'localhost', '127.0.0.1', '::1'}:
        raise CliError('远程登录需要 HTTPS；本机可使用 http://127.0.0.1:8020')
    return value.rstrip('/')


class TaskClient:
    def __init__(self, base_url, session_file, *, transport=None):
        self.base_url = origin(base_url)
        self.session_file = Path(session_file)
        token = self._load()
        self.http = httpx.Client(base_url=self.base_url, timeout=30, follow_redirects=False,
                                 headers={'X-Requested-With': 'GraphRAG'}, transport=transport)
        if token:
            self.http.cookies.set('graphrag_session', token)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.http.close()

    def _load(self):
        try:
            fd = os.open(self.session_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError:
            raise CliError('无法安全读取登录会话文件') from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 8192:
                raise CliError('会话文件必须由当前用户持有且权限为 600')
            with os.fdopen(fd, 'r') as stream:
                fd = None
                record = json.load(stream)
            if record.get('base_url') != self.base_url:
                raise CliError('会话属于其他服务地址；请使用独立 --session-file')
            token = record['token']
            if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,512}', token):
                raise CliError('会话文件无效，请删除后重新登录')
            return token
        except (ValueError, KeyError, AttributeError):
            raise CliError('会话文件无效，请删除后重新登录') from None
        finally:
            if fd is not None:
                os.close(fd)

    def _save(self, token):
        self.session_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temporary = tempfile.mkstemp(prefix='.session-', dir=self.session_file.parent)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump({'base_url': self.base_url, 'token': token}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.session_file)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def request(self, method, path, **kwargs):
        response = self.http.request(method, '/api' + path, **kwargs)
        if response.status_code == 401:
            self.session_file.unlink(missing_ok=True)
            self.http.cookies.clear()
            raise CliError('登录已过期，请运行 tasks login')
        if response.is_error or response.is_redirect:
            # Only show a server's short public message; never dump request bodies.
            try:
                detail = response.json().get('detail')
            except (ValueError, AttributeError):
                detail = None
            message = detail if isinstance(detail, str) else '请求失败，请检查参数、权限和服务状态'
            raise CliError(f'HTTP {response.status_code}: {message[:500]}')
        if not response.content:
            return None
        try:
            value = response.json()
        except ValueError:
            raise CliError('服务未返回有效 JSON；请检查 --url 是否指向工作台 API') from None
        if not isinstance(value, (dict, list)):
            raise CliError('服务返回的 JSON 格式无效；请检查 --url 是否指向工作台 API')
        return value

    def login(self, email, password):
        self.http.cookies.clear()
        result = self.request('POST', '/session', json={'email': email, 'password': password})
        token = self.http.cookies.get('graphrag_session')
        if not token:
            raise CliError('服务未返回登录会话')
        self._save(token)
        return result

    def logout(self):
        try:
            self.request('DELETE', '/session')
        finally:
            self.session_file.unlink(missing_ok=True)
            self.http.cookies.clear()


def task_ref(value):
    match = re.fullmatch(r'(query|ingestion|ragas)/([A-Za-z0-9_-]{1,80})', value)
    if not match:
        raise argparse.ArgumentTypeError('任务格式为 ragas/任务ID、query/任务ID 或 ingestion/任务ID')
    return value


def identifier(value):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', value):
        raise argparse.ArgumentTypeError('ID 格式无效')
    return value


def parser():
    p = argparse.ArgumentParser(description='统一任务管理：命令行与网页共享状态。默认服务端口 8020。')
    p.add_argument('--url', default=os.getenv('WORKBENCH_API_URL', DEFAULT_URL))
    p.add_argument('--session-file', type=Path, default=DEFAULT_SESSION)
    p.add_argument('--json', action='store_true', help='输出 JSON；watch 每行一个 JSON 对象')
    commands = p.add_subparsers(dest='command', required=True)
    login = commands.add_parser('login', help='登录；密码通过终端输入')
    login.add_argument('--email')
    commands.add_parser('logout', help='撤销当前登录会话')
    listing = commands.add_parser('list', help='列出有权限的任务')
    listing.add_argument('--limit', type=int, default=100)
    for name in ['show', 'watch', 'cancel']:
        command = commands.add_parser(name, help={'show':'查看详情和结果', 'watch':'等待任务结束，Ctrl+C 仅退出等待', 'cancel':'请求停止任务'}[name])
        command.add_argument('task', type=task_ref)
        if name == 'watch':
            command.add_argument('--interval', type=float, default=2)
    commands.add_parser('samples', help='列出可评测的 RAGAS 样本（管理员）')
    commands.add_parser('kbs', help='列出可访问的知识库及其 ID')
    ragas = commands.add_parser('ragas', help='检查 RAGAS 样本；--execute 发起正式评测')
    ragas.add_argument('--sample', required=True, help='samples 命令返回的样本 ID')
    ragas.add_argument('--execute', action='store_true', help='正式评测，会调用配置的裁判模型')
    ragas.add_argument('--max-calls', type=int, default=0)
    ragas.add_argument('--request-key', default=None, help='重试同一提交时复用此幂等键')
    query = commands.add_parser('query', help='对知识库发起问答任务')
    query.add_argument('question')
    query.add_argument('--kb', action='append', required=True, type=identifier)
    query.add_argument('--request-key', default=None)
    query.add_argument('--conversation', type=identifier)
    build = commands.add_parser('build', help='发起知识库索引构建')
    build.add_argument('--kb', required=True, type=identifier)
    retry = commands.add_parser('retry', help='重试已失败或已取消的构建任务')
    retry.add_argument('job_id', type=identifier)
    return p


def display(value, as_json=False):
    if as_json or not isinstance(value, dict) or 'items' not in value:
        print(json.dumps(value, ensure_ascii=False, indent=None if as_json else 2), flush=True)
        return
    rows = value['items']
    if not rows:
        print('暂无任务。可使用 query、build 或 ragas 创建任务。')
    for task in rows:
        reference = task['kind'] + '/' + task['id']
        print(f"{reference}  {task['status']}  {task.get('stage') or ''}  {task.get('title') or ''}")


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == 'ragas' and ((args.execute and not 1 <= args.max_calls <= 10000)
                                        or (not args.execute and args.max_calls != 0)):
            raise CliError('正式评测 --max-calls 必须在 1 到 10000 之间；预检查必须为 0')
        if args.command == 'watch' and not 0.1 <= args.interval <= 60:
            raise CliError('--interval 必须在 0.1 到 60 秒之间')
        if args.command == 'list' and not 1 <= args.limit <= 200:
            raise CliError('--limit 必须在 1 到 200 之间')
        with TaskClient(args.url, args.session_file) as client:
            if args.command == 'login':
                value = client.login(args.email or input('邮箱: ').strip(), getpass.getpass('密码: '))
            elif args.command == 'logout':
                client.logout()
                value = {'logged_out': True}
            elif args.command == 'list':
                value = client.request('GET', f'/tasks?limit={args.limit}')
            elif args.command in {'show', 'cancel'}:
                value = client.request('POST' if args.command == 'cancel' else 'GET',
                                       '/tasks/' + args.task + ('/cancel' if args.command == 'cancel' else ''))
            elif args.command == 'watch':
                while True:
                    value = client.request('GET', '/tasks/' + args.task)
                    display(value, args.json)
                    if value['status'] not in ACTIVE:
                        return 1 if value['status'] in {'failed', 'interrupted', 'tool_error', 'scope_invalid'} else 0
                    time.sleep(args.interval)
            elif args.command in {'samples', 'kbs'}:
                value = client.request('GET', '/tasks/ragas/catalog' if args.command == 'samples' else '/knowledge-bases')
            elif args.command == 'ragas':
                key = args.request_key or uuid4().hex
                print(f'提交键: {key}', file=sys.stderr)
                value = client.request('POST', '/tasks/ragas', json={'sample_id': args.sample, 'execute': args.execute,
                                      'max_calls': args.max_calls, 'request_key': key})
            elif args.command == 'query':
                key = args.request_key or uuid4().hex
                print(f'提交键: {key}', file=sys.stderr)
                body = {'question': args.question, 'kb_ids': args.kb, 'request_key': key}
                if args.conversation:
                    body['conversation_id'] = args.conversation
                value = client.request('POST', '/runs', json=body)
                value['task'] = 'query/' + value['run_id']
            elif args.command == 'build':
                value = client.request('POST', f'/knowledge-bases/{quote(args.kb, safe="")}/indexes')
                value['task'] = 'ingestion/' + value['job_id']
            else:
                value = client.request('POST', f'/jobs/{args.job_id}/retry')
            display(value, args.json)
        return 0
    except (CliError, OSError, httpx.HTTPError) as exc:
        message = str(exc) if isinstance(exc, CliError) else '无法连接服务或读写会话；请检查 tasks --url 和服务状态'
        print(message, file=sys.stderr)
        return 2
    except (KeyError, TypeError, AttributeError):
        print('服务响应格式无效；请检查 --url 是否指向兼容的工作台 API', file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('\n已退出当前命令；已提交的任务继续运行。需要停止请使用 tasks cancel。', file=sys.stderr)
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
