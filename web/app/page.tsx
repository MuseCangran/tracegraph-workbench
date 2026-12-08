'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Activity, BookOpen, ChevronDown, Layers, LogOut, Menu, MessageSquare, Network, Plus, Settings, X } from 'lucide-react';
import { EnterpriseRag } from '@/components/enterprise-rag';
import { EnterpriseGraph } from '@/components/enterprise-graph';
import { KnowledgeManager } from '@/components/knowledge-manager';
import { EvaluationWorkspace } from '@/components/evaluation-workspace';
import { LegacyWorkbench } from '@/components/legacy-workbench';
import { LibraryOverview } from '@/components/library-overview';
import { SettingsCenter } from '@/components/settings-center';
import { TaskCenter } from '@/components/task-center';
import { knowledgeRequest, KnowledgeApiError, type Account } from '@/lib/knowledge-api';
import { TaskRequestScope } from '@/lib/task-center';
import { productHref, readProductLocation, type ProductLocation } from '@/lib/product-navigation';

type RecentConversation = { id: string; title: string };
const navigation = [
  { view: 'chat' as const, label: '问答', icon: MessageSquare },
  { view: 'libraries' as const, label: '知识库', icon: BookOpen },
  { view: 'explore' as const, label: '知识探索', icon: Network },
  { view: 'tasks' as const, label: '任务中心', icon: Activity },
];
const titles = { chat: '新对话', libraries: '知识库', explore: '知识探索', tasks: '任务中心', settings: '管理与设置', quality: '回答质量', diagnostics: '开发诊断' };

export default function Home() {
  const [location, setLocation] = useState<ProductLocation>({ view: 'chat' });
  const locationRef = useRef(location);
  const recentGeneration = useRef(0);
  const [account, setAccount] = useState<Account | null>(null);
  const [checking, setChecking] = useState(true);
  const [sessionError, setSessionError] = useState('');
  const [isAdmin, setIsAdmin] = useState(false);
  const [recent, setRecent] = useState<RecentConversation[]>([]);
  const [drawer, setDrawer] = useState(false);
  const [accountMenu, setAccountMenu] = useState(false);
  const [chatKey, setChatKey] = useState(0);
  const [settingsDirty, setSettingsDirty] = useState(false);
  const navigationScope = useRef(new TaskRequestScope());
  const navigationRequest = navigationScope.current.capture();
  const settingsDirtyRef = useRef(settingsDirty);
  settingsDirtyRef.current = settingsDirty;
  locationRef.current = location;
  const menuButton = useRef<HTMLButtonElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const loadRecent = useCallback(async () => {
    const generation = ++recentGeneration.current;
    try { const rows = await knowledgeRequest<RecentConversation[]>('/rag/conversations'); if (generation === recentGeneration.current) setRecent(rows); }
    catch { if (generation === recentGeneration.current) setRecent([]); }
  }, []);
  useEffect(() => {
    setLocation(readProductLocation(window.location.search));
    const onPop = () => {
      if (settingsDirtyRef.current && !window.confirm('设置尚未保存，离开会放弃当前修改。是否离开？')) {
        window.history.pushState(null, '', productHref(locationRef.current)); return;
      }
      navigationScope.current.next(); setChatKey(value => value + 1); setSettingsDirty(false); setLocation(readProductLocation(window.location.search)); setDrawer(false);
    };
    window.addEventListener('popstate', onPop);
    return () => { navigationScope.current.cancel(); window.removeEventListener('popstate', onPop); };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    knowledgeRequest<Account>('/session', { signal: controller.signal }).then(value => { if (!controller.signal.aborted) setAccount(value); }).catch(e => {
      if (!controller.signal.aborted && !(e instanceof KnowledgeApiError && e.status === 401)) setSessionError('暂时无法连接服务，请稍后重试。');
    }).finally(() => { if (!controller.signal.aborted) setChecking(false); });
    const expired = () => { recentGeneration.current++; setAccount(null); setRecent([]); setIsAdmin(false); setSettingsDirty(false); navigationScope.current.next(); };
    window.addEventListener('workbench:session-expired', expired);
    return () => { controller.abort(); window.removeEventListener('workbench:session-expired', expired); };
  }, []);
  useEffect(() => {
    if (!account) return;
    let active = true;
    const recentTimer = window.setInterval(() => void loadRecent(), 5000);
    knowledgeRequest<{is_system_admin:boolean}>('/admin/settings/access').then(result => { if (active) setIsAdmin(result.is_system_admin); }).catch(() => { if (active) setIsAdmin(false); });
    return () => { active = false; window.clearInterval(recentTimer); recentGeneration.current++; };
  }, [account, loadRecent]);
  useEffect(() => { if (account) void loadRecent(); }, [location.view, location.conversation, account, loadRecent]);
  useEffect(() => {
    if (!drawer) return;
    closeButton.current?.focus();
    const previous = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => { document.body.style.overflow = previous; menuButton.current?.focus(); };
  }, [drawer]);
  function navigate(next: ProductLocation, newChat = false) {
    if (next.view === location.view && next.conversation === location.conversation && next.library === location.library && !newChat) return;
    if (settingsDirty && !window.confirm('设置尚未保存，离开会放弃当前修改。是否离开？')) return;
    navigationScope.current.next(); setChatKey(value => value + 1); setSettingsDirty(false); setDrawer(false); setAccountMenu(false);
    window.history.pushState(null, '', productHref(next)); setLocation(next);
  }
  const conversationChanged = useCallback((id?: string) => {
    const next: ProductLocation = { view: 'chat', ...(id ? { conversation: id } : {}) };
    window.history.replaceState(null, '', productHref(next)); setLocation(next);
  }, []);
  async function logout() {
    if (settingsDirty && !window.confirm('设置尚未保存，退出会放弃当前修改。是否退出？')) return;
    try {
      await knowledgeRequest('/session', { method: 'DELETE' });
      recentGeneration.current++; setAccount(null); setRecent([]); setIsAdmin(false); setSettingsDirty(false); navigationScope.current.next(); setAccountMenu(false);
    } catch { setSessionError('退出失败，请重试。'); }
  }
  if (checking) return <div className="product-loading" role="status"><Layers/><p>正在打开知识空间…</p></div>;
  if (!account) return <SignIn error={sessionError} onLogin={value => { setAccount(value); setSessionError(''); }}/>;
  const title = location.view === 'chat' && location.conversation ? recent.find(row => row.id === location.conversation)?.title ?? '对话' : titles[location.view];
  return <div className={`product-shell${drawer ? ' has-drawer' : ''}`}>
    {drawer && <button className="product-drawer-backdrop" aria-label="关闭导航" onClick={() => setDrawer(false)}/>}
    <aside className="product-sidebar" aria-label="工作空间导航" onKeyDown={event => {
      if (event.key === 'Escape') setDrawer(false);
      if (drawer && event.key === 'Tab') {
        const items = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('button:not(:disabled), a[href], input'));
        const first = items[0], last = items.at(-1);
        if (event.shiftKey && document.activeElement === first) {event.preventDefault();last?.focus();}
        else if (!event.shiftKey && document.activeElement === last) {event.preventDefault();first?.focus();}
      }
    }}>
      <div className="product-brand"><span><Layers/></span><strong>TraceGraph<small>知识空间</small></strong><button className="product-drawer-close" ref={closeButton} aria-label="收起导航" onClick={() => setDrawer(false)}><X/></button></div>
      <button className="product-new-chat" onClick={() => navigate({view:'chat'}, true)}><Plus size={18}/>新对话</button>
      <nav className="product-navigation">{navigation.map(item => <button key={item.view} aria-current={location.view === item.view ? 'page' : undefined} onClick={() => navigate({view:item.view})}><item.icon size={19}/>{item.label}</button>)}</nav>
      {!!recent.length && <section className="product-recents"><h2>最近对话</h2>{recent.map(row => <button key={row.id} aria-current={location.conversation === row.id ? 'page' : undefined} title={row.title} onClick={() => navigate({view:'chat',conversation:row.id})}>{row.title || '未命名对话'}</button>)}</section>}
      <div className="product-sidebar-bottom">
        {isAdmin && <button className="product-settings-link" aria-current={location.view === 'settings' ? 'page' : undefined} onClick={() => navigate({view:'settings'})}><Settings size={18}/>管理与设置</button>}
        {accountMenu && <div className="product-account-menu"><p>{account.email}</p>{isAdmin && <button onClick={() => navigate({view:'quality'})}>回答质量</button>}<button onClick={() => navigate({view:'diagnostics'})}>开发诊断</button><button onClick={() => void logout()}><LogOut size={16}/>退出登录</button></div>}
        <button className="product-account" aria-expanded={accountMenu} onClick={() => setAccountMenu(value => !value)}><span className="product-avatar">{account.email.slice(0,1).toUpperCase()}</span><span><strong>我的工作空间</strong><small>{isAdmin ? '系统管理员' : '个人账户'}</small></span><ChevronDown size={16}/></button>
      </div>
    </aside>
    <div className="product-body">
      <header className="product-topbar"><button ref={menuButton} className="product-menu-toggle" aria-label="打开导航" aria-expanded={drawer} onClick={() => setDrawer(true)}><Menu/></button><span>{title}</span><span className="product-topbar-note">基于资料 · 回到来源</span></header>
      <main id="main-content" className={`product-main product-view-${location.view}`}>
        {account.preview && <aside className="product-preview-notice" role="status"><strong>前端演示预览</strong> · 合成数据，仅供查看界面；未连接数据库或模型。点击左侧最近对话查看示例回答与图谱。</aside>}
        {sessionError && <p role="alert" className="km-error">{sessionError}</p>}
        {location.view === 'chat' && <EnterpriseRag key={chatKey} initialKbId={location.library} conversationId={location.conversation} isCurrentView={navigationRequest.isCurrent} onConversationChange={id => { if (navigationRequest.isCurrent()) conversationChanged(id); }} onConversationsChange={() => { if (navigationRequest.isCurrent()) void loadRecent(); }} onNavigate={next => { if (navigationRequest.isCurrent()) navigate(next); }}/>}
        {location.view === 'libraries' && (location.library ? <KnowledgeManager key={location.library} initialKbId={location.library} onBack={() => navigate({view:'libraries'})} onNavigate={next => { if (navigationRequest.isCurrent()) navigate(next); }}/> : <LibraryOverview onSettings={isAdmin ? () => navigate({view:'settings'}) : undefined} onOpen={id => { if (navigationRequest.isCurrent()) navigate({view:'libraries',library:id}); }}/>)}
        {location.view === 'explore' && <EnterpriseGraph/>}
        {location.view === 'tasks' && <TaskCenter onNavigate={next => { if (navigationRequest.isCurrent()) navigate(next); }}/>}
        {location.view === 'settings' && <SettingsCenter onDirtyChange={setSettingsDirty} onNavigate={next => { if (navigationRequest.isCurrent()) navigate(next); }}/>}
        {location.view === 'quality' && (isAdmin ? <EvaluationWorkspace/> : <div className="product-empty"><h1>需要管理权限</h1><p>请联系系统管理员。</p></div>)}
        {location.view === 'diagnostics' && <LegacyWorkbench/>}
      </main>
    </div>
  </div>;
}

function SignIn({ onLogin, error: initialError }: {onLogin:(account:Account)=>void;error:string}) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(initialError);
  async function submit(event: React.FormEvent) {
    event.preventDefault(); setBusy(true); setError('');
    try { const account = await knowledgeRequest<Account>('/session', {method:'POST',body:JSON.stringify({email,password})}); setPassword(''); onLogin(account); }
    catch(e) { setError(e instanceof Error ? e.message : '登录失败，请重试'); }
    finally { setBusy(false); }
  }
  return <main className="product-signin"><div className="product-signin-brand"><Layers/><span>TraceGraph Workbench</span></div><section className="product-signin-card"><span className="product-signin-mark"><Layers/></span><h1>让知识，成为你的答案。</h1><p>登录后，在你的资料中寻找答案。</p><form onSubmit={e => void submit(e)}><label>邮箱<input required type="email" autoComplete="username" value={email} onChange={e => setEmail(e.target.value)} placeholder="请输入邮箱"/></label><label>密码<input required type="password" autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} placeholder="请输入密码"/></label>{error && <p role="alert" className="km-error">{error}</p>}<button className="product-primary" disabled={busy} type="submit">{busy ? '正在登录…' : '登录'}</button></form><small>需要账号？请联系工作空间管理员。</small></section><p className="product-signin-footer">每一个答案，都有来源可循。</p></main>;
}
