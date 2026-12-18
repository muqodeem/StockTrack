import { useState } from "react";
import { api, naira, plural, Proposal } from "../api";
import { useSession } from "../session";

const ACTION: Record<Proposal["kind"], [string, string]> = {
  transfer: ["Approve and reserve", "Not now"],
  escalate: ["Send order to the medical store", "Not now"],
  recount: ["Ask them to recount", "Dismiss"],
  expiry_alert: ["Keep offering it", "Dismiss"],
};

const KIND_LABEL: Record<Proposal["kind"], string> = {
  transfer: "Transfer",
  escalate: "Order",
  recount: "Recount",
  expiry_alert: "Expiry",
};

export default function Docket({ p, onMatch }: { p: Proposal; onMatch?: (p: Proposal) => void }) {
  const { changed, toast } = useSession();
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<null | "approved" | "dismissed">(null);
  const [open, setOpen] = useState(false);
  const [yes, no] = ACTION[p.kind];

  const act = async (action: "approve" | "dismiss") => {
    setBusy(true);
    try {
      const r = await api.post(`/api/proposals/${p.id}/${action}`);
      setDone(action === "approve" ? "approved" : "dismissed");
      if (action === "approve" && p.kind === "transfer") {
        toast(`Reserved ${plural(p.plan.covered, p.unit)}. The rider can collect it now.` + (r.transfers?.length > 1 ? ` (${r.transfers.length} transfers)` : ""));
      } else if (action === "approve" && p.kind === "escalate") {
        toast(`Order for ${plural(p.plan.total, p.unit)} sent to the Central Medical Store.`);
      } else {
        toast(action === "approve" ? "Done." : "Dismissed. StockTrack will raise it again if it gets worse.");
      }
      setTimeout(changed, 900);
    } catch (e: any) {
      toast(e.message, "bad");
    } finally {
      setBusy(false);
    }
  };

  const legs: any[] = p.plan?.legs ?? [];
  const ruledOut = p.evidence?.ruled_out?.length ?? 0;

  return (
    <article className={`docket u${p.urgency} ${done ? "done" : ""}`} aria-label={p.title}>
      <div className="docket-body">
        <div className="docket-top">
          <span className="docket-no">{KIND_LABEL[p.kind]} for {p.facility}</span>
          {p.urgency === 1 && <span className="tag tag-red">Act today</span>}
          {p.urgency === 2 && <span className="tag tag-amber">This week</span>}
        </div>
        <h3>{p.title}</h3>
        <p className="why">{p.rationale}</p>
        {(legs.length > 0 || p.kind === "escalate") && (
          <button className="quiet plan-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? "Hide the plan" : p.kind === "escalate" ? `See the ${p.plan?.lines?.length ?? ""} stores in this order` : `See the plan: ${legs.map((l) => `${l.qty} from ${l.donor_name}`).join(", ")}`}
          </button>
        )}
        {open && legs.length > 0 && (
          <div className="legs">
            {legs.map((l) => (
              <div className="leg" key={l.donor_id}>
                <b>From {l.donor_name}</b>
                <span className="qty">{l.qty}</span>
                <ul>
                  {l.why.map((w: string) => <li key={w}>{w}</li>)}
                </ul>
              </div>
            ))}
          </div>
        )}
        {open && p.kind === "escalate" && p.plan?.lines && (
          <div className="legs">
            {p.plan.lines.map((l: any) => (
              <div className="leg" key={l.facility_id}>
                <b>{l.facility_name}</b>
                <span className="qty">{l.qty}</span>
              </div>
            ))}
          </div>
        )}
        {p.kind === "expiry_alert" && p.evidence?.position && (
          <p className="small faint">
            Worth {naira(p.evidence.position.at_risk_value)} at cost. First batch expires{" "}
            {p.evidence.position.batches[0]?.expiry}.
          </p>
        )}
      </div>
      <div className="tear" aria-hidden="true" />
      <div className="docket-foot">
        {done ? (
          <span className={`stamp ${done === "dismissed" ? "bad" : ""}`}>{done === "approved" ? "Approved" : "Dismissed"}</span>
        ) : (
          <div className="row">
            <button className="primary" disabled={busy} onClick={() => act("approve")}>{yes}</button>
            <button className="quiet" disabled={busy} onClick={() => act("dismiss")}>{no}</button>
          </div>
        )}
        {onMatch && (p.kind === "transfer" || p.kind === "escalate") && (
          <button className="quiet" onClick={() => onMatch(p)}>
            {ruledOut ? `Why not the other ${ruledOut}?` : "See every facility"}
          </button>
        )}
      </div>
    </article>
  );
}
