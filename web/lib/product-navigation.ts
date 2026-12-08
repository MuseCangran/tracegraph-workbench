export type ProductView = 'chat' | 'libraries' | 'explore' | 'tasks' | 'settings' | 'quality' | 'diagnostics';
export type ProductLocation = { view: ProductView; conversation?: string; library?: string };
const views = new Set<ProductView>(['chat', 'libraries', 'explore', 'tasks', 'settings', 'quality', 'diagnostics']);
export function readProductLocation(search: string): ProductLocation {
  const params = new URLSearchParams(search);
  const raw = params.get('view') ?? 'chat';
  if (!views.has(raw as ProductView)) return { view: 'chat' };
  const view = raw as ProductView;
  const conversation = view === 'chat' ? params.get('conversation') : null;
  const library = (view === 'libraries' || view === 'chat' && !conversation) ? params.get('library') : null;
  return { view, ...(conversation ? { conversation } : {}), ...(library ? { library } : {}) };
}
export function productHref(location: ProductLocation): string {
  const params = new URLSearchParams({ view: location.view });
  if (location.view === 'chat' && location.conversation) params.set('conversation', location.conversation);
  if ((location.view === 'libraries' || location.view === 'chat' && !location.conversation) && location.library) params.set('library', location.library);
  return `?${params}`;
}
