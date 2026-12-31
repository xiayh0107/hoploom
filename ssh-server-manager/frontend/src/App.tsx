import {lazy,Suspense,useCallback,useEffect,useMemo,useRef,useState,type MouseEvent as ReactMouseEvent} from 'react';
import {api,setCsrf} from './api';
import {useDialogState,useHash,usePreference} from './hooks';
import type {Credential,Host,RuntimeInfo} from './types';
import TransferPanel from './TransferPanel';
import {batchRefresh} from './batchRefresh';
import {hostTone} from './pages/hostInventory';
import {useHeartbeat, type HeartbeatMonitor} from './useHeartbeat';
import HeartbeatNotices from './HeartbeatNotices';
import {Button,ErrorNotice,Icon,StatusDot} from './ui';
const CredentialEditor=lazy(()=>import('./pages/CredentialsPage').then(module=>({default:module.CredentialEditor})));
const HostsPage=lazy(()=>import('./pages/HostsPage'));
const FilesPage=lazy(()=>import('./pages/FilesPage'));
const TagsPage=lazy(()=>import('./pages/TagsPage'));
const PortsPage=lazy(()=>import('./pages/PortsPage'));
const AuditPage=lazy(()=>import('./pages/AuditPage'));
const SkillsPage=lazy(()=>import('./pages/SkillsPage'));
const PluginsPage=lazy(()=>import('./pages/PluginsPage'));
const CredentialsPage=lazy(()=>import('./pages/CredentialsPage'));

// An embedded panel may reuse a backend predating expiring status and defaults.
function hostSnapshot(host: Host): Host {
  if (host.availability) return host;
  return {...host, availability: host.last_test_at ? 'stale' : 'unknown', last_heartbeat_at: host.last_success_at};
}

// WebKit can leave focus on the page or on a parent dialog when a button
// is clicked. Set the return target before the click handler opens a modal.
function focusPointerButton(event: ReactMouseEvent) {
  if (!event.detail || !(event.target instanceof Element)) return;
  const button = event.target.closest('button:enabled');
  if (button instanceof HTMLButtonElement && button.tabIndex >= 0 && button !== document.activeElement) {
    button.focus({preventScroll: true});
  }
}

export default function App() {
  const hash=useHash(),[runtime,setRuntime]=useState<RuntimeInfo>(),[hosts,setHosts]=useState<Host[]>([]),[credentials,setCredentials]=useState<Credential[]>([]),[error,setError]=useState<unknown>(),[expired,setExpired]=useState(false),[loading,setLoading]=useState(true),[createCredential,setCreateCredential]=useDialogState<{done:(credential:Credential)=>void}|null>('host-new-credential',null);
  const [theme,setTheme]=usePreference('theme','system'),[accent,setAccent]=usePreference('accent','teal');
  const refreshSequence=useRef(0),initializeSequence=useRef(0),fullSequence=useRef(0),hostSequence=useRef(new Map<string,number>());
  const readSnapshots=useCallback(async(ids?:string[])=>{
    const current=++refreshSequence.current;
    if(ids===undefined){
      fullSequence.current=current;
      const [h,c]=await Promise.all([api<Host[]>('/hosts'),api<Credential[]>('/credentials')]);
      if(current!==fullSequence.current)return;
      setHosts(previous=>{
        const byId=new Map(previous.map(host=>[host.id,host])),received=new Set(h.map(host=>host.id));
        const merged=h.map(hostSnapshot).map(host=>(hostSequence.current.get(host.id)||0)>current?byId.get(host.id)||host:host);
        return [...merged,...previous.filter(host=>!received.has(host.id)&&(hostSequence.current.get(host.id)||0)>current)];
      });
      setCredentials(c);
    }else{
      ids.forEach(id=>hostSequence.current.set(id,current));
      const h=await Promise.all(ids.map(id=>api<Host>(`/hosts/${encodeURIComponent(id)}`)));
      if(current<fullSequence.current)return;
      setHosts(previous=>{
        const updates=new Map(h.filter(host=>hostSequence.current.get(host.id)===current).map(host=>[host.id,hostSnapshot(host)]));
        const merged=previous.map(host=>{const next=updates.get(host.id);updates.delete(host.id);return next||host;});
        return [...merged,...updates.values()];
      });
    }
  },[]);
  const refresh=useMemo(()=>batchRefresh(readSnapshots),[readSnapshots]);
  const monitor = useHeartbeat(Boolean(runtime?.capabilities.heartbeat && !loading && !expired), hosts, setHosts, refresh);
  // Age saved observations even when the page stays open. No network polling.
  useEffect(() => {
    let next = Infinity;
    for (const host of hosts) {
      if (host.availability === 'stale' || !host.status_expires_at) continue;
      const end = Date.parse(host.status_expires_at);
      if (Number.isFinite(end)) next = Math.min(next, end);
    }
    if (!Number.isFinite(next)) return;
    const timer = window.setTimeout(() => {
      const now = Date.now();
      setHosts(current => current.map(host => host.status_expires_at && Date.parse(host.status_expires_at) <= now
        ? {...host, availability: 'stale'} : host));
    }, Math.max(0, next - Date.now()));
    return () => window.clearTimeout(timer);
  }, [hosts]);
  const initialize=useCallback(async()=>{const current=++initializeSequence.current;setLoading(true);setError(undefined);try{const value=await api<RuntimeInfo>('/runtime');if(current!==initializeSequence.current)return;setCsrf(value.csrf);setRuntime(value);await refresh();if(current===initializeSequence.current)setExpired(false);}catch(reason){if(current===initializeSequence.current)setError(reason);}finally{if(current===initializeSequence.current)setLoading(false);}},[refresh]);
  useEffect(()=>{void initialize();const invalidate=()=>{fullSequence.current=++refreshSequence.current;initializeSequence.current++;};const expire=()=>{invalidate();setExpired(true);};window.addEventListener('ssm-session-expired',expire);return()=>{invalidate();window.removeEventListener('ssm-session-expired',expire);};},[initialize]);
  useEffect(()=>{const media=matchMedia('(prefers-color-scheme: dark)');const apply=()=>{document.documentElement.dataset.theme=theme==='system'?(media.matches?'dark':'light'):theme;document.documentElement.dataset.accent=accent;};apply();media.addEventListener('change',apply);return()=>media.removeEventListener('change',apply);},[theme,accent]);
  const section=hash.startsWith('#/servers/')?'hosts':hash.split('?')[0].split('/')[1]||'hosts';
  if(expired) return <div className="session-screen"><h1>{runtime?.shell==='desktop'?'Desktop':'Browser'} session expired</h1>{runtime?.shell==='desktop'?<p>Quit and reopen Hoploom to start a new session. Your last action was not repeated.</p>:document.querySelector('meta[name="hoploom-frame"]')?<><p>Reload this view to start a new session. Your previous action has not been replayed.</p><Button onClick={()=>location.reload()}>Reload Hoploom</Button></>:<p>Open a new session with <code>hoploom ui</code>. Your previous action has not been replayed.</p>}</div>;
  if(!runtime||error) return <div className="session-screen"><h1>Hoploom</h1>{loading?<p>Loading local workspace…</p>:<><ErrorNotice error={error}/><Button onClick={()=>void initialize()}>Retry initialization</Button></>}</div>;
  return <div className="app-shell" onClickCapture={focusPointerButton}><aside className="sidebar"><div className="brand"><div className="brand-mark"><Icon name="terminal"/></div><div><strong>Hoploom</strong><small>Local · {location.hostname}</small></div></div><nav className="nav" aria-label="Primary navigation">{[['hosts','Hosts'],['files','Files'],['ports','Ports'],['tags','Tags'],['skills','Skills'],['plugins','Plugins'],['credentials','Credentials'],['audit','Audit']].map(([id,label])=><a key={id} aria-label={label} className={section===id?'active':''} href={`#/${id}`} aria-current={section===id?'page':undefined}><Icon name={id}/><span>{label}</span>{id==='hosts'&&<span className="count">{hosts.length}</span>}{id==='credentials'&&<span className="count">{credentials.length}</span>}</a>)}</nav><div className="recent"><span className="nav-label">Recent</span>{[...hosts].filter(h=>h.last_success_at).sort((a,b)=>(b.last_success_at||'').localeCompare(a.last_success_at||'')).slice(0,3).map(host=><a key={host.id} href={`#/hosts/${encodeURIComponent(host.alias)}`}><StatusDot tone={hostTone(host)}/><span className="recent-alias">{host.alias}</span></a>)}</div><footer className="sidebar-footer"><div className="session-heading"><StatusDot tone="ok"/>{runtime.shell==='desktop'?'Desktop':'Browser'} session</div><SessionExpiry runtime={runtime}/><span>Secrets in {runtime.vault?.name || 'OS credential vault'}</span><div className="theme-controls"><select aria-label="Theme" value={theme} onChange={e=>setTheme(e.target.value)}><option value="system">System</option><option value="light">Light</option><option value="dark">Dark</option><option value="contrast">High contrast</option></select><select aria-label="Accent" value={accent} onChange={e=>setAccent(e.target.value)}>{['teal','indigo','emerald','amber','rose','violet','graphite'].map(a=><option key={a}>{a}</option>)}</select></div><small>v{runtime.version} · loopback only</small></footer></aside><main className="main" data-section={section}><Suspense fallback={<div className="page-loading">Loading page…</div>}>{page(runtime,hosts,credentials,hash,refresh,initialize,setCreateCredential,monitor)}</Suspense></main><TransferPanel/>{monitor && <HeartbeatNotices alerts={monitor.alerts} policies={monitor.policies} hosts={hosts}/>}{createCredential&&<Suspense fallback={<div className="page-loading">Loading credential form…</div>}><CredentialEditor runtime={runtime} onClose={()=>setCreateCredential(null)} onSaved={async credential=>{await refresh();createCredential.done(credential);setCreateCredential(null);}}/></Suspense>}</div>;
}

function page(runtime:RuntimeInfo,hosts:Host[],credentials:Credential[],hash:string,refresh:(hostIds?:string[])=>Promise<void>,initialize:()=>Promise<void>,setCreateCredential:(value:{done:(credential:Credential)=>void})=>void,monitor?:HeartbeatMonitor){
  const section=hash.startsWith('#/servers/')?'hosts':hash.split('?')[0].split('/')[1]||'hosts';
  if(section === 'ports' || section === 'audit') {
    const rawId = hash.split('?')[0].split('/')[2];
    const scoped = rawId ? hosts.find(host => host.id === decodeHashPart(rawId)) : undefined;
    if (rawId && !scoped) return <div className="page" role="status">This host is unavailable. <a href="#/hosts">Select another host</a></div>;
    return section === 'ports' ? <PortsPage key={rawId} hosts={hosts} host={scoped}/> : <AuditPage key={rawId} host={scoped}/>;
  }
  if(section === 'files') {
    const rawId = hash.split('?')[0].split('/')[2];
    const path = new URLSearchParams(hash.split('?')[1] || '').get('path') || undefined;
    const target = rawId ? hosts.find(h => h.id === decodeHashPart(rawId)) : hosts[0];
    if (rawId && !target) return <div className="page" role="status">This file host is unavailable. <a href="#/hosts">Select another host</a></div>;
    return <FileEntry key={JSON.stringify([rawId, path])} hosts={hosts} runtime={runtime} credentials={credentials} target={target} path={path}/>;
  }
  if(section==='tags') return <TagsPage hosts={hosts} onRefresh={refresh}/>;
  if(section==='skills') return <SkillsPage hosts={hosts}/>;
  if(section==='plugins') return <PluginsPage hosts={hosts}/>;
  if(section==='credentials') return <CredentialsPage hosts={hosts} credentials={credentials} runtime={runtime} onRefresh={refresh} onRuntimeRefresh={initialize}/>;
  return <HostsPage hosts={hosts} credentials={credentials} runtime={runtime} onRefresh={refresh} hash={hash} onCreateCredential={done=>setCreateCredential({done})} monitor={monitor}/>;
}
// Returning to a previously visited file route must not silently start a new SSH connection.
function FileEntry({hosts, credentials, runtime, target, path}: {
  hosts: Host[]; credentials: Credential[]; runtime: RuntimeInfo; target?: Host; path?: string;
}) {
  const [ready, setReady] = useState(() => !history.state?.ssmFileVisit);
  useEffect(() => {
    if (ready && target) history.replaceState({...history.state, ssmFileVisit: true}, '');
  }, [ready, target?.id]);
  if (!ready && target) return <div className="page">
    <h1>Files · {target.alias}</h1>
    <p>History restored this view. Browse files to read {path || 'the remote home folder'} over SFTP.</p>
    <div className="identity-actions"><Button variant="primary" onClick={() => setReady(true)}>Browse files</Button><a href="#/hosts">Choose another host</a></div>
  </div>;
  return <FilesPage hosts={hosts} credentials={credentials} runtime={runtime} initialHostId={target?.id} initialPath={path}/>;
}

function decodeHashPart(part?:string){try{return part?decodeURIComponent(part):undefined;}catch{return undefined;}}
function SessionExpiry({runtime}:{runtime:RuntimeInfo}) {
  const [now,setNow]=useState(Date.now()),[offset]=useState(()=>Date.parse(runtime.server_time)-Date.now());useEffect(()=>{const timer=setInterval(()=>setNow(Date.now()),60000);return()=>clearInterval(timer);},[]);
  const session=runtime.session;
  const expires=session?Date.parse(session.expires_at):NaN;
  const remaining=Math.max(0,Math.ceil((expires-now-offset)/60000));
  return <span>Loopback only · {Number.isFinite(expires)?remaining>=60?`expires in ${Math.floor(remaining/60)} h${remaining%60?` ${remaining%60} m`:''}`:`expires in ${remaining} m`:'expiry unavailable'}</span>;
}
