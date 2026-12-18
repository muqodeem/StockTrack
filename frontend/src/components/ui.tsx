import { ReactNode } from "react";

export function Mark() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
      <path d="M3 8.5h10M8 3.5v10" stroke="#fff" strokeWidth="2.4" strokeLinecap="round" />
    </svg>
  );
}

const STATUS: Record<string, [string, string]> = {
  stocked_out: ["Out of stock", "tag-red"],
  short: ["Running short", "tag-red"],
  expiring: ["Will expire", "tag-amber"],
  ok: ["Fine", "tag-quiet"],
  requested: ["Requested", "tag-blue"],
  reserved: ["Approved, reserved", "tag-blue"],
  dispatched: ["On the road", "tag-amber"],
  completed: ["Completed", "tag-green"],
  disputed: ["Disputed", "tag-red"],
  rejected: ["Rejected", "tag-grey"],
  cancelled: ["Cancelled", "tag-grey"],
};

export function Status({ s }: { s: string }) {
  const [label, cls] = STATUS[s] ?? [s, "tag-grey"];
  return <span className={`tag ${cls}`}>{label}</span>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function PageHead({ title, children, actions }: { title: string; children?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {children && <p className="muted">{children}</p>}
      </div>
      {actions && <div className="row">{actions}</div>}
    </div>
  );
}

const WORDS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"];
/** "Two", "Eleven" → numbers people read at a glance in a headline. */
export const spell = (n: number) => WORDS[n] ?? String(n);

export type Tone = "urgent" | "watch" | "calm" | "plain";

/**
 * Every page opens with its answer: one sentence that says what is going on, coloured by how much
 * it needs you, then one line of specifics. How the figures are worked out sits behind "How this works".
 */
export function Verdict({ tone, title, detail, how, actions }: {
  tone: Tone; title: ReactNode; detail?: ReactNode; how?: ReactNode; actions?: ReactNode;
}) {
  return (
    <header className={`verdict ${tone}`}>
      <div className="verdict-text">
        <h1>{title}</h1>
        {detail && <p className="verdict-detail">{detail}</p>}
        {how && (
          <details className="how">
            <summary>How this works</summary>
            <p>{how}</p>
          </details>
        )}
      </div>
      {actions && <div className="row verdict-actions">{actions}</div>}
    </header>
  );
}

/** A quieter section heading inside a page: what this block is, and optionally a short note. */
export function Section({ title, note, children }: { title: string; note?: ReactNode; children: ReactNode }) {
  return (
    <section className="section">
      <div className="section-head"><h2>{title}</h2>{note && <span className="small faint">{note}</span>}</div>
      {children}
    </section>
  );
}

/** Days of stock against the next delivery: does it last? */
export function Runway({ days, delivery }: { days: number | null; delivery: number | null }) {
  const span = Math.max(30, (delivery ?? 0) + 4);
  const d = days ?? 0;
  const lasts = delivery === null ? d >= 14 : d >= delivery;
  const w = Math.min(d / span, 1) * 100;
  return (
    <div className={`runway ${lasts ? "ok" : "short"}`} role="img"
      aria-label={`${days ?? 0} days of stock` + (delivery === null ? ", no delivery booked" : `, delivery in ${delivery} days`)}>
      <div className="runway-track">
        <div className="runway-fill" style={{ width: `${Math.max(w, d > 0 ? 2 : 0)}%` }} />
        {delivery !== null && <div className="runway-mark" style={{ left: `${Math.min(delivery / span, 1) * 100}%` }} title={`Delivery in ${delivery} days`} />}
      </div>
    </div>
  );
}

export function Trust({ c }: { c: number }) {
  const days = c >= 1 ? 0 : Math.round(Math.log(c) / Math.log(0.5) * 7);
  if (c >= 0.7) return <span className="small faint">{days === 0 ? "Counted today" : `Counted ${days}d ago`}</span>;
  const cls = c >= 0.35 ? "tag-amber" : "tag-red";
  return (
    <span className={`tag ${cls}`} title={`Trust halves every 7 days without a physical count (${Math.round(c * 100)}%)`}>
      {days === 0 ? "Counted today" : `Counted ${days}d ago`}
    </span>
  );
}
