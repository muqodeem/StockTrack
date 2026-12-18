import { useData } from "../session";
import { PageHead } from "../components/ui";

interface Verify { events: number; postings: number; network_total: number; unbalanced_events: number; negative_balances: number; ok: boolean }
interface Entry { at: string; actor: string; action: string; detail: string }

export default function Audit() {
  const { data: v } = useData<Verify>("/api/ledger/verify");
  const { data: log, error } = useData<Entry[]>("/api/audit");
  return (
    <>
      <PageHead title="Audit">
        Every movement of stock is a pair of entries that cancel out, so the whole network always sums to zero. This page checks that live, and lists who did what.
      </PageHead>
      {v && (
        <div className="panel" style={{ marginBottom: 20 }}>
          <div className="panel-head">
            <h3>{v.ok ? "The ledger balances" : "The ledger does not balance"}</h3>
            <span className={`tag ${v.ok ? "tag-green" : "tag-red"}`}>{v.ok ? "Verified just now" : "Investigate"}</span>
          </div>
          <div className="figures" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))" }}>
            <div className="figure"><b>{v.events.toLocaleString()}</b><span>entries recorded</span></div>
            <div className="figure"><b>{v.postings.toLocaleString()}</b><span>stock movements</span></div>
            <div className="figure"><b>{v.network_total}</b><span>sum across the whole network</span></div>
            <div className="figure"><b>{v.unbalanced_events}</b><span>entries that don't balance</span></div>
            <div className="figure"><b>{v.negative_balances}</b><span>negative shelf balances</span></div>
          </div>
        </div>
      )}
      <div className="panel table-wrap">
        <div className="panel-head"><h3>Who did what</h3><span className="faint small">Newest first</span></div>
        {error && <p className="error">{error}</p>}
        <table>
          <thead><tr><th>When (UTC)</th><th>Who</th><th>Action</th><th>Detail</th></tr></thead>
          <tbody>
            {log?.map((e, i) => (
              <tr key={i}>
                <td className="num small">{e.at.replace("T", " ").slice(0, 16)}</td>
                <td className="small">{e.actor}</td>
                <td>{e.action}</td>
                <td className="small muted">{e.detail}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
