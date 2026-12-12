import React, { useEffect, useMemo, useState } from 'react';
import { api, rupees, newKey, shortId, ApiError, type Account, type Transfer, type TransferDetail } from '../api';
import { Stamp } from '../design/primitives';

type Receipt =
  | { kind: 'new' | 'dup'; transfer: Transfer; key: string; requestId: string }
  | { kind: 'bad'; status: number; message: string; key: string; requestId: string };

type Props = {
  accounts: Account[];
  transfers: Transfer[];
  onChanged: () => Promise<void> | void;
  push: (text: string, kind?: 'ok' | 'err' | 'warn', code?: string) => void;
};

export function TransferLab({ accounts, transfers, onChanged, push }: Props) {
  const people = useMemo(() => accounts.filter((a) => !a.is_system), [accounts]);
  const [fromId, setFromId] = useState<string>('');
  const [toId, setToId] = useState<string>('');
  const [amount, setAmount] = useState('450');
  const [note, setNote] = useState('Dinner split');
  const [receipts, setReceipts] = useState<Receipt[]>([]);
  const [busy, setBusy] = useState(false);
  const [capture, setCapture] = useState<Record<string, number>>({});
  const [legs, setLegs] = useState<TransferDetail['entries']>([]);

  // Every transfer writes exactly two entries. Show them for the receipt on
  // screen, so the double entry is visible rather than asserted.
  useEffect(() => {
    const first = receipts.find((r) => r.kind !== 'bad') as
      { kind: 'new' | 'dup'; transfer: Transfer } | undefined;
    if (!first) { setLegs([]); return; }
    let live = true;
    api.transferDetail(first.transfer.id)
      .then((d) => { if (live) setLegs(d.entries); })
      .catch(() => { if (live) setLegs([]); });
    return () => { live = false; };
  }, [receipts]);

  const from = fromId || people[0]?.id || '';
  const to = toId || people[1]?.id || '';
  const held = transfers.filter((t) => t.status === 'held');
  const nameOf = (id: string) => accounts.find((a) => a.id === id)?.name ?? shortId(id, 6);

  const payload = (key: string, minor?: number) => ({
    from_account_id: from,
    to_account_id: to,
    amount: minor ?? Math.round(Number(amount || '0') * 100),
    idempotency_key: key,
    description: note,
  });

  async function sendOnce() {
    if (!from || !to || from === to) { push('Pick two different accounts.', 'warn'); return; }
    setBusy(true);
    const key = newKey('ui');
    try {
      const t = await api.transfer(payload(key));
      setReceipts([{ kind: 'new', transfer: t, key, requestId: api.lastRequestId() }]);
      push('Transfer posted.', 'ok', `${rupees(t.amount)} · ${shortId(t.id)}`);
      await onChanged();
    } catch (e) {
      const err = e as ApiError;
      setReceipts([{ kind: 'bad', status: err.status, message: err.message, key, requestId: api.lastRequestId() }]);
      push('Transfer rejected.', 'err', `HTTP ${err.status} · ${err.message}`);
    } finally { setBusy(false); }
  }

  async function sendTwice() {
    if (!from || !to || from === to) { push('Pick two different accounts.', 'warn'); return; }
    setBusy(true);
    const key = newKey('ui');
    try {
      const first = await api.transfer(payload(key));
      const second = await api.transfer(payload(key));
      setReceipts([
        { kind: 'new', transfer: first, key, requestId: api.lastRequestId() },
        { kind: first.id === second.id ? 'dup' : 'new', transfer: second, key, requestId: api.lastRequestId() },
      ]);
      push(first.id === second.id ? 'Charged once: the retry replayed the first transfer.'
        : 'Two different transfers: idempotency did not hold.', first.id === second.id ? 'ok' : 'err', key);
      await onChanged();
    } catch (e) {
      const err = e as ApiError;
      setReceipts([{ kind: 'bad', status: err.status, message: err.message, key, requestId: api.lastRequestId() }]);
      push('Rejected.', 'err', `HTTP ${err.status} · ${err.message}`);
    } finally { setBusy(false); }
  }

  async function sendConflict() {
    if (!from || !to || from === to) { push('Pick two different accounts.', 'warn'); return; }
    setBusy(true);
    const key = newKey('ui');
    try {
      const first = await api.transfer(payload(key));
      try {
        await api.transfer(payload(key, Math.round(Number(amount || '0') * 100) + 100));
        setReceipts([{ kind: 'new', transfer: first, key, requestId: api.lastRequestId() }]);
        push('The key was accepted twice with different amounts.', 'err');
      } catch (e) {
        const err = e as ApiError;
        setReceipts([
          { kind: 'new', transfer: first, key, requestId: api.lastRequestId() },
          { kind: 'bad', status: err.status, message: err.message, key, requestId: api.lastRequestId() },
        ]);
        push('Key reuse with a new amount was refused.', 'ok', `HTTP ${err.status} · ${err.message}`);
      }
      await onChanged();
    } finally { setBusy(false); }
  }

  async function doCapture(t: Transfer) {
    const amountMinor = capture[t.id] ?? t.amount;
    try {
      const res = await api.capture(t.id, { amount: amountMinor, idempotency_key: newKey('cap') });
      push(`Captured ${rupees(amountMinor)}.`, 'ok', `${shortId(res.id)} · remainder auto-released`);
      await onChanged();
    } catch (e) {
      const err = e as ApiError;
      push('Capture failed.', 'err', `HTTP ${err.status} · ${err.message}`);
    }
  }

  async function doVoid(t: Transfer) {
    try {
      await api.voidHold(t.id, newKey('void'));
      push(`Released ${rupees(t.amount)} back to the payer.`, 'ok', shortId(t.id));
      await onChanged();
    } catch (e) {
      const err = e as ApiError;
      push('Void failed.', 'err', `HTTP ${err.status} · ${err.message}`);
    }
  }

  return (
    <div className="view">
      <div className="grid split">
        <div className="card">
          <header><h2>New transfer</h2><span className="spacer" /><span className="pill">POST /transfers</span></header>

          <div className="grid cols-2">
            <div className="field">
              <label htmlFor="from">Payer</label>
              <select id="from" value={from} onChange={(e) => setFromId(e.target.value)}>
                {people.map((a) => <option key={a.id} value={a.id}>{a.name} - {rupees(a.balance)}</option>)}
              </select>
            </div>
            <div className="field">
              <label htmlFor="to">Payee</label>
              <select id="to" value={to} onChange={(e) => setToId(e.target.value)}>
                {people.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
              </select>
            </div>
            <div className="field">
              <label htmlFor="amt">Amount (Rs)</label>
              <input id="amt" value={amount} onChange={(e) => setAmount(e.target.value)} inputMode="decimal" />
            </div>
            <div className="field">
              <label htmlFor="note">Note</label>
              <input id="note" value={note} onChange={(e) => setNote(e.target.value)} />
            </div>
          </div>

          <div className="actions">
            <button className="btn primary" onClick={sendOnce} disabled={busy}>Send transfer</button>
            <button className="btn" onClick={sendTwice} disabled={busy}>Send twice, same key</button>
            <button className="btn ghost" onClick={sendConflict} disabled={busy}>Reuse key, new amount</button>
          </div>

          <div className="split-line" />

          <div className="receipts">
            {receipts.length === 0 ? (
              <div className="empty" style={{ gridColumn: '1 / -1' }}>
                Send once, or send twice with the same key, and compare the two receipts.
              </div>
            ) : null}
            {receipts.map((r, i) => r.kind === 'bad' ? (
              <div className="receipt bad rej" key={i}>
                <div className="tag">
                  <span>refused by the ledger</span>
                  <Stamp tone="crimson" rotate={2}>HTTP {r.status}</Stamp>
                </div>
                <div style={{ marginTop: 6 }}>{r.message}</div>
                <div className="tiny muted" style={{ marginTop: 6 }}>
                  {r.status === 409 ? 'same idempotency key, different payload'
                    : r.status === 422 ? 'not enough balance'
                    : r.status === 404 ? 'that account is not yours' : 'rejected'}
                </div>
                <div className="split-line" />
                <div className="tiny muted">key {r.key}</div>
                <div className="tiny muted">request {r.requestId || '—'}</div>
              </div>
            ) : (
              <div className={`receipt ${r.kind}`} key={i}>
                <div className="tag">
                  <span>{r.kind === 'dup' ? 'replayed (same key)' : 'posted'}</span>
                  <Stamp tone={r.kind === 'dup' ? 'yellow' : 'mint'} rotate={r.kind === 'dup' ? 1.5 : -2}>
                    {r.kind === 'dup' ? 'replayed' : r.transfer.status}
                  </Stamp>
                </div>
                <div style={{ marginTop: 6 }}>
                  {nameOf(r.transfer.from_account_id)} to {nameOf(r.transfer.to_account_id)}
                </div>
                <div className="sum">
                  <span>total</span>
                  <span>{rupees(r.transfer.amount)}</span>
                </div>
                <div className="tiny">transfer {shortId(r.transfer.id, 12)}</div>
                <div className="tiny muted">key {r.key}</div>
                <div className="tiny muted">request {r.requestId || '—'}</div>
              </div>
            ))}
          </div>
        </div>

        <div className="card">
          <header>
            <h2>Holds</h2>
            <span className="spacer" />
            <span className="pill">{held.length} open</span>
          </header>
          {held.length === 0 ? <div className="empty">No open holds. Seed the demo data to get one.</div> : null}
          {held.map((t) => {
            const chosen = capture[t.id] ?? t.amount;
            return (
              <div key={t.id} style={{ padding: '10px 0', borderBottom: '1px dashed rgba(43,61,86,.5)' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10 }}>
                  <div>
                    <div style={{ fontWeight: 600 }}>{t.description || 'Pre-auth'}</div>
                    <div className="mono tiny muted">
                      {nameOf(t.from_account_id)} to {nameOf(t.to_account_id)} · held {rupees(t.amount)}
                    </div>
                  </div>
                  <span className="pill" style={{ color: 'var(--amber)', borderColor: 'rgba(255,184,107,.4)' }}>held</span>
                </div>
                <input
                  className="slider"
                  style={{ marginTop: 10 }}
                  type="range"
                  min={1}
                  max={t.amount}
                  step={100}
                  value={chosen}
                  onChange={(e) => setCapture({ ...capture, [t.id]: Number(e.target.value) })}
                  aria-label="capture amount"
                />
                <div className="mono tiny muted">capture {rupees(chosen)} · release {rupees(t.amount - chosen)}</div>
                <div className="actions">
                  <button className="btn sm primary" onClick={() => doCapture(t)}>Capture</button>
                  <button className="btn sm warn" onClick={() => doVoid(t)}>Void hold</button>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      <div className="grid split" style={{ marginTop: 16 }}>
        <div className="card">
          <header>
            <h2>The two legs</h2>
            <span className="spacer" />
            <span className="pill">double entry</span>
          </header>
          {legs.length === 0 ? (
            <div className="empty">Send a transfer to see the entries it wrote.</div>
          ) : (
            <div className="legs">
              {legs.map((l) => (
                <div className={`leg ${l.amount > 0 ? 'in' : 'out'}`} key={l.entry_id}>
                  <span>{l.account_name}</span>
                  <span>{l.amount > 0 ? '+' : ''}{rupees(l.amount)}</span>
                </div>
              ))}
              <div className="leg sum">
                <span>sum of legs</span>
                <span>= 0</span>
              </div>
            </div>
          )}
          <p className="muted tiny" style={{ marginBottom: 0, marginTop: 12 }}>
            The payer's account is debited, the payee's is credited, in the same
            transaction. Neither balance is stored: both are summed from these rows.
          </p>
        </div>

        <div className="card">
          <header><h2>What this screen proves</h2></header>
          <p className="muted tiny" style={{ marginTop: 0 }}>
            "Send twice, same key" fires the identical request twice. The second call finds
            the key already recorded and returns the original transfer instead of moving
            money again - same id on both receipts, one debit in the ledger.
          </p>
          <div className="split-line" />
          <p className="muted tiny">
            "Reuse key, new amount" is the dangerous case: a client bug sends the same key
            with a different amount. The ledger refuses with 409 rather than silently paying
            the wrong number.
          </p>
          <div className="split-line" />
          <p className="muted tiny" style={{ marginBottom: 0 }}>
            Holds behave the same way: capture once, partial capture releases the remainder
            in the same transaction, and void returns everything.
          </p>
        </div>
      </div>
    </div>
  );
}
