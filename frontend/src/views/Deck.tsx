import React, { useEffect, useState } from 'react';
import { api, rupees, shortId, type Account, type Entry, type Metrics, type Transfer } from '../api';
import { FlowCanvas } from '../components/FlowCanvas';
import { AnimatedMoney, Tile } from '../components/ui';

type Props = {
  accounts: Account[];
  metrics: Metrics | null;
  transfers: Transfer[];
  selectedId: string | null;
  onSelect: (id: string) => void;
};

export function Deck({ accounts, metrics, transfers, selectedId, onSelect }: Props) {
  const people = accounts.filter((a) => !a.is_system);
  const maxBalance = Math.max(1, ...people.map((a) => Math.abs(a.balance)));
  const nameOf = (id: string) => accounts.find((a) => a.id === id)?.name ?? shortId(id, 6);
  // money currently reserved per payer, for the yellow strip under the card
  const heldBy = (id: string) => transfers
    .filter((t) => t.status === 'held' && t.from_account_id === id)
    .reduce((sum, t) => sum + t.amount, 0);

  const [history, setHistory] = useState<Entry[]>([]);
  const [histLoading, setHistLoading] = useState(false);

  useEffect(() => {
    if (!selectedId) { setHistory([]); return; }
    let live = true;
    setHistLoading(true);
    api.history(selectedId, 8)
      .then((r) => { if (live) setHistory(r.items); })
      .catch(() => { if (live) setHistory([]); })
      .finally(() => { if (live) setHistLoading(false); });
    return () => { live = false; };
  }, [selectedId, transfers.length]);

  const selected = accounts.find((a) => a.id === selectedId) ?? null;
  const settled = metrics?.settled_volume_minor ?? 0;
  const held = metrics?.held_volume_minor ?? 0;
  const chainOk = metrics?.audit_chain_valid ?? true;

  return (
    <div className="view">
      <div className="grid cols-4">
        <div className="card tile">
          <span className="label">Settled volume</span>
          <AnimatedMoney minor={settled} tone="mint" format={rupees} />
          <span className="foot">posted + captured transfers</span>
        </div>
        <div className="card tile">
          <span className="label">Held (authorised)</span>
          <AnimatedMoney minor={held} tone="amber" format={rupees} />
          <span className="foot">reserved in HOLD clearing</span>
        </div>
        <div className="card tile">
          <span className="label">Transfers</span>
          <span className="value">{metrics?.transfers ?? 0}</span>
          <span className="foot">
            {Object.entries(metrics?.transfers_by_status ?? {})
              .map(([k, v]) => `${v} ${k}`).join(' · ') || 'no entries yet'}
          </span>
        </div>
        <div className="card tile">
          <span className="label">Ledger invariant</span>
          <span className={`value ${(metrics?.system_balance_minor ?? 0) === 0 ? 'mint' : 'red'}`}>
            {(metrics?.system_balance_minor ?? 0) === 0 ? 'balanced' : 'broken'}
          </span>
          <span className="foot">sum of all entries = {metrics?.system_balance_minor ?? 0}</span>
        </div>
      </div>

      <div className="grid split" style={{ marginTop: 16 }}>
        <div className="card">
          <header>
            <h2>Money in motion</h2>
            <span className="spacer" />
            <span className="pill"><span className="dot live" />live</span>
          </header>
          <FlowCanvas accounts={accounts} transfers={transfers} />
          <div className="flow-legend">
            <span><i style={{ background: 'var(--mint)' }} />posted</span>
            <span><i style={{ background: 'var(--orange)' }} />held</span>
            <span>each dot is one transfer</span>
          </div>
        </div>

        <div className="card">
          <header>
            <h2>Activity</h2>
            <span className="spacer" />
            <span className="pill">{transfers.length} recent</span>
          </header>
          <div className="stream scroll">
            {transfers.length === 0 ? <div className="empty">No transfers yet.</div> : null}
            {transfers.map((t) => (
              <div className="row" key={t.id}>
                <span className={`ic ${t.status === 'held' ? 'out' : ''}`}>
                  {t.status === 'held' ? 'H' : t.status === 'captured' ? 'C' : 'T'}
                </span>
                <div style={{ minWidth: 0 }}>
                  <div style={{ whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                    {t.description || `${nameOf(t.from_account_id)} to ${nameOf(t.to_account_id)}`}
                  </div>
                  <div className="meta">
                    {nameOf(t.from_account_id)} → {nameOf(t.to_account_id)} · {t.status}
                  </div>
                </div>
                <span className="amt">{rupees(t.amount)}</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="grid split" style={{ marginTop: 16 }}>
        <div className="card">
          <header>
            <h2>Accounts</h2>
            <span className="spacer" />
            <span className="pill">{accounts.length} total</span>
          </header>
          {accounts.map((a) => (
            <div
              key={a.id}
              className={`acct ${selectedId === a.id ? 'selected' : ''}`}
              onClick={() => onSelect(a.id)}
              role="button"
              tabIndex={0}
              onKeyDown={(e) => { if (e.key === 'Enter') onSelect(a.id); }}
            >
              <span className="tab">{a.is_system ? 'system' : a.currency}</span>
              <div className="avatar">{a.name.slice(0, 2).toUpperCase()}</div>
              <div className="who">
                <div className="name">{a.name}</div>
                <div className="sub">{a.is_system ? 'system' : 'user'} · {a.currency} · {shortId(a.id)}</div>
                <div className={`bar ${a.is_system ? 'amber' : ''}`}>
                  <i style={{ width: `${Math.min(100, (Math.abs(a.balance) / maxBalance) * 100)}%` }} />
                </div>
              </div>
              <div className={`bal ${a.balance < 0 ? 'neg' : ''}`}>{rupees(a.balance)}</div>
              {heldBy(a.id) > 0 ? (
                <div className="held-strip">held {rupees(heldBy(a.id))}</div>
              ) : null}
            </div>
          ))}
        </div>

        <div className="card">
          <header>
            <h2>{selected ? selected.name : 'Account detail'}</h2>
            <span className="spacer" />
            {selected ? (
              <a className="btn sm ghost" href={`/accounts/${selected.id}/statement?format=csv`}>statement.csv</a>
            ) : null}
          </header>
          {!selected ? (
            <div className="empty">Pick an account to see its entries and running balance.</div>
          ) : histLoading ? (
            <div className="empty">Loading entries…</div>
          ) : history.length === 0 ? (
            <div className="empty">No entries on this account yet.</div>
          ) : (
            <div className="stream">
              {history.map((e) => (
                <div className="row" key={e.entry_id}>
                  <span className={`ic ${e.direction === 'out' ? 'out' : ''}`}>{e.direction === 'out' ? '−' : '+'}</span>
                  <div style={{ minWidth: 0 }}>
                    <div>{e.description || `${e.direction} transfer`}</div>
                    <div className="meta">
                      {new Date(e.created_at).toLocaleTimeString()} · {e.status} · bal {rupees(e.running_balance)}
                    </div>
                  </div>
                  <span className={`amt ${e.direction}`}>{rupees(Math.abs(e.amount))}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
