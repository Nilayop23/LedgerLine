import React, { useEffect, useState } from 'react';
import {
  api, rupees, ApiError,
  type Account, type ScenarioInfo, type ScenarioRun, type ScenarioUnit,
} from '../api';

type Props = {
  accounts: Account[];
  onChanged: () => Promise<void> | void;
  push: (text: string, kind?: 'ok' | 'err' | 'warn', code?: string) => void;
};

const TILE_GLYPH: Record<ScenarioUnit['outcome'], string> = {
  ok: 'committed',
  rejected: 'refused',
  error: 'error',
};

/**
 * Scenario lab. Each scenario runs server-side with real threads against the
 * live ledger, then reports one tile per unit plus the invariant sweep. The
 * test suite runs the same scenario functions, so the demo cannot drift.
 */
export function RaceLab({ onChanged, push }: Props) {
  const [catalog, setCatalog] = useState<ScenarioInfo[]>([]);
  const [selected, setSelected] = useState<string>('hold-race');
  const [busy, setBusy] = useState(false);
  const [run, setRun] = useState<ScenarioRun | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [history, setHistory] = useState<{ id: string; title: string; passed: boolean; ms: number }[]>([]);

  useEffect(() => {
    let alive = true;
    api.scenarios()
      .then((r) => { if (alive) setCatalog(r.items); })
      .catch((e: ApiError) => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, []);

  const current = catalog.find((c) => c.id === selected) ?? catalog[0];
  const last = (id: string) => history.find((h) => h.id === id);

  async function exec(id?: string) {
    const target = id ?? selected;
    setBusy(true);
    setError(null);
    try {
      const result = await api.runScenario(target);
      setSelected(target);
      setRun(result);
      setHistory((h) => [
        { id: result.scenario, title: result.title, passed: result.passed, ms: result.duration_ms },
        ...h.filter((x) => x.id !== result.scenario),
      ].slice(0, 6));
      push(
        `${result.title}: ${result.passed ? 'all verdicts passed' : 'a verdict failed'}.`,
        result.passed ? 'ok' : 'err',
        `${result.counts.ok ?? 0} committed · ${result.counts.rejected ?? 0} refused · ${result.duration_ms} ms`,
      );
      await onChanged();
    } catch (e) {
      const err = e as ApiError;
      setError(`HTTP ${err.status} · ${err.message}`);
      push('Scenario failed to run.', 'err', `HTTP ${err.status} · ${err.message}`);
    } finally {
      setBusy(false);
    }
  }

  const inv = run?.invariants;
  const negative = inv?.negative_balances?.length ?? 0;

  return (
    <div className="view">
      <div className="card">
        <header>
          <h2>Scenario lab</h2>
          <span className="spacer" />
          <span className="pill">real threads · same code path as the API</span>
          <span className="pill">{catalog.length || 5} scenarios</span>
        </header>
        <p className="muted" style={{ marginTop: 0, maxWidth: 800 }}>
          One race proves one thing. Each scenario below runs real concurrent writers
          against the ledger, then sweeps the invariants that must hold whoever wins:
          entries sum to zero, no balance below zero, a linear audit chain, two legs per
          transfer, one charge per key. Pick one and run it.
        </p>

        <div className="scenarios">
          {catalog.map((s) => (
            <button
              key={s.id}
              className={`scenario ${s.id === selected ? 'sel' : ''}`}
              onClick={() => setSelected(s.id)}
              disabled={busy}
            >
              <div className="scenario-head">
                <b>{s.title}</b>
                <span className="pill tiny-pill">{s.units}</span>
              </div>
              <div className="scenario-blurb">{s.blurb}</div>
              <div className="scenario-why">{s.why}</div>
              {last(s.id) ? (
                <div className={`scenario-mark ${last(s.id)!.passed ? 'ok' : 'bad'}`}>
                  {last(s.id)!.passed ? 'passed' : 'failed'} · {last(s.id)!.ms} ms
                </div>
              ) : null}
            </button>
          ))}
        </div>

        <div className="actions" style={{ marginTop: 18 }}>
          <button className="btn primary" onClick={() => exec()} disabled={busy || !current}>
            {busy ? 'Running…' : `Run ${current ? current.title.toLowerCase() : 'scenario'}`}
          </button>
          {run ? (
            <span className={`pill ${run.passed ? 'pill-ok' : 'pill-bad'}`}>
              {run.passed ? 'all verdicts passed' : 'verdict failed'} · {run.duration_ms} ms ·{' '}
              {run.units_total} units
            </span>
          ) : null}
          {error ? <span className="pill pill-bad">{error}</span> : null}
        </div>
      </div>

      {run ? (
        <div className="card" style={{ marginTop: 16 }}>
          <header>
            <h2>{run.title}</h2>
            <span className="spacer" />
            <span className="ok-text"><b>{run.counts.ok ?? 0}</b> committed</span>
            <span className="rej-text"><b>{run.counts.rejected ?? 0}</b> refused</span>
            <span className={run.counts.error ? 'rej-text' : 'muted'}>
              <b>{run.counts.error ?? 0}</b> errored
            </span>
          </header>

          <div className="race-grid">
            {run.units.map((u) => (
              <div
                key={u.i}
                className={`tile-mini ${u.outcome === 'ok' ? 'ok' : u.outcome === 'rejected' ? 'rej' : 'err'}`}
                style={{ animationDelay: `${Math.min(u.i * 8, 400)}ms` }}
                title={`${u.label} · ${u.outcome}${u.ms !== null ? ` · ${u.ms} ms` : ''}${u.detail ? ` · ${u.detail}` : ''}`}
              >
                <span className="unit">unit {String(u.i + 1).padStart(2, '0')}</span>
                <span className="lane"><i style={{ width: u.outcome === 'ok' ? '100%' : '38%' }} /></span>
                <span className="stamp">{TILE_GLYPH[u.outcome]}</span>
              </div>
            ))}
          </div>
          <div className="race-legend">
            <span className="ok-text">+ committed</span>
            <span className="rej-text">× refused by the ledger</span>
            <span className="muted">! error</span>
            <span className="muted">one tile per unit, hover for its label and time</span>
          </div>

          <div className="verdicts">
            {run.verdicts.map((v) => (
              <div className={`verdict ${v.ok ? 'ok' : 'bad'}`} key={v.check}>
                <span className="vchip">{v.ok ? 'PASS' : 'FAIL'}</span>
                <div>
                  <div className="vcheck">{v.check}</div>
                  <div className="vdetail">{v.detail}</div>
                </div>
              </div>
            ))}
          </div>

          {inv ? (
            <div className="invariants">
              <div className="inv">
                <span className="inv-label">entries sum</span>
                <span className={`inv-value ${inv.entries_sum_minor === 0 ? 'ok-text' : 'rej-text'}`}>
                  {rupees(inv.entries_sum_minor)}
                </span>
              </div>
              <div className="inv">
                <span className="inv-label">negative balances</span>
                <span className={`inv-value ${negative === 0 ? 'ok-text' : 'rej-text'}`}>{negative}</span>
              </div>
              <div className="inv">
                <span className="inv-label">audit chain</span>
                <span className={`inv-value ${inv.audit_chain_valid ? 'ok-text' : 'rej-text'}`}>
                  {inv.audit_chain_valid ? 'linear' : 'broken'}
                </span>
              </div>
              <div className="inv">
                <span className="inv-label">transfers without 2 legs</span>
                <span className={`inv-value ${inv.transfers_without_two_legs === 0 ? 'ok-text' : 'rej-text'}`}>
                  {inv.transfers_without_two_legs}
                </span>
              </div>
              <div className="inv">
                <span className="inv-label">keys charged twice</span>
                <span className={`inv-value ${inv.duplicate_idempotency_keys === 0 ? 'ok-text' : 'rej-text'}`}>
                  {inv.duplicate_idempotency_keys}
                </span>
              </div>
              <div className="inv">
                <span className="inv-label">transfers by status</span>
                <span className="inv-value mono">
                  {Object.entries(inv.transfers_by_status).map(([k, v]) => `${k} ${v}`).join(' · ')}
                </span>
              </div>
            </div>
          ) : null}
        </div>
      ) : (
        <div className="card" style={{ marginTop: 16 }}>
          <div className="empty">Run a scenario to see every unit and every verdict.</div>
        </div>
      )}

      <div className="grid cols-3" style={{ marginTop: 16 }}>
        <div className="card">
          <h2>What this proves</h2>
          <p className="muted tiny" style={{ marginTop: 0, marginBottom: 0 }}>
            {run ? run.why : current ? current.why : 'Pick a scenario.'}
          </p>
        </div>
        <div className="card">
          <h2>How it runs</h2>
          <p className="muted tiny" style={{ marginTop: 0, marginBottom: 0 }}>
            The API starts one thread per unit, releases them together on a barrier, and
            each thread opens its own session. Expected refusals come back as ledger
            errors; anything else is counted as an error and fails a verdict.
          </p>
        </div>
        <div className="card">
          <h2>Interview line</h2>
          <p className="muted tiny" style={{ marginTop: 0, marginBottom: 0 }}>
            "{run ? run.interview_line : 'The schedule is random, the invariants are not.'}"
          </p>
        </div>
      </div>
    </div>
  );
}
