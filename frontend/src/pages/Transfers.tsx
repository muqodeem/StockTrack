import { useState } from "react";
import { api, plural, Transfer } from "../api";
import { useData, useSession } from "../session";
import { Empty, spell, Status, Verdict } from "../components/ui";
import { Persona } from "../api";

const OPEN = ["requested", "reserved", "dispatched", "disputed"];

/** What this person should do next with a transfer, or null if it's someone else's turn. */
function yourTurn(t: Transfer, p: Persona): string | null {
  const coord = p.role === "coordinator";
  const atDonor = coord || p.facility_id === t.donor_id;
  const atRecipient = coord || p.facility_id === t.recipient_id;
  const pharm = coord || p.role === "pharmacist";
  if (t.status === "requested" && atDonor && pharm) return `approve ${plural(t.quantity, t.unit)} of ${t.item} for ${t.recipient}`;
  if (t.status === "reserved" && atDonor && p.role === "rider") return `collect ${plural(t.quantity, t.unit)} of ${t.item} and take ${t.quantity === 1 ? "it" : "them"} to ${t.recipient}`;
  if (t.status === "reserved" && atDonor && p.role !== "storekeeper") return `hand ${plural(t.quantity, t.unit)} of ${t.item} to the rider for ${t.recipient}`;
  if (t.status === "dispatched" && atRecipient && p.role !== "rider") return `count the ${t.item} from ${t.donor} when it arrives`;
  if (t.status === "disputed" && coord) return `close the dispute over ${t.item} from ${t.donor}`;
  return null;
}

const STEPS = ["requested", "reserved", "dispatched", "completed"];
const STEP_LABEL: Record<string, string> = { requested: "Requested", reserved: "Approved", dispatched: "On the road", completed: "Received" };

export default function Transfers() {
  const { persona } = useSession();
  const { data, error } = useData<Transfer[]>("/api/transfers");
  const [filter, setFilter] = useState<"open" | "all">("open");
  const list = data?.filter((t) => filter === "all" || OPEN.includes(t.status));
  const open = data?.filter((t) => OPEN.includes(t.status)) ?? [];
  const todo = open.map((t) => yourTurn(t, persona)).filter(Boolean) as string[];
  const done = data?.filter((t) => t.status === "completed").length ?? 0;
  const title = !data ? "Loading transfers…"
    : todo.length ? `${spell(todo.length)} transfer${todo.length === 1 ? " needs" : "s need"} you`
    : open.length ? `${spell(open.length)} transfer${open.length === 1 ? " is" : "s are"} moving, nothing for you to do`
    : "No stock is moving right now";
  const detail = !data ? null
    : todo.length ? <>Next: {todo[0]}.</>
    : open.length ? <>You'll get a message in chat at each step.</>
    : <>{done ? `${spell(done)} completed so far. ` : ""}New transfers appear here once a pharmacist approves one.</>;
  return (
    <>
      <Verdict tone={!data ? "plain" : todo.length ? "watch" : "calm"} title={title} detail={detail}
        how="Approved stock is reserved at once so it can't be promised twice. It then stays on the road, counted at neither store, until the receiving store confirms what arrived. A short delivery opens a dispute and the gap is recorded as lost."
        actions={
          <div className="seg" role="group" aria-label="Show">
            <button aria-pressed={filter === "open"} onClick={() => setFilter("open")}>In progress</button>
            <button aria-pressed={filter === "all"} onClick={() => setFilter("all")}>All</button>
          </div>
        }
      />
      {error && <p className="error">{error}</p>}
      <div className="stack">
        {list?.length === 0 && filter === "all" && (
          <div className="panel"><Empty><h3>No transfers yet</h3><p>Approve a transfer on What to do now, or ask StockTrack in chat who can spare something.</p></Empty></div>
        )}
        {list?.map((t) => <TransferCard key={t.id} t={t} />)}
      </div>
    </>
  );
}

function TransferCard({ t }: { t: Transfer }) {
  const { persona, toast, changed, offline, enqueue, queue } = useSession();
  const queued = queue.some((q) => q.op === "transfer-receive" && q.transfer_id === t.id);
  const [cold, setCold] = useState(false);
  const [got, setGot] = useState(String(t.quantity));
  const [busy, setBusy] = useState(false);
  const coord = persona.role === "coordinator";
  const atDonor = coord || persona.facility_id === t.donor_id;
  const atRecipient = coord || persona.facility_id === t.recipient_id;
  const pharm = coord || persona.role === "pharmacist";

  const act = async (action: string, body?: any, done?: string) => {
    setBusy(true);
    try {
      await api.post(`/api/transfers/${t.id}/${action}`, body);
      if (done) toast(done);
      changed();
    } catch (e: any) {
      toast(e.message, "bad");
    } finally {
      setBusy(false);
    }
  };

  const idx = STEPS.indexOf(t.status === "disputed" ? "completed" : t.status);
  const last = t.history[t.history.length - 1];

  return (
    <article className="panel">
      <div className="panel-head">
        <div>
          <h3>{plural(t.quantity, t.unit)} of {t.item}</h3>
          <p className="small muted">{t.donor} to {t.recipient}{t.cold_chain ? ", cold chain" : ""}</p>
        </div>
        <Status s={t.status} />
      </div>
      <div className="panel-pad stack">
        {!["rejected", "cancelled"].includes(t.status) && (
          <div className="timeline" aria-label="Progress">
            {STEPS.map((s, i) => (
              <span key={s} className={i <= idx ? (t.status === "disputed" && s === "completed" ? "bad" : "on") : ""}>
                {t.status === "disputed" && s === "completed" ? `Short: ${t.received_qty} of ${t.quantity}` : STEP_LABEL[s]}
              </span>
            ))}
          </div>
        )}
        {last && <p className="small faint">Last: {last.by}{last.note ? `, ${last.note}` : ""}</p>}

        {t.status === "requested" && atDonor && pharm && (
          <div className="row">
            <button className="primary" disabled={busy} onClick={() => act("approve", undefined, "Approved. The stock is reserved for them.")}>Verify and approve</button>
            <button className="quiet" disabled={busy} onClick={() => {
              const why = window.prompt("Why can't you send it? The other store will see this.");
              if (why !== null) act("reject", { note: why }, "Request declined.");
            }}>Decline</button>
          </div>
        )}
        {t.status === "requested" && !atDonor && <p className="small muted">Waiting for a pharmacist at {t.donor} to verify and approve.</p>}

        {t.status === "reserved" && atDonor && persona.role !== "storekeeper" && (
          <div className="row">
            {t.cold_chain && (
              <label style={{ display: "flex", flexDirection: "row", gap: 8, alignItems: "center", color: "var(--ink)" }}>
                <input type="checkbox" style={{ width: "auto" }} checked={cold} onChange={(e) => setCold(e.target.checked)} />
                Cold box packed at 2–8 °C with frozen packs
              </label>
            )}
            <button className="primary" disabled={busy || (t.cold_chain && !cold)}
              onClick={() => act("dispatch", { cold_box_confirmed: cold }, "Dispatched. The receiving store confirms on arrival.")}>
              Collected, on the road
            </button>
            {pharm && <button className="quiet" disabled={busy} onClick={() => act("cancel", undefined, "Cancelled. The reserved stock is back on the shelf.")}>Cancel</button>}
          </div>
        )}
        {t.status === "reserved" && !atDonor && <p className="small muted">Approved and reserved at {t.donor}. Waiting for the rider.</p>}

        {t.status === "dispatched" && queued && (
          <p className="small"><span className="tag tag-amber">Receipt saved on this device</span> It will be confirmed once when you reconnect.</p>
        )}
        {t.status === "dispatched" && atRecipient && persona.role !== "rider" && !queued && (
          <div className="row">
            <label style={{ width: 140 }}>Count what arrived
              <input inputMode="numeric" value={got} onChange={(e) => setGot(e.target.value.replace(/\D/g, ""))} />
            </label>
            <button className="primary" disabled={busy || got === ""} style={{ alignSelf: "flex-end" }}
              onClick={() => offline
                ? (enqueue({ op: "transfer-receive", transfer_id: t.id, item_id: t.item_id, item: t.item, quantity: parseInt(got, 10), facility_id: t.recipient_id }),
                   toast("No signal: receipt saved on this device. It syncs once when you reconnect."))
                : act("receive", { received_qty: parseInt(got, 10) },
                parseInt(got, 10) === t.quantity ? "Received in full. Both ledgers reconcile." : "Received short. A dispute is open and the gap is recorded as lost.")}>
              Confirm receipt
            </button>
          </div>
        )}
        {t.status === "dispatched" && !atRecipient && <p className="small muted">On the road to {t.recipient}. It counts at neither store until they confirm.</p>}

        {t.status === "disputed" && (
          <div className="stack">
            <p className="small" style={{ color: "var(--red)" }}>{t.note}</p>
            {coord && (
              <div className="row">
                <button disabled={busy} onClick={() => {
                  const n = window.prompt("What happened? (kept in the audit log)");
                  if (n) act("resolve", { note: n }, "Dispute closed.");
                }}>Close the dispute</button>
              </div>
            )}
          </div>
        )}
        {t.status === "rejected" && t.note && <p className="small muted">Declined: {t.note}</p>}
      </div>
    </article>
  );
}
