import { useCallback, useState } from "react";
import { api, naira, Proposal } from "../api";
import { useData, useSession } from "../session";
import Docket from "../components/Docket";
import MatchDrawer from "../components/MatchDrawer";
import NetworkMap, { MapFacility } from "../components/NetworkMap";
import { Empty, PageHead } from "../components/ui";

interface AgentStatus { last_round_at: string | null; last_reason: string | null; last_messages: number; interval_min: number | null; next_round_at: string | null }
interface Activity { id: number; kind: "alert" | "update"; text: string; at: string; facility: string }

export function ago(iso: string | null): string {
  if (!iso) return "not yet";
  const z = /[zZ]|[+-]\d\d:\d\d$/.test(iso) ? iso : iso + "Z";
  const s = Math.max(0, (Date.now() - new Date(z).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

function Autopilot() {
  const { persona } = useSession();
  const { data: st } = useData<AgentStatus>("/api/agent/status");
  const { data: feed } = useData<Activity[]>("/api/agent/activity?limit=6");
  return (
    <div className="panel autopilot" aria-label="What StockTrack did on its own">
      <div className="autopilot-head">
        <h3>What StockTrack did on its own</h3>
        {st && <span className="small faint">Last check {ago(st.last_round_at)}</span>}
      </div>
      <p className="small muted" style={{ margin: 0 }}>
        It checks every shelf {st?.interval_min ? `every ${st.interval_min} minutes` : "on a schedule"} and right after any stock changes, then messages the store that is running short and the store that can help. It never moves stock: a pharmacist approves every transfer.
      </p>
      {feed && feed.length === 0 && <p className="small faint">Nothing to tell {persona.role === "coordinator" ? "anyone" : persona.facility} yet.</p>}
      <ul className="autopilot-feed">
        {feed?.map((m) => (
          <li key={m.id}>
            <div className="who-when">
              <span className="to">{m.kind === "update" ? "Update to" : "Told"} {m.facility}</span>
              <span className="when">{ago(m.at)}</span>
            </div>
            <p>{m.text}</p>
          </li>
        ))}
      </ul>
    </div>
  );
}

interface Network {
  facilities: (MapFacility & { area: string })[];
  kpis: { facilities: number; short: number; stocked_out: number; expiring_value: number; pending_proposals: number; open_transfers: number };
}

export default function Overview() {
  const { persona, changed, toast } = useSession();
  const { data: proposals, error } = useData<Proposal[]>("/api/proposals");
  const { data: net } = useData<Network>("/api/network");
  const [match, setMatch] = useState<{ recipient: string; item: string; qty?: number } | null>(null);
  const [scanning, setScanning] = useState(false);
  const closeMatch = useCallback(() => setMatch(null), []);

  const scan = async () => {
    setScanning(true);
    try {
      const r = await api.post<{ proposals: number; messages: number }>("/api/agent/scan");
      toast(`Checked every shelf: ${r.proposals} things need a decision` + (r.messages ? `, and ${r.messages} people were told.` : ". Everyone who needs to know already does."));
      changed();
    } catch (e: any) {
      toast(e.message, "bad");
    } finally {
      setScanning(false);
    }
  };

  const k = net?.kpis;
  const forYou = persona.role === "coordinator" ? "across the network" : `for ${persona.facility}`;

  return (
    <>
      <PageHead
        title="What to do now"
        actions={<button onClick={scan} disabled={scanning}>{scanning ? "Scanning…" : "Scan the network again"}</button>}
      >
        StockTrack keeps checking every shelf, forecasts what runs out before the next delivery, drafts the fixes {forYou} and messages the people who can act. Nothing moves until a pharmacist approves.
      </PageHead>
      <div className="grid-overview">
        <section className="stack" aria-label="Proposals">
          {error && <p className="error">{error}</p>}
          {proposals && proposals.length === 0 && (
            <div className="panel">
              <Empty>
                <h3>Nothing needs you right now</h3>
                <p>StockTrack scans again whenever stock changes. Ask it anything in chat.</p>
              </Empty>
            </div>
          )}
          {proposals?.map((p) => (
            <Docket key={p.id} p={p}
              onMatch={(x) => setMatch({ recipient: x.facility_id, item: x.item_id, qty: x.plan?.need ?? x.plan?.total })} />
          ))}
        </section>
        <aside className="stack">
          <div className="panel">
            {net && <NetworkMap facilities={net.facilities} />}
            <div className="map-legend">
              <span><i className="dot" style={{ background: "#c23a2b" }} />Short</span>
              <span><i className="dot" style={{ background: "#b7791f" }} />Stock will expire</span>
              <span><i className="dot" style={{ background: "#0a6b4b" }} />Fine</span>
              <span><i className="dot" style={{ background: "#7b8b8d" }} />Licence lapsed</span>
            </div>
            {k && (
              <div className="figures">
                <div className="figure"><b>{k.stocked_out}</b><span>items out of stock somewhere</span></div>
                <div className="figure"><b>{k.short}</b><span>won't last to the next delivery</span></div>
                <div className="figure"><b>{naira(k.expiring_value)}</b><span>set to expire unused</span></div>
                <div className="figure"><b>{k.open_transfers}</b><span>transfers in progress</span></div>
              </div>
            )}
          </div>
          <Autopilot />
          {net && (
            <div className="panel">
              <div className="panel-head"><h3>Facilities</h3><span className="faint small">{k?.facilities} in the network</span></div>
              <table>
                <tbody>
                  {net.facilities.map((f) => (
                    <tr key={f.id}>
                      <td>
                        {f.name}
                        <div className="small faint">{f.area}{f.cold_chain ? "" : ", no cold storage"}{f.licence_ok ? "" : ", licence lapsed"}</div>
                      </td>
                      <td className="r small">
                        {f.short.length ? <span className="tag tag-red">{f.short.length} short</span>
                          : f.expiring_value ? <span className="tag tag-amber">{naira(f.expiring_value)} expiring</span>
                          : <span className="tag tag-green">Fine</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </aside>
      </div>
      {match && <MatchDrawer {...match} onClose={closeMatch} />}
    </>
  );
}
