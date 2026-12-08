"""Read-only Compose audit. Does not create containers, networks, volumes or GPU work."""
import json
import os
import socket
import subprocess
from pathlib import Path


def main():
    root=Path(__file__).resolve().parents[1]
    command=['docker','compose','--env-file','deploy/.env.example','-f','deploy/compose.yaml','-f','deploy/compose.app.yaml','--profile','graph','config','--no-env-resolution','--format','json']
    result=subprocess.run(command,cwd=root,text=True,capture_output=True,check=True,env={**os.environ,"WORKBENCH_ENV_FILE":".env.example"})
    config=json.loads(result.stdout)
    assert config['name']=='graphrag-specialized','unexpected project'
    ports=[];mounts=[]
    for name,service in config['services'].items():
        assert not service.get('gpus') and not service.get('privileged')
        assert not service.get('container_name')
        for p in service.get('ports',[]):
            assert p['host_ip']=='127.0.0.1'
            port=int(p['published']);assert port in {8020,25432,26379,27474,27687}
            with socket.socket() as probe:
                available=probe.connect_ex(('127.0.0.1',port))!=0
            ports.append({'service':name,'port':port,'available_at_audit':available})
        for v in service.get('volumes',[]):
            if v['type']=='bind':
                path=Path(v['source']).resolve()
                assert path.is_relative_to(root),f'external bind mount for {name}'
                mounts.append(str(path))
    for volume in config.get('volumes',{}).values():
        assert not volume.get('external')
        assert volume['name'].startswith('graphrag-specialized_')
    print(json.dumps({'project':config['name'],'ports':ports,'mounts':sorted(set(mounts)),
                      'volumes':[v['name'] for v in config['volumes'].values()], 'services_started':False,'gpu_enabled':False},indent=2))


if __name__=='__main__':main()
