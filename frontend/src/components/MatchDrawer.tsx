import { useEffect, useRef, useState } from "react";
import { api, plural } from "../api";
import { useSession } from "../session";

interface Match {
  recipient: string;
  item: string;
  unit: string;
  need: number;
  blocked: string | null;
  eligible: { donor_id: string; donor_name: string; offer: number; score: number; minutes: number; rescues: number; why: string[] }[];
  ruled_out: { donor_id: string; donor_name: string; reason: string; minutes: number }[];
  plan: { donor_id: string; donor_name: string; qty: number }[];
  uncovered: number;
  escalate: boolean;
}

/** Every facility in the network for one need: who can help, ranked, and why each other one can't. */
export default function MatchDrawer({ recipient, item, qty, onClose }: {
  recipient: string; item: string; qty?: number; onClose: () => void;
}) {
  const { persona, toast, changed } = useSession();
  const [m, setM] = useState<Match | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    closeRef.current?.focus();
    const q = new URLSearchParams({ recipient, item, ...(qty ? { qty: String(qty) } : {}) });
    api.get<Match>(`/api/match?${q}`).then(setM, (e) => setErr(e.message));
    const esc = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [recipient, item, qty, onClose]);

  const canRequest = persona.role !== "rider" && (persona.role === "coordinator" || persona.facility_id === recipient);

  const request = async (donor_id: string, quantity: number) => {
    try {
      await api.post("/api/transfers", { item_id: item, donor_id, quantity, recipient_id: recipient });
      toast(`Requested ${plural(quantity, m!.unit)}. Their pharmacist will be asked to approve.`);
      changed();
      onClose();
    } catch (e: any) {
      toast(e.message, "bad");
    }
  };

  return (
    <>
      <div className="scrim" onClick={onClose} />
      <aside className="drawer" role="dialog" aria-modal="true" aria-label="Who can help">
        <div className="drawer-head">
          <div>
            <h2>{m ? `${m.item} for ${m.recipient}` : "Checking the network"}</h2>
            {m && <p className="muted small">Needs {plural(m.need, m.unit)}. Safety rules first, then ranked by cover, expiry rescue and distance.</p>}
          </div>
          <button ref={closeRef} className="quiet" onClick={onClose} aria-label="Close">Close</button>
        </div>
        <div className="drawer-body">
          {err && <p className="error">{err}</p>}
          {m?.blocked && (
            <div className="panel panel-pad">
              <h3>Can't be moved between facilities</h3>
              <p className="muted" style={{ marginTop: 6 }}>{m.blocked[0].toUpperCase() + m.blocked.slice(1)}. StockTrack orders it from the Central Medical Store instead.</p>
            </div>
          )}
          {m && !m.blocked && (
            <section className="panel">
              <div className="panel-head">
                <h3>Can safely help</h3>
                <span className="faint small">{m.eligible.length} of {m.eligible.length + m.ruled_out.length}</span>
              </div>
              {m.eligible.length === 0 ? (
                <p className="muted panel-pad">Nobody nearby can spare it without putting their own patients at risk. Order it from the medical store.</p>
              ) : (
                <ul className="reasons">
                  {m.eligible.map((c, i) => (
                    <li key={c.donor_id}>
                      <b>{i === 0 ? "Best: " : ""}{c.donor_name}</b>
                      <span className="num">can spare {c.offer}</span>
                      <span className="small muted" style={{ gridColumn: "1 / -1" }}>{c.why.join(", ")}</span>
                      {canRequest && (
                        <span style={{ gridColumn: "1 / -1", marginTop: 6 }}>
                          <button onClick={() => request(c.donor_id, Math.min(c.offer, m.need))}>
                            Request {Math.min(c.offer, m.need)}
                          </button>
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}
          {m && m.ruled_out.length > 0 && (
            <details className="panel" open={m.eligible.length === 0}>
              <summary>{m.ruled_out.length} facilities ruled out</summary>
              <ul className="reasons">
                {m.ruled_out.map((c) => (
                  <li key={c.donor_id}>
                    <b>{c.donor_name}</b>
                    <span className="faint small num">{c.minutes} min</span>
                    <span className="reason">{c.reason[0].toUpperCase() + c.reason.slice(1)}</span>
                  </li>
                ))}
              </ul>
            </details>
          )}
          {m && m.uncovered > 0 && !m.blocked && m.eligible.length > 0 && (
            <p className="muted small">The network can cover {m.need - m.uncovered} of {m.need}. StockTrack adds the rest to one consolidated medical-store order.</p>
          )}
        </div>
      </aside>
    </>
  );
}
