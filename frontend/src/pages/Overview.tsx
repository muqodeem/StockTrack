import { useCallback, useState } from "react";
import { api, naira, Proposal } from "../api";
import { useData, useSession } from "../session";
import Docket from "../components/Docket";
import MatchDrawer from "../components/MatchDrawer";
import NetworkMap, { MapFacility } from "../components/NetworkMap";
import { Section, spell, Verdict } from "../components/ui";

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
  const { data: feed } = useData<Activity[]>("/api/agent/activity?limit=4");
  return (
    <div className="panel autopilot" aria-label="What StockTrack did on its own">
      <div className="autopilot-head">
        <h3>Messages StockTrack sent</h3>
        {st && <span className="small faint">Checked {ago(st.last_round_at)}{st.interval_min ? `, every ${st.interval_min} min` : ""}</span>}
      </div>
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

const count = spell;
const firstSentence = (s: string) => (s.match(/^.*?\.(\s|$)/)?.[0] ?? s).trim();

function waitingOn(p: Proposal): string {
  if (p.kind === "transfer") {
    const names = (p.plan?.legs ?? []).map((l: any) => l.donor_name).join(" and ");
    return `Waiting for a pharmacist at ${names}`;
  }
  if (p.kind === "escalate") return "Waiting for the network coordinator";
  return `Waiting for ${p.facility}`;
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

  const coord = persona.role === "coordinator";
  const mine = proposals?.filter((p) => p.can_decide) ?? [];
  const others = proposals?.filter((p) => !p.can_decide) ?? [];
  const urgent = mine.filter((p) => p.urgency === 1).length;
  const k = net?.kpis;

  // Shortages here that someone else has to approve: not your decision, but not "all fine" either.
  const ownWaiting = coord ? [] : others.filter((p) => p.facility_id === persona.facility_id && (p.kind === "transfer" || p.kind === "escalate"));
  const tone = !proposals ? "plain" : urgent ? "urgent" : mine.length || ownWaiting.length ? "watch" : "calm";
  const title = !proposals ? "Checking every shelf…"
    : mine.length ? `${count(mine.length)} decision${mine.length === 1 ? " needs" : "s need"} you${urgent ? " today" : ""}`
    : ownWaiting.length ? `Help is being arranged for ${ownWaiting.length === 1 ? "one shortage" : `${count(ownWaiting.length).toLowerCase()} shortages`}`
    : "Nothing needs your decision right now";
  const detail = !proposals ? null
    : mine.length ? <>Most urgent: {firstSentence(mine[0].rationale)}</>
    : others.length ? <>Nothing for you to decide. StockTrack has asked {others.length === 1 ? "another store" : "other stores and the coordinator"}, and you'll hear in chat when they answer.</>
    : <>Every shelf {coord ? "in the network" : `at ${persona.facility}`} will last until its next delivery.</>;

  return (
    <>
      <Verdict tone={tone} title={title}
        detail={<>{detail}{coord && k && <><br /><span className="muted">Across {k.facilities} stores: {k.short} items won't last to their delivery, {naira(k.expiring_value)} of stock set to expire.</span></>}</>}
        how="StockTrack checks every shelf every 15 minutes and after every entry. It forecasts what runs out before the next delivery, finds a store that can safely spare it, and drafts the transfer. It messages the people involved; nothing moves until a pharmacist approves."
        actions={<button onClick={scan} disabled={scanning}>{scanning ? "Checking…" : "Check again"}</button>}
      />
      <div className="grid-overview">
        <div>
          {error && <p className="error">{error}</p>}
          {mine.length > 0 && (
            <Section title="Your decisions" note="Most urgent first">
              <div className="stack">
                {mine.map((p) => (
                  <Docket key={p.id} p={p}
                    onMatch={(x) => setMatch({ recipient: x.facility_id, item: x.item_id, qty: x.plan?.need ?? x.plan?.total })} />
                ))}
              </div>
            </Section>
          )}
          {others.length > 0 && (
            <details className="fold" open={mine.length === 0}>
              <summary><span>Waiting on others <span className="small faint">{others.length}</span></span></summary>
              <div className="waiting">
                {others.map((p) => (
                  <div className="waiting-row" key={p.id}>
                    <b>{p.title}</b>
                    <span className="small faint">{waitingOn(p)}</span>
                  </div>
                ))}
              </div>
            </details>
          )}
        </div>
        <aside className="stack">
          <div className="panel">
            {net && <NetworkMap facilities={net.facilities} />}
            <div className="map-legend">
              <span><i className="dot" style={{ background: "#c23a2b" }} />Short</span>
              <span><i className="dot" style={{ background: "#b7791f" }} />Stock will expire</span>
              <span><i className="dot" style={{ background: "#0a6b4b" }} />Fine</span>
              <span><i className="dot" style={{ background: "#7b8b8d" }} />Licence lapsed</span>
            </div>
          </div>
          <Autopilot />
        </aside>
      </div>
      {match && <MatchDrawer {...match} onClose={closeMatch} />}
    </>
  );
}
