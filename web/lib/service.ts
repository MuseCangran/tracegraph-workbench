export function serviceUrl(path: string) {
  const runtime = typeof window === 'undefined' ? undefined : (window as Window & { KG_CONFIG?: { apiBase?: string } }).KG_CONFIG?.apiBase;
  return `${(runtime ?? process.env.NEXT_PUBLIC_RAG_API_URL ?? '').replace(/\/$/, '')}${path}`;
}
let version: string | undefined;
export function setIndexVersion(value: string | undefined) { version = value; }
export async function readService<T>(path: string, signal?: AbortSignal): Promise<T> {
  const scoped = version && !path.includes('index_version=') ? `${path}${path.includes('?') ? '&' : '?'}index_version=${encodeURIComponent(version)}` : path;
  const response = await fetch(serviceUrl(scoped), { signal: signal ?? AbortSignal.timeout(20000) });
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail ?? '读取失败，请刷新索引后重试');
  return data as T;
}
export type ServiceHealth = { mode?: 'enterprise' | 'legacy'; index_ready: boolean; index_version?: string; synthetic?: boolean; model_configured?: boolean; detail?: string; counts?: Record<string, number> };
