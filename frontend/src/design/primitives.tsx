import React from 'react';
import './primitives.css';

/* Base components for the ledger-paper system. Colours and spacing come from
   tokens.css; nothing here writes a hex value. */

export function Button(props: {
  children: React.ReactNode;
  onClick?: () => void;
  variant?: 'primary' | 'secondary' | 'danger' | 'quiet';
  size?: 'sm' | 'md';
  type?: 'button' | 'submit';
  disabled?: boolean;
  title?: string;
  testId?: string;
  full?: boolean;
}) {
  const cls = ['ll-btn', props.variant ?? 'primary', props.size ?? 'md', props.full ? 'full' : ''].join(' ');
  return (
    <button
      type={props.type ?? 'button'}
      className={cls}
      onClick={props.onClick}
      disabled={props.disabled}
      title={props.title}
      data-testid={props.testId}
    >
      {props.children}
    </button>
  );
}

export function Panel(props: {
  children: React.ReactNode;
  tone?: 'paper' | 'white' | 'ink' | 'yellow';
  className?: string;
  label?: string;
}) {
  return (
    <section className={`ll-panel ${props.tone ?? 'white'} ${props.className ?? ''}`}>
      {props.label ? <h2 className="ll-panel-label">{props.label}</h2> : null}
      {props.children}
    </section>
  );
}

/** A rubber-stamp badge. Slightly rotated, uppercase mono, never colour alone. */
export function Stamp(props: {
  children: React.ReactNode;
  tone?: 'mint' | 'crimson' | 'yellow' | 'ink' | 'orange';
  rotate?: number;
}) {
  return (
    <span
      className={`ll-stamp ${props.tone ?? 'ink'}`}
      style={{ transform: `rotate(${props.rotate ?? -2}deg)` }}
    >
      {props.children}
    </span>
  );
}

export function Field(props: {
  label: string;
  hint?: string;
  children: React.ReactNode;
  id?: string;
}) {
  return (
    <label className="ll-field" htmlFor={props.id}>
      <span className="ll-field-label">{props.label}</span>
      {props.children}
      {props.hint ? <span className="ll-field-hint">{props.hint}</span> : null}
    </label>
  );
}

/** Hashes and ids: first 8 and last 4, mono, with the full value in the title. */
export function HashText(props: { value: string; head?: number; tail?: number }) {
  const { value, head = 8, tail = 4 } = props;
  const short = value.length > head + tail + 1
    ? `${value.slice(0, head)}…${value.slice(-tail)}`
    : value;
  return <span className="ll-hash mono" title={value}>{short}</span>;
}

/** Tally marks for counters: groups of five, the fifth struck through. */
export function Tally(props: { count: number; max?: number }) {
  const groups = Math.floor(props.count / 5);
  const rest = props.count % 5;
  const marks = [];
  for (let g = 0; g < groups; g += 1) marks.push('five');
  for (let r = 0; r < rest; r += 1) marks.push('one');
  return (
    <span className="ll-tally" aria-label={`${props.count}`}>
      {marks.map((kind, i) => <span key={i} className={`mark ${kind}`} />)}
    </span>
  );
}

export function Money(props: { minor: number; format: (n: number) => string; tone?: 'credit' | 'debit' | 'plain'; signed?: boolean }) {
  const tone = props.tone ?? (props.minor > 0 ? 'credit' : props.minor < 0 ? 'debit' : 'plain');
  const sign = props.signed ? (props.minor > 0 ? '+' : props.minor < 0 ? '−' : '') : '';
  return <span className={`ll-money mono ${tone}`}>{sign}{props.format(Math.abs(props.minor))}</span>;
}

export function StatusStamp(props: { status: string }) {
  const map: Record<string, { tone: 'mint' | 'crimson' | 'yellow' | 'ink' | 'orange'; label: string }> = {
    posted: { tone: 'ink', label: 'POSTED' },
    held: { tone: 'yellow', label: 'HELD' },
    captured: { tone: 'ink', label: 'CAPTURED' },
    released: { tone: 'mint', label: 'RELEASED' },
    voided: { tone: 'ink', label: 'VOIDED' },
    expired: { tone: 'orange', label: 'EXPIRED' },
    reversed: { tone: 'crimson', label: 'REVERSED' },
  };
  const hit = map[props.status] ?? { tone: 'ink' as const, label: props.status.toUpperCase() };
  return <Stamp tone={hit.tone}>{hit.label}</Stamp>;
}
