import React, { useCallback, useEffect, useState } from 'react';
import { api, ApiError, type Account, type Metrics, type Transfer } from './api';
import { Toasts, icons, useToasts } from './components/ui';
import { Deck } from './views/Deck';
import { TransferLab } from './views/TransferLab';
import { RaceLab } from './views/RaceLab';
import { AuditView } from './views/AuditView';
import { Login } from './views/Login';
import {
  canSeeAudit, canWrite, clearSession, getRefreshToken, getUser, isAdmin, type SessionUser,
} from './auth';

type View = 'deck' | 'lab' | 'race' | 'audit';

const TITLES: Record<View, { title: string; sub: string }> = {
  deck: { title: 'Command deck', sub: 'every balance is derived from entries, never stored' },
  lab: { title: 'Transfer lab', sub: 'retry the same request and watch it charge once' },
  race: { title: 'Race lab', sub: 'concurrency scenarios, real threads, real invariants' },
  audit: { title: 'Audit chain', sub: 'append-only, hash-linked, tamper-evident' },
};

const VIEWS: View[] = ['deck', 'lab', 'race', 'audit'];

const viewFromHash = (): View => {
  const h = window.location.hash.replace('#', '');
  return (VIEWS as string[]).includes(h) ? (h as View) : 'deck';
};

export function App() {
  const [session, setSession] = useState<SessionUser | null>(getUser());
  const [view, setViewState] = useState<View>(viewFromHash);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [metrics, setMetrics] = useState<Metrics | null>(null);
  const [transfers, setTransfers] = useState<Transfer[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [demoMode, setDemoMode] = useState(true);
  const [now, setNow] = useState(() => new Date());
  const { toasts, push } = useToasts();

  // Views are deep-linkable (#race), which also makes the screens easy to
  // screenshot and to send to someone.
  const setView = useCallback((next: View) => {
    setViewState(next);
    if (window.location.hash !== `#${next}`) window.location.hash = next;
  }, []);

  useEffect(() => {
    const onHash = () => setViewState(viewFromHash());
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  // Metrics are an operator surface: a customer gets 403 on /metrics, so the
  // UI only asks for them when the role may read the ledger's counters.
  const refresh = useCallback(async () => {
    const wantsMetrics = canSeeAudit(session?.role);
    const [a, t] = await Promise.all([api.accounts(), api.transfers(40)]);
    setAccounts(a.items);
    setTransfers(t.items);
    setMetrics(wantsMetrics ? await api.metrics() : null);
    setSelectedId((cur) => cur ?? a.items.find((x) => !x.is_system)?.id ?? null);
  }, [session?.role]);

  useEffect(() => {
    if (!getUser()) return undefined;
    let live = true;
    (async () => {
      try {
        const health = await api.health();
        if (!live) return;
        setDemoMode(health.demo_mode);
        await refresh();
        if (!live) return;
        if (accounts.length === 0) {
          const created = await api.seed();
          if (!live) return;
          await refresh();
          const made = Object.values(created).some((v) => v > 0);
          if (made) {
            push('Demo ledger seeded.', 'ok',
              `${created.accounts ?? 0} accounts · ${created.transfers ?? 0} transfers`);
          }
        }
      } catch (e) {
        const err = e as ApiError;
        push('Cannot reach the API.', 'err', err.message ?? 'start uvicorn on port 8000');
      }
    })();
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refresh]);

  useEffect(() => {
    const t = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(t);
  }, []);

  const seed = useCallback(async () => {
    try {
      const created = await api.seed();
      await refresh();
      const nothing = Object.values(created).every((v) => !v);
      push(nothing ? 'Demo data was already there.' : 'Demo ledger seeded.', 'ok',
        `${created.accounts ?? 0} accounts · ${created.transfers ?? 0} transfers · ${created.holds ?? 0} holds`);
    } catch (e) {
      push('Seed failed.', 'err', String((e as ApiError).message));
    }
  }, [refresh, push]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLSelectElement) return;
      if (e.key === '1') setView('deck');
      if (e.key === '2') setView('lab');
      if (e.key === '3') setView('race');
      if (e.key === '4') setView('audit');
      if (e.key.toLowerCase() === 'r') refresh().catch(() => undefined);
      if (e.key.toLowerCase() === 's') seed();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [refresh, seed, setView]);

  const chainOk = metrics?.audit_chain_valid ?? true;
  const balanced = (metrics?.system_balance_minor ?? 0) === 0;

  // Role-aware navigation: a customer never sees the audit chain, an auditor
  // gets no screen that writes, and the race lab is admin-only because it runs
  // scenarios against the live ledger.
  const allItems: { key: View; label: string; icon: React.ReactNode; allow: boolean }[] = [
    { key: 'deck', label: 'Command deck (1)', icon: icons.deck, allow: true },
    { key: 'lab', label: 'Transfer lab (2)', icon: icons.lab, allow: canWrite(session?.role) },
    { key: 'race', label: 'Race lab (3)', icon: icons.race, allow: isAdmin(session?.role) },
    { key: 'audit', label: 'Audit chain (4)', icon: icons.audit, allow: canSeeAudit(session?.role) },
  ];
  const railItems = allItems.filter((item) => item.allow);

  const signOut = useCallback(async () => {
    const refreshToken = getRefreshToken();
    if (refreshToken) await api.logout(refreshToken).catch(() => undefined);
    clearSession();
    setSession(null);
  }, []);

  if (!session) {
    return <Login onDone={() => setSession(getUser())} />;
  }

  return (
    <div className="shell">
      <nav className="rail" aria-label="Sections">
        <div className="brand-mark">LL</div>
        {railItems.map((item) => (
          <button
            key={item.key}
            className="rail-btn"
            data-label={item.label}
            aria-current={view === item.key}
            aria-label={item.label}
            onClick={() => setView(item.key)}
          >
            {item.icon}
          </button>
        ))}
        <div className="rail-spacer" />
        <button className="rail-btn" data-label="Re-seed demo data (s)" aria-label="Seed demo data" onClick={seed}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.7} strokeLinecap="round">
            <path d="M12 3v4M12 17v4M3 12h4M17 12h4" />
            <circle cx="12" cy="12" r="3.2" />
          </svg>
        </button>
      </nav>

      <main className="main">
        <div className="topbar">
          <h1>
            {TITLES[view].title} <span>· {TITLES[view].sub}</span>
          </h1>
          <span className="spacer" />
          <span className={`pill ${balanced ? 'ok' : 'bad'}`}>
            <span className="dot" />sum of entries = {metrics?.system_balance_minor ?? 0}
          </span>
          <span className={`pill ${chainOk ? 'ok' : 'bad'}`}>
            <span className="dot" />audit {chainOk ? 'verified' : 'broken'}
          </span>
          <span className="pill">{demoMode ? 'demo mode' : 'locked'}</span>
          <span className="pill mono">{now.toLocaleTimeString()}</span>
          <span className="pill who-pill">{session.email} · {session.role}</span>
          <button className="btn sm ghost" onClick={() => refresh().catch(() => undefined)}>Refresh</button>
          <button className="btn sm ghost" onClick={signOut}>Sign out</button>
        </div>

        {view === 'deck' ? (
          <Deck
            accounts={accounts}
            metrics={metrics}
            transfers={transfers}
            selectedId={selectedId}
            onSelect={setSelectedId}
          />
        ) : null}
        {view === 'lab' ? (
          <TransferLab accounts={accounts} transfers={transfers} onChanged={refresh} push={push} />
        ) : null}
        {view === 'race' ? <RaceLab accounts={accounts} onChanged={refresh} push={push} /> : null}
        {view === 'audit' ? <AuditView push={push} onChanged={refresh} /> : null}

        <div className="legend-row" style={{ marginTop: 22 }}>
          <span><span className="kbd">1</span> deck</span>
          <span><span className="kbd">2</span> transfer lab</span>
          <span><span className="kbd">3</span> race</span>
          <span><span className="kbd">4</span> audit</span>
          <span><span className="kbd">r</span> refresh</span>
          <span><span className="kbd">s</span> seed</span>
        </div>
      </main>

      <Toasts toasts={toasts} />
    </div>
  );
}
