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
  ok: ["Fine", "tag-green"],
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

export function Trust({ c }: { c: number }) {
  const days = c >= 1 ? 0 : Math.round(Math.log(c) / Math.log(0.5) * 7);
  const cls = c >= 0.7 ? "tag-green" : c >= 0.35 ? "tag-amber" : "tag-red";
  return (
    <span className={`tag ${cls}`} title={`Trust halves every 7 days without a physical count (${Math.round(c * 100)}%)`}>
      {days === 0 ? "Counted today" : `Counted ${days}d ago`}
    </span>
  );
}
