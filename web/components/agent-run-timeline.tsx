'use client';
import type { ToolTrace } from '@/lib/agent-events';
const names: Record<string,string> = {search_text:'检索文字',search_graph:'检索图谱',read_source:'核对来源',read_image:'读取原图',query_table:'查询表格'};
export function AgentRunTimeline({tools}:{tools:ToolTrace[]}) {
  if (!tools.length) return null;
  return <details className="rag-box"><summary>工具过程 · {tools.length} 次</summary><ol className="agent-timeline">{tools.map(tool=><li key={tool.tool_call_id}>
    <strong>{names[tool.tool] ?? tool.tool}</strong> · {tool.status === 'running' ? '执行中' : tool.status === 'ok' ? '已返回证据' : tool.status === 'partial' ? '部分证据' : '未完成'}
    {tool.duration_ms != null && <small> · {(tool.duration_ms/1000).toFixed(2)} 秒</small>}
    {tool.stop_reason && <p role="status">{tool.stop_reason}</p>}
    {tool.evidence_ids?.length ? <small> · {tool.evidence_ids.length} 项来源</small> : null}
    {Number(tool.usage?.unknown_usage_calls) > 0 && <p>部分模型用量未知</p>}
  </li>)}</ol></details>;
}
