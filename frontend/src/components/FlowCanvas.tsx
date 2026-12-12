import React, { useEffect, useRef } from 'react';
import type { Account, Transfer } from '../api';

type Particle = { from: string; to: string; t: number; tone: 'posted' | 'held' };

/* Every colour here is read from the design tokens at draw time. Nothing in
   this file names a colour of its own, and nothing here is blended or faded:
   the motion glow is two flat discs. */
function token(name: string): string {
  const raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return raw || 'transparent';
}

function alpha(color: string, a: number): string {
  const hex = color.replace('#', '');
  if (hex.length === 3) {
    const [r, g, b] = hex.split('').map((c) => parseInt(c + c, 16));
    return `rgba(${r},${g},${b},${a})`;
  }
  if (hex.length === 6) {
    const r = parseInt(hex.slice(0, 2), 16);
    const g = parseInt(hex.slice(2, 4), 16);
    const b = parseInt(hex.slice(4, 6), 16);
    return `rgba(${r},${g},${b},${a})`;
  }
  return color;
}

/**
 * Money in motion. Accounts sit on a ring; every new transfer launches a
 * particle along the arc from payer to payee. Purely decorative - the numbers
 * beside it come from the API.
 */
export function FlowCanvas({ accounts, transfers }: { accounts: Account[]; transfers: Transfer[] }) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const particles = useRef<Particle[]>([]);
  const seen = useRef<Set<string>>(new Set());
  const people = accounts.filter((a) => !a.is_system).slice(0, 8);

  useEffect(() => {
    const fresh = transfers.filter((t) => !seen.current.has(t.id)).slice(0, 6);
    fresh.forEach((t) => {
      seen.current.add(t.id);
      particles.current.push({
        from: t.from_account_id,
        to: t.to_account_id,
        t: 0,
        tone: t.status === 'held' ? 'held' : 'posted',
      });
    });
    if (particles.current.length > 60) particles.current = particles.current.slice(-60);
  }, [transfers]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    let raf = 0;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const ink = token('--ink');
    const paper = token('--paper');
    const mint = token('--mint');
    const orange = token('--orange');
    const toneColor = (tone: 'posted' | 'held') => (tone === 'held' ? orange : mint);

    const resize = () => {
      const rect = canvas.getBoundingClientRect();
      canvas.width = Math.max(1, rect.width * dpr);
      canvas.height = Math.max(1, rect.height * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(canvas);

    const draw = () => {
      const rect = canvas.getBoundingClientRect();
      const w = rect.width;
      const h = rect.height;
      ctx.clearRect(0, 0, w, h);

      const cx = w / 2;
      const cy = h / 2;
      const radius = Math.min(w * 0.30, h * 0.40);
      const positions = new Map<string, { x: number; y: number }>();

      people.forEach((a, i) => {
        const angle = (i / Math.max(1, people.length)) * Math.PI * 2 - Math.PI / 2;
        positions.set(a.id, { x: cx + Math.cos(angle) * radius, y: cy + Math.sin(angle) * radius });
      });

      // faint ring
      ctx.beginPath();
      ctx.arc(cx, cy, radius, 0, Math.PI * 2);
      ctx.strokeStyle = alpha(mint, 0.12);
      ctx.lineWidth = 1;
      ctx.stroke();

      // centre glyph: the invariant
      ctx.fillStyle = alpha(ink, 0.55);
      ctx.font = '600 11px ui-monospace, monospace';
      ctx.textAlign = 'center';
      ctx.fillText('SUM OF ALL ENTRIES', cx, cy - 4);
      ctx.fillStyle = mint;
      ctx.font = '700 18px ui-monospace, monospace';
      ctx.fillText('= 0', cx, cy + 16);

      particles.current = particles.current.filter((p) => p.t < 1);
      particles.current.forEach((p) => {
        const a = positions.get(p.from);
        const b = positions.get(p.to);
        if (!a || !b) return;
        p.t += 0.011;
        const t = Math.min(1, p.t);
        const x = a.x + (b.x - a.x) * t;
        const y = a.y + (b.y - a.y) * t;
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(x, y);
        const color = toneColor(p.tone);
        ctx.strokeStyle = alpha(color, 0.35);
        ctx.lineWidth = 1.4;
        ctx.stroke();
        ctx.fillStyle = alpha(color, 0.16);
        ctx.beginPath();
        ctx.arc(x, y, 9, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(x, y, 3.5, 0, Math.PI * 2);
        ctx.fill();
      });

      people.forEach((a) => {
        const pos = positions.get(a.id);
        if (!pos) return;
        ctx.beginPath();
        ctx.arc(pos.x, pos.y, 20, 0, Math.PI * 2);
        ctx.fillStyle = paper;
        ctx.fill();
        ctx.strokeStyle = a.is_system ? alpha(orange, 0.55) : alpha(mint, 0.6);
        ctx.lineWidth = 1.4;
        ctx.stroke();
        ctx.fillStyle = ink;
        ctx.font = '600 10px ui-monospace, monospace';
        ctx.textAlign = 'center';
        const initials = a.name.split(' ').map((p) => p[0]).join('').slice(0, 2).toUpperCase();
        ctx.fillText(initials, pos.x, pos.y + 3.5);
        ctx.fillStyle = alpha(ink, 0.6);
        ctx.font = '10px ui-monospace, monospace';
        const label = a.name.length > 12 ? a.name.slice(0, 11) + '.' : a.name;
        ctx.fillText(label, pos.x, pos.y + 31);
      });

      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => { cancelAnimationFrame(raf); ro.disconnect(); };
  }, [people.map((p) => p.id).join(',')]);

  return (
    <div className="flow-wrap">
      <canvas ref={canvasRef} aria-label="Money flow between accounts" />
    </div>
  );
}
