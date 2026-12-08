"""Fail closed before any local service/queue/migration command can reach old resources."""
import os
from pathlib import Path
from urllib.parse import urlsplit


def main():
    root=Path(__file__).resolve().parents[1]
    for key,port in [('WORKBENCH_DATABASE_URL',25432),('WORKBENCH_REDIS_URL',26379),('WORKBENCH_NEO4J_URI',27687)]:
        value=os.getenv(key,'')
        if not value:
            if key=='WORKBENCH_DATABASE_URL':raise SystemExit('Target database configuration required')
            continue
        parsed=urlsplit(value)
        if parsed.hostname not in {'127.0.0.1','localhost'} or parsed.port!=port:
            raise SystemExit(key+' must point to the isolated specialized localhost port')
    for key in ['WORKBENCH_ASSET_ROOT','WORKBENCH_INDEX_ROOT','GRAPHRAG_WORKBENCH_ROOT','WORKBENCH_DATA_ROOT']:
        if os.getenv(key) and not Path(os.environ[key]).resolve().is_relative_to(root):
            raise SystemExit(key+' must stay inside the specialized project')
    if os.getenv('CUDA_VISIBLE_DEVICES',''):
        raise SystemExit('GPU access is disabled for this project session')


if __name__=='__main__':main()
