"""Create explicitly synthetic, redistributable functional fixtures. No model calls."""
import hashlib,json
from pathlib import Path

ROOT=Path(__file__).parent
DOCS={
'01-product.md':('ACME-7 产品说明','ACME-7 的数据接入由 SERVICE A 负责。\nACME-7 的当前演示版本为 v2.3。\n本资料不包含设备采购价格。'),
'02-dependencies.md':('服务依赖','SERVICE A 依赖 SERVICE B 完成身份校验。\nSERVICE B 依赖 AUTH STORE 保存凭据。\n图中的依赖关系只表示本合成系统的设计。'),
'03-e100.md':('E100 处理','ACME-7 出现 E100 时，先检查 SERVICE A 的连接。\n如果 SERVICE A 连接正常，再根据依赖表检查 SERVICE B。\n只有确认没有未提交任务后，才允许重启 SERVICE A。'),
'04-service-b.md':('SERVICE B 维护','SERVICE B 连接异常时，检查 AUTH STORE 的可用性。\nSERVICE B 的连接超时为 5 秒，重试间隔为 30 秒。\n不得把连接超时与重试间隔混为一谈。'),
'05-ownership.md':('责任分工','SERVICE A 由平台支持组负责。\nSERVICE B 由身份服务组负责。\nAUTH STORE 由数据平台组负责。'),
'06-versions.md':('版本差异','ACME-7 v2.2 的重试间隔为 60 秒。\nACME-7 v2.3 的重试间隔为 30 秒。\nv2.3 不支持无认证的远程管理。'),
'07-parameters.md':('参数表','| 对象 | 参数 | 数值 | 单位 |\n| --- | --- | --- | --- |\n| SERVICE B | 连接超时 | 5 | 秒 |\n| SERVICE B | 重试间隔 | 30 | 秒 |\n| SERVICE A | 最大并发任务 | 8 | 个 |'),
'08-deploy.md':('部署条件','SERVICE A 只能在 SERVICE B 和 AUTH STORE 都就绪后启动。\n若 AUTH STORE 不可用，SERVICE A 必须保持停止状态。'),
'09-code.md':('诊断命令','```sh\n# 合成命令，仅作为文档示例，不用于真实系统\nacme-check --service "SERVICE A" | acme-report\n```\n命令输出中的 E100 表示 SERVICE A 连接检查失败。'),
'10-e200.md':('E200 说明','E200 表示磁盘配额不足，与 E100 的连接异常不同。\nE200 先检查存储配额，不应直接重启 SERVICE A。'),
}
CASES=[
('term-e100','E100 故障首先检查什么？',['SERVICE A 的连接'],['03-e100.md'],'answered'),
('term-e200','E200 与 E100 的处理有什么不同？',['E200 检查配额','E100 检查 SERVICE A 连接'],['03-e100.md','10-e200.md'],'answered'),
('parameter','SERVICE B 的超时与重试间隔分别是多少？',['超时 5 秒','重试间隔 30 秒'],['04-service-b.md','07-parameters.md'],'answered'),
('relation-chain','ACME-7 的接入服务最终依赖哪个存储？',['ACME-7 由 SERVICE A 接入','SERVICE A 依赖 SERVICE B','SERVICE B 依赖 AUTH STORE'],['01-product.md','02-dependencies.md'],'answered'),
('relation-repair','E100 涉及的身份服务连接异常时应检查什么？',['身份服务为 SERVICE B','检查 AUTH STORE 可用性'],['03-e100.md','02-dependencies.md','04-service-b.md'],'answered'),
('relation-owner','ACME-7 接入服务及其身份依赖分别由谁负责？',['SERVICE A 平台支持组','SERVICE B 身份服务组'],['01-product.md','02-dependencies.md','05-ownership.md'],'answered'),
('version-compare','v2.2 与 v2.3 的重试间隔有何差异？',['v2.2 60 秒','v2.3 30 秒'],['06-versions.md'],'answered'),
('negation','v2.3 是否支持无认证远程管理？',['不支持'],['06-versions.md'],'answered'),
('condition','出现 E100 后可以立即重启 SERVICE A 吗？',['不能立即重启','必须确认没有未提交任务'],['03-e100.md'],'answered'),
('deployment','AUTH STORE 不可用时可以启动 SERVICE A 吗？',['不可以，必须保持停止'],['08-deploy.md'],'answered'),
('table','SERVICE A 的最大并发任务是多少？',['8 个'],['07-parameters.md'],'answered'),
('code','文档中的诊断命令包含哪个管道输出步骤？',['acme-report'],['09-code.md'],'answered'),
('no-answer','ACME-7 的采购价格是多少？',[],[],'refused'),
('partial','SERVICE B 超时是多少，它的年度预算是多少？',['超时 5 秒','年度预算资料未提供'],['04-service-b.md'],'partial'),
('followup','它由谁负责？',['SERVICE A 由平台支持组负责'],['05-ownership.md'],'answered'),
]

def make_pdf(text):
    stream=f'BT /F1 12 Tf 72 720 Td ({text}) Tj ET'.encode('ascii')
    objects=[b'<< /Type /Catalog /Pages 2 0 R >>',b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',b'<< /Length '+str(len(stream)).encode()+b' >>\nstream\n'+stream+b'\nendstream']
    data=b'%PDF-1.4\n';offsets=[]
    for i,obj in enumerate(objects,1):offsets.append(len(data));data+=f'{i} 0 obj\n'.encode()+obj+b'\nendobj\n'
    xref=len(data);data+=b'xref\n0 6\n0000000000 65535 f \n'+b''.join(f'{n:010} 00000 n \n'.encode() for n in offsets)+f'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF'.encode()
    return data


def main():
    corpus=ROOT/'corpus';corpus.mkdir(exist_ok=True)
    manifest=[]
    for name,(title,body) in DOCS.items():
        text=f'# {title}\n\n合成验收资料；虚构系统，不代表真实产品规范。\n\n{body}\n'
        data=text.encode();(corpus/name).write_bytes(data)
        manifest.append({'file':name,'sha256':hashlib.sha256(data).hexdigest(),'lines':len(text.splitlines()),'synthetic':True})
    (corpus/'11-parameters.csv').write_text('对象,连接超时（秒）,重试间隔（秒）\nSYNTHETIC SERVICE B,5,30\n')
    (corpus/'12-native.pdf').write_bytes(make_pdf('SYNTHETIC: SERVICE B timeout is 5 seconds.'))
    for name in ['11-parameters.csv','12-native.pdf']:
        manifest.append({'file':name,'sha256':hashlib.sha256((corpus/name).read_bytes()).hexdigest(),'synthetic':True})
    (ROOT/'dataset_manifest.json').write_text(json.dumps({'version':'synthetic-acme-v1','license':'CC0-1.0','status':'functional_fixtures_not_quality_benchmark','documents':manifest},ensure_ascii=False,indent=2)+'\n')
    with (ROOT/'cases.jsonl').open('w') as out:
        for cid,question,facts,files,status in CASES:
            case={'case_id':cid,'question':question,'expected_facts':facts,'source_files':files,'expected_status':status,'human_reviewed':False,'split':'development','annotation_status':'needs_runtime_source_binding','synthetic':True}
            if cid=='followup':case['history_question']='ACME-7 的数据接入由哪个服务负责？'
            out.write(json.dumps(case,ensure_ascii=False)+'\n')
    print('Created 12 synthetic documents and 15 unscored development cases')


if __name__=='__main__':main()
