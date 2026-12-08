"""Create clearly synthetic development cases; no model calls, no test-label tuning."""
import json
from pathlib import Path
from workbench.domain.contracts import fingerprint


def main():
    root=Path(__file__).resolve().parents[1]/'examples'/'specialized-diagnostics'
    root.mkdir(parents=True,exist_ok=True)
    families=[
        ('rare','R-417 在星桥网关 v3.2 双写场景表示重试冲突。',['R-417 表示什么？','该错误涉及哪个版本？','什么场景触发 R-417？','R-418 的含义是否有记录？']),
        ('identity','甲车间的天衡控制器型号 TH-7，乙车间的同名控制器型号 TH-8。两者是不同设备。',['甲车间的天衡是什么型号？','乙车间的同名设备是什么型号？','两个天衡是否是同一设备？','未说明车间时能唯一确定天衡吗？']),
        ('near_model','AX-70 温度上限是 70 摄氏度。AX-7O 温度上限是 40 摄氏度，末位为字母 O。',['AX-70 的温度上限是什么？','AX-7O 的温度上限是什么？','AX-70 与 AX-7O 的末位有何不同？','能把 AX-70 的上限用于 AX-7O 吗？']),
        ('version','星桥 v3.2 双写时关闭重试；v3.3 双写时允许开启重试。上传日期不能替代业务版本。',['v3.2 双写时怎样设置重试？','v3.3 双写时怎样设置重试？','两版本的规则区别是什么？','未说明版本时能给统一设置吗？']),
        ('exception','星桥 v3.2 开启双写且未启用灾备时关闭自动重试。灾备已启用时本条不适用，并未规定相反动作。',['无灾备且双写时如何设置？','开启灾备能推出应开启重试吗？','没有灾备状态时还缺什么信息？','规则不适用是否等于执行相反动作？']),
        ('multihop','关闭重试前须完成操作 P-8。P-8 包括暂停入流、确认积压清空。积压非空时不得修改设置。',['关闭重试前执行什么操作？','P-8 的步骤是什么？','积压未清空能修改设置吗？','关闭重试前必须满足哪两个条件？']),
        ('objects','东站超时 30 秒；西站超时 500 毫秒。各站参数不得互换。',['东站超时是多少？','西站超时是多少？','西站值的单位是什么？','30 秒适用于哪个站？']),
        ('conflict','同一审核级别的通知 A 规定 Q-9 阈值为 10，通知 B 规定同版本同条件为 20。没有优先级说明。',['Q-9 阈值能唯一确定吗？','两份通知的冲突是什么？','可否用多数转载判定阈值？','解决冲突需要补什么资料？']),
        ('copies','原通知 C 规定 Z-3 限制为 5。转载 C1 与 C2 均复制 C，不是独立核验。摘要 S 由 C 自动生成。',['Z-3 限制是多少？','C1 与 C2 是否是独立印证？','摘要 S 能否当作第二个原始来源？','这些材料有几份已声明独立原文？']),
        ('regression','青禾服务维护窗口为周三 02:00–03:00。文档未说明紧急联系电话和周末维护安排。',['常规维护在哪一天？','维护窗口起止时间是什么？','紧急联系电话是什么？','周末是否安排维护？']),
    ]
    corpus=[];cases=[]
    for family,body,questions in families:
        cid='synthetic-dev-'+family
        corpus.append({'doc_id':cid,'family':family,'body':'【合成资料，仅用于开发诊断】\n'+body,'license':'project-authored-synthetic','split':'dev'})
        for i,q in enumerate(questions,1):
            cases.append({'case_id':cid+'-'+str(i),'family':family,'question':q,'doc_ids':[cid],
                          'split':'dev','provenance':'synthetic','human_reviewed':False,
                          'reference_facts':None,'gold_source_spans':None,'status':'needs_annotation'})
    for name,rows in [('corpus.jsonl',corpus),('cases.jsonl',cases)]:
        (root/name).write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows))
    (root/'manifest.json').write_text(json.dumps({'schema':'specialized-diagnostic-v1','dev_cases':len(cases),
        'synthetic_documents':len(corpus),'real_documents':0,'public_documents':0,'frozen_test_cases':0,
        'frozen_test_target':240,'test_family_overlap_allowed':False,'human_reviewed':False,
        'quality_results':None,'dataset_fingerprint':fingerprint([corpus,cases]),
        'pending':['Independent real/public test document families','Source-span labels','Human review','Explicit model/evaluation budget']},ensure_ascii=False,indent=2)+'\n')
    print(f'Created {len(cases)} synthetic development questions; 0 labeled/frozen test questions.')


if __name__=='__main__':main()
