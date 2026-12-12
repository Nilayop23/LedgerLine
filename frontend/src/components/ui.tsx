import React, { useCallback, useEffect, useRef, useState } from 'react';

/* -------------------------------------------------------------- count up */

export function useCountUp(value: number, ms = 650): number {
  const [shown, setShown] = useState(value);
  const from = useRef(value);
  const raf = useRef<number | null>(null);

  useEffect(() => {
    const start = performance.now();
    const origin = from.current;
    const delta = value - origin;
    if (delta === 0) { setShown(value); return; }
    const step = (now: number) => {
      const t = Math.min(1, (now - start) / ms);
      const eased = 1 - Math.pow(1 - t, 3);
      setShown(origin + delta * eased);
      if (t < 1) raf.current = requestAnimationFrame(step);
      else from.current = value;
    };
    raf.current = requestAnimationFrame(step);
    return () => { if (raf.current) cancelAnimationFrame(raf.current); from.current = value; };
  }, [value, ms]);

  return shown;
}

/* ----------------------------------------------------------------- tiles */

export function Tile(props: {
  label: string; value: string; foot?: string; tone?: 'mint' | 'amber' | 'red';
}) {
  return (
    <div className="card tile">
      <span className="label">{props.label}</span>
      <span className={`value ${props.tone ?? ''}`}>{props.value}</span>
      {props.foot ? <span className="foot">{props.foot}</span> : null}
    </div>
  );
}

export function AnimatedMoney(props: { minor: number; tone?: 'mint' | 'amber' | 'red'; format: (n: number) => string }) {
  const shown = useCountUp(props.minor);
  return <span className={`value ${props.tone ?? ''}`}>{props.format(Math.round(shown))}</span>;
}

/* ---------------------------------------------------------------- toasts */

export type Toast = { id: number; text: string; code?: string; kind?: 'ok' | 'err' | 'warn' };

export function useToasts() {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const push = useCallback((text: string, kind: Toast['kind'] = 'ok', code?: string) => {
    const id = Date.now() + Math.random();
    setToasts((t) => [...t, { id, text, kind, code }].slice(-4));
    window.setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 5200);
  }, []);
  return { toasts, push };
}

export function Toasts({ toasts }: { toasts: Toast[] }) {
  return (
    <div className="toasts" aria-live="polite">
      {toasts.map((t) => (
        <div key={t.id} className={`toast ${t.kind === 'err' ? 'err' : t.kind === 'warn' ? 'warn' : ''}`}>
          <div>{t.text}</div>
          {t.code ? <div className="code">{t.code}</div> : null}
        </div>
      ))}
    </div>
  );
}

/* ----------------------------------------------------------------- icons */

const s = { fill: 'none', stroke: 'currentColor', strokeWidth: 1.7, strokeLinecap: 'round' as const, strokeLinejoin: 'round' as const };

export const icons = {
  deck: (
    <svg viewBox="0 0 24 24" {...s}><rect x="3" y="3" width="7" height="7" rx="1.6" /><rect x="14" y="3" width="7" height="7" rx="1.6" /><rect x="3" y="14" width="7" height="7" rx="1.6" /><rect x="14" y="14" width="7" height="7" rx="1.6" /></svg>
  ),
  lab: (
    <svg viewBox="0 0 24 24" {...s}><path d="M4 7h13" /><path d="m14 4 3 3-3 3" /><path d="M20 17H7" /><path d="m10 14-3 3 3 3" /></svg>
  ),
  race: (
    <svg viewBox="0 0 24 24" {...s}><path d="M13 2 4.5 13.5H11l-1 8.5 8.5-11.5H12l1-8.5Z" /></svg>
  ),
  audit: (
    <svg viewBox="0 0 24 24" {...s}><rect x="4" y="10.5" width="6" height="6" rx="1.4" /><rect x="14" y="10.5" width="6" height="6" rx="1.4" /><path d="M10 13.5h4" /><path d="M7 10.5V7a2 2 0 0 1 2-2h6a2 2 0 0 1 2 2v3.5" /></svg>
  ),
};
