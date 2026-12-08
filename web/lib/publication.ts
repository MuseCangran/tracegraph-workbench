export function publicationState(indexes:{active_revision:string|null;items:{id:string;status:string;extraction_quality?:{status?:string;fallback_chunks?:string[]}}[]}) {
  const ready=!!indexes.active_revision;
  const building=indexes.items.some(item=>item.status==='building'||item.status==='queued');
  const degraded=indexes.items.find(item=>item.id===indexes.active_revision)?.extraction_quality?.status==='degraded';
  return {ready,building,label:building?(ready?'正在更新，现有资料可继续使用':'正在准备问答资料'):ready?(degraded?'可用于问答（部分知识抽取降级）':'可用于问答'):'尚未准备问答资料'};
}

export function publicationSubmissionMessage(status:string):string {
  if(status==='queued')return '问答资料任务已排队；准备完成后将发布新版本。';
  if(status==='running')return '已有问答资料任务正在执行，请等待完成。';
  if(status==='succeeded')return '当前资料版本已准备完成，无需重复更新。';
  if(status==='failed'||status==='cancelled')return '此版本的上次准备任务未完成，请在发布记录中重试。';
  return '已读取当前发布状态，请核对发布记录。';
}
