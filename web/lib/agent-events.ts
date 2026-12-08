export type ToolTrace = { tool_call_id: string; tool: string; action_step?: number; status?: string; duration_ms?: number; stop_reason?: string | null; usage?: Record<string, unknown>; evidence_ids?: string[] };
export type AgentEvent = { kind: string; run_id: string; sequence: number; draft_version?: number; text?: string; answer?: string | null } & Partial<ToolTrace>;
export type AgentState = { runId: string; sequence: number; draftVersion: number; text: string; final: boolean; interrupted: boolean; tools: ToolTrace[] };
export const initialAgentState = (runId: string): AgentState => ({ runId, sequence: 0, draftVersion: 0, text: '', final: false, interrupted: false, tools: [] });
export function applyAgentEvent(state: AgentState, event: AgentEvent): AgentState {
  if (event.run_id !== state.runId || !Number.isSafeInteger(event.sequence) || event.sequence <= state.sequence || state.final || state.interrupted) return state;
  const version = event.draft_version ?? state.draftVersion;
  if (version < state.draftVersion) return state;
  const next = { ...state, sequence: event.sequence, draftVersion: version };
  if (event.kind === 'draft_reset') return { ...next, text: '' };
  if (event.kind === 'draft_delta') return { ...next, text: (version === state.draftVersion ? state.text : '') + (event.text ?? '') };
  if (event.kind === 'final') return { ...next, text: event.answer ?? '', final: true };
  if (['cancelled', 'tool_error', 'scope_invalid'].includes(event.kind)) return { ...next, interrupted: true };
  if (['tool_started', 'tool_result'].includes(event.kind) && event.tool_call_id && event.tool) {
    const tool: ToolTrace = { tool_call_id: event.tool_call_id, tool: event.tool, action_step: event.action_step,
      status: event.status ?? 'running', duration_ms: event.duration_ms, stop_reason: event.stop_reason, usage: event.usage, evidence_ids: event.evidence_ids };
    const previous = state.tools.find(t => t.tool_call_id === tool.tool_call_id);
    return { ...next, tools: previous ? state.tools.map(t => t === previous ? { ...t, ...tool } : t) : [...state.tools, tool] };
  }
  return next;
}
