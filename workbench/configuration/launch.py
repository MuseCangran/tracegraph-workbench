"""Load the shared data-only dotenv subset, then exec without shell evaluation."""
import os
import sys

from .service import DEFAULT_PATH, ConfigError, ConfigService
from .runtime import startup_environment


def main(argv=None):
    args=list(sys.argv[1:] if argv is None else argv)
    if args and args[0]=='--':args.pop(0)
    if not args:
        print('需要启动命令',file=sys.stderr);return 2
    try:
        service=ConfigService(DEFAULT_PATH)
        values,revision=service.startup_snapshot()
    except (ConfigError,OSError):
        print('配置文件无法读取或包含非标准 shell 语法；请迁移为单行数据配置后启动。',file=sys.stderr)
        return 2
    environment=startup_environment(service,values,revision)
    os.execvpe(args[0],args,environment)
    return 0


if __name__=='__main__':raise SystemExit(main())
