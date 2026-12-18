import { useState } from "react";
import { useData } from "../session";
import { Verdict } from "../components/ui";

interface Verify { events: number; postings: number; network_total: number; unbalanced_events: number; negative_balances: number; ok: boolean }
interface Entry { at: string; actor: string; action: string; detail: string }

export default function Audit() {
  const { data: v } = useData<Verify>("/api/ledger/verify");
  const { data: log, error } = useData<Entry[]>("/api/audit");
  const [routine, setRoutine] = useState(false);
  const shown = log?.filter((e) => routine || !(e.actor === "agent" && ["scan", "round"].includes(e.action)));
  return (
    <>
      <Verdict tone={!v ? "plain" : v.ok ? "calm" : "urgent"}
        title={!v ? "Checking the ledger…" : v.ok ? "Every unit of stock is accounted for" : "The ledger does not balance"}
        detail={v && (v.ok
          ? <>Checked just now: {v.events.toLocaleString()} entries, and the whole network sums to exactly zero.</>
          : <>{v.unbalanced_events} entries don't balance and {v.negative_balances} shelves show negative stock. Investigate before approving transfers.</>)}
        how="Every movement of stock is a pair of entries that cancel out: what leaves one place arrives in another (a ward, a transfer in transit, an expiry bin). So the whole network always sums to zero, and any gap is visible at once. Mistakes are reversed with an equal and opposite entry, never edited."
      />
      {v && (
        <details className="fold">
          <summary><span>The checks <span className="small faint">{v.ok ? "All passed" : "Some failed"}</span></span></summary>
        <div className="panel">
          <div className="figures" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))" }}>
            <div className="figure"><b>{v.events.toLocaleString()}</b><span>entries recorded</span></div>
            <div className="figure"><b>{v.postings.toLocaleString()}</b><span>stock movements</span></div>
            <div className="figure"><b>{v.network_total}</b><span>sum across the whole network</span></div>
            <div className="figure"><b>{v.unbalanced_events}</b><span>entries that don't balance</span></div>
            <div className="figure"><b>{v.negative_balances}</b><span>negative shelf balances</span></div>
          </div>
        </div>
        </details>
      )}
      <div className="panel table-wrap">
        <div className="panel-head"><h3>Who did what</h3>
          <label className="small" style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <input type="checkbox" style={{ width: "auto" }} checked={routine} onChange={(e) => setRoutine(e.target.checked)} />
            Include the agent's routine checks
          </label>
        </div>
        {error && <p className="error">{error}</p>}
        <table>
          <thead><tr><th>When (UTC)</th><th>Who</th><th>Action</th><th>Detail</th></tr></thead>
          <tbody>
            {shown?.length === 0 && (
              <tr><td colSpan={4} className="small muted">No one has recorded anything yet. Tick the box to see the agent's routine checks.</td></tr>
            )}
            {shown?.map((e, i) => (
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
