import type React from 'react';
import { rs, tone } from './api';

export type DeltaLeg = { label: React.ReactNode; delta: number | null };

/** 2-minute premium change in rupees, seller view: a fall in premium is positive, a rise is the early warning. */
export function DeltaStrip({ total, legs, extra, warmup }: { total: number | null | undefined; legs: DeltaLeg[]; extra?: React.ReactNode; warmup?: string }) {
  const known = total != null;
  const adverse = known && total! < 0;
  return <section className={'panel ck-delta' + (adverse ? ' adverse' : '')} aria-label="2-minute premium change">
    <div className="ck-delta-hero">
      <span className="lbl">2m Δ (₹) · combined premium</span>
      <strong className={'num ' + (known ? tone(total) : 'muted')}>{known ? rs(total, true) : '—'}</strong>
      <span className="lbl">{!known ? (warmup || 'Needs 2 minutes of quotes') : adverse ? 'Premium rising against the short' : 'Premium decaying in your favour'}</span>
    </div>
    <div className="ck-delta-legs">
      {legs.map((l, i) => <div key={i}><span className="lbl">{l.label}</span><span className={'num ' + (l.delta == null ? 'muted' : tone(l.delta))}>{l.delta == null ? '—' : rs(l.delta, true)}</span></div>)}
      {extra}
    </div>
  </section>;
}
