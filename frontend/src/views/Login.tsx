import React, { useState } from 'react';
import { api, ApiError } from '../api';
import { Button, Field, Stamp } from '../design/primitives';
import { setSession } from '../auth';
import './login.css';

/* The login screen is a ledger book cover with a punch-in card clipped to it. */
export function Login(props: { onDone: () => void; notice?: string }) {
  const [email, setEmail] = useState('admin@ledgerline.local');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const tokens = await api.login(email.trim(), password);
      setSession(tokens);
      props.onDone();
    } catch (err) {
      const apiErr = err as ApiError;
      setError(apiErr.status === 423
        ? 'Locked after too many attempts. Wait fifteen minutes.'
        : apiErr.status === 401 ? 'Wrong email or password.' : apiErr.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-page">
      <div className="login-cover">
        <div className="login-spine" aria-hidden="true" />
        <div className="login-cover-text">
          <p className="login-kicker">double-entry ledger · since day one</p>
          <h1>Ledgerline</h1>
          <p className="login-tagline">
            Every balance on the next page is summed from entries. Nothing is
            stored twice, so nothing can disagree.
          </p>
          <div className="login-stamps" aria-hidden="true">
            <Stamp tone="yellow" rotate={-3}>double entry</Stamp>
            <Stamp tone="ink" rotate={2}>hash chained</Stamp>
          </div>
        </div>

        <form className="login-card" onSubmit={submit} aria-label="Sign in">
          <h2>Punch in</h2>
          {props.notice ? <p className="login-notice">{props.notice}</p> : null}
          <Field label="Email" id="email">
            <input id="email" name="email" type="email" autoComplete="username"
              value={email} onChange={(e) => setEmail(e.target.value)} required />
          </Field>
          <Field label="Password" id="password">
            <input id="password" name="password" type="password" autoComplete="current-password"
              value={password} onChange={(e) => setPassword(e.target.value)} required />
          </Field>
          {error ? <p className="login-error" role="alert">{error}</p> : null}
          <Button type="submit" full disabled={busy}>
            {busy ? 'Checking the book…' : 'Punch in'}
          </Button>
          <p className="login-help">
            Demo book: admin@ledgerline.local, customer@ledgerline.local,
            auditor@ledgerline.local. The password is whatever DEMO_PASSWORD is
            set to on the server.
          </p>
        </form>
      </div>
    </div>
  );
}
