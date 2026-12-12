import React, { useCallback, useEffect, useState } from 'react';
import { api, ApiError, type AuditEvent } from '../api';
import { HashText, Stamp } from '../design/primitives';

type Props = {
  push: (text: string, kind?: 'ok' | 'err' | 'warn', code?: string) => void;
  onChanged: () => Promise<void> | void;
};

export function AuditView({ push, onChanged }: Props) {
  const [items, setItems] = useState<AuditEvent[]>([]);
  const [total, setTotal] = useState(0);
  const [valid, setValid] = useState(true);
  const [tamperedSeq, setTamperedSeq] = useState<number | null>(null);
  const [sweep, setSweep] = useState(0);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    const r = await api.audit(24);
    setItems(r.items);
    setTotal(r.total);
    setValid(r.chain_valid);
  }, []);

  useEffect(() => { load().catch(() => setItems([])); }, [load]);

  async function verify() {
    setBusy(true);
    try {
      const r = await api.verifyAudit();
      setValid(r.chain_valid);
      setSweep((s) => s + 1);
      push(r.chain_valid ? 'Chain recomputed: every hash matches its predecessor.'
        : 'Chain broken: a stored event no longer matches its hash.',
        r.chain_valid ? 'ok' : 'err', `${items.length} events checked`);
    } catch (e) {
      push('Verify failed.', 'err', String((e as ApiError).message));
    } finally { setBusy(false); }
  }

  async function tamper() {
    setBusy(true);
    try {
      const r = await api.tamper();
      setTamperedSeq(r.tampered_seq);
      setValid(r.chain_valid);
      setSweep((s) => s + 1);
      await load();
      await onChanged();
      push(`Row ${r.tampered_seq} rewritten in the database. The chain now fails.`, 'warn',
        'demo only - restart the app or re-seed to get a clean chain');
    } catch (e) {
      push('Tamper demo failed.', 'err', String((e as ApiError).message));
    } finally { setBusy(false); }
  }

  return (
    <div className="view">
      <div className="grid split">
        <div className="card">
          <header>
            <h2>Audit chain</h2>
            <span className="spacer" />
            <span className={`stamp-big ${valid ? '' : 'broken'}`} role="status">
              {valid ? 'chain valid' : 'chain broken'}
            </span>
            <span className="pill">{total} events</span>
          </header>

          <div className="actions" style={{ marginTop: 0, marginBottom: 14 }}>
            <button className="btn primary" onClick={verify} disabled={busy}>Verify chain</button>
            <button className="btn warn" onClick={tamper} disabled={busy}>Tamper one row (demo)</button>
          </div>

          <div className="chain">
            {items.map((e) => {
              const broken = !valid && tamperedSeq !== null && e.seq >= tamperedSeq;
              return (
                <div className={`block ${broken ? 'broken' : ''}`} key={e.seq}>
                  {sweep > 0 ? <span className="sweep" key={sweep} /> : null}
                  <div className="hd">
                    <span>#{e.seq}</span>
                    <span>{new Date(e.created_at).toLocaleTimeString()}</span>
                    <span className="spacer" />
                    {e.actor_role ? <Stamp tone="yellow" rotate={-1.5}>{e.actor_role}</Stamp> : null}
                    {e.auth_method && e.auth_method !== e.actor_role
                      ? <span className="id">{e.auth_method}</span> : null}
                  </div>
                  <div className="ev">{e.event_type}</div>
                  <div>prev <HashText value={e.prev_hash} /></div>
                  <div>hash <HashText value={e.hash} /></div>
                  <div className="id">
                    actor <span className="mono">{e.actor_id ? e.actor_id.slice(0, 10) : 'system'}</span>
                    {' · '}request <span className="mono">{e.request_id ?? '—'}</span>
                    {' · '}hash v{e.hash_version ?? 1}
                  </div>
                  <div className="pl">{e.payload}</div>
                </div>
              );
            })}
            {items.length === 0 ? <div className="empty">No audit events yet.</div> : null}
          </div>
        </div>

        <div className="card">
          <header><h2>How the chain works</h2></header>
          <p className="muted" style={{ marginTop: 0 }}>
            Every state change appends one row. Its hash is
            <span className="mono"> sha256(prev_hash | event_type | payload)</span>, so a row is
            bound to everything before it.
          </p>
          <div className="split-line" />
          <p className="muted tiny">
            Rewriting a single stored payload - what the demo button does with a plain SQL update -
            makes that row's hash wrong, and every later row's <span className="mono">prev_hash</span>
            wrong with it. Verification recomputes the whole chain and reports the first mismatch.
          </p>
          <div className="split-line" />
          <p className="muted tiny" style={{ marginBottom: 0 }}>
            This is the same idea a blockchain uses, without the currency: an append-only log whose
            history you can prove rather than trust. For a bank, "prove the ledger was not edited
            after the fact" is the requirement.
          </p>
        </div>
      </div>
    </div>
  );
}
