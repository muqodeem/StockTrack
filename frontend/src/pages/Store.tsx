import { FormEvent, Fragment, useCallback, useMemo, useState } from "react";
import { api, naira, StockRow } from "../api";
import { QueuedOp, useData, useSession } from "../session";
import MatchDrawer from "../components/MatchDrawer";
import { Runway, Section, spell, Status, Trust, Verdict } from "../components/ui";

type Op = Exclude<QueuedOp["op"], "transfer-receive">;
const OPS: [Op, string][] = [
  ["issue", "Issue"], ["receive", "Receive"], ["unmet", "Couldn't supply"], ["write-off", "Write off"], ["count", "Count"],
];

interface LedgerEvent {
  id: number; kind: string; item_id: string; on: string; actor: string; note: string; quantity: number;
  reversed: boolean; reverses_id: number | null; transfer_id: number | null;
  postings: { facility_id: string; bucket: string; qty: number }[];
}

export default function Store() {
  const { persona, offline, enqueue, queue, lastSync, toast, changed } = useSession();
  const { data: facilities } = useData<{ id: string; name: string }[]>("/api/facilities");
  const [picked, setPicked] = useState("ikorodu-gh");
  const fid = persona.facility_id ?? picked;
  const { data: rows, error } = useData<StockRow[]>(`/api/facilities/${fid}/stock`);
  const { data: events } = useData<LedgerEvent[]>(`/api/ledger/events?facility_id=${fid}&limit=40`);
  const [open, setOpen] = useState<string | null>(null);
  const [match, setMatch] = useState<{ item: string; qty?: number } | null>(null);
  const closeMatch = useCallback(() => setMatch(null), []);
  const canEdit = persona.role !== "rider";
  const canReverse = persona.role === "pharmacist" || persona.role === "coordinator";

  const [op, setOp] = useState<Op>("issue");
  const [item, setItem] = useState("oxytocin");
  const [qty, setQty] = useState("");
  const [note, setNote] = useState("");
  const [lot, setLot] = useState("");
  const [expiry, setExpiry] = useState("");
  const [reason, setReason] = useState("damaged");
  const items = useMemo(() => rows?.map((r) => ({ id: r.item_id, name: r.item, unit: r.unit })) ?? [], [rows]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const n = parseInt(qty, 10);
    if (Number.isNaN(n) || n < 0 || (n === 0 && op !== "count")) return toast("Enter a quantity.", "bad");
    const name = items.find((i) => i.id === item)?.name ?? item;
    if (offline) {
      enqueue({ op, item_id: item, item: name, quantity: n, facility_id: fid, note, reason });
      toast(`Saved on this device: ${op} ${n} ${name}. It will sync when you reconnect.`);
      setQty("");
      return;
    }
    try {
      const r = await api.post<{ result: string }>(`/api/inventory/${op}`, {
        item_id: item, quantity: n, facility_id: fid, note, reason,
        lot: op === "receive" ? lot || undefined : undefined,
        expiry: op === "receive" && expiry ? expiry : undefined,
        idem_key: `web-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      });
      toast(r.result);
      setQty(""); setNote(""); setLot(""); setExpiry("");
      changed();
    } catch (err: any) {
      toast(err.message, "bad");
    }
  };

  const reverse = async (ev: LedgerEvent) => {
    const why = window.prompt("Why reverse this entry? (kept in the audit log)");
    if (!why || why.trim().length < 3) return;
    try {
      await api.post(`/api/ledger/events/${ev.id}/reverse`, { reason: why });
      toast(`Entry #${ev.id} reversed with an equal and opposite entry.`);
      changed();
    } catch (e: any) {
      toast(e.message, "bad");
    }
  };

  const name = (id: string) => items.find((i) => i.id === id)?.name ?? id;
  const facilityName = persona.facility_id ? persona.facility : facilities?.find((f) => f.id === fid)?.name;

  const short = rows?.filter((r) => r.status === "stocked_out" || r.status === "short") ?? [];
  const expiring = rows?.filter((r) => r.status === "expiring") ?? [];
  const where = facilityName ?? "this store";
  const tone = !rows ? "plain" : short.length ? "urgent" : expiring.length ? "watch" : "calm";
  const title = !rows ? `Loading ${where}…`
    : short.length ? `${spell(short.length)} item${short.length === 1 ? " won't" : "s won't"} last until the next delivery`
    : expiring.length ? `Stock will last, but ${expiring.length === 1 ? "one item" : `${expiring.length} items`} will expire unused`
    : "Everything will last until its next delivery";
  const lastsFor = (r: StockRow) => r.usable === 0 ? `${r.item} is out` : `${r.item} lasts ${r.days_of_stock} days`;
  const detail = rows && (
    <><b>{where}.</b>{" "}
      {short.length ? short.map(lastsFor).join("; ") + "."
        : expiring.length ? `${expiring.map((r) => r.item).join(", ")}: ${naira(expiring.reduce((a, r) => a + r.at_risk_value, 0))} at risk.`
        : `${rows.length} items, all counted and covered.`}
    </>
  );

  return (
    <>
      <Verdict tone={tone} title={title} detail={detail}
        how="Every figure is the sum of entries in the ledger, never a number someone typed over. Days left uses recent daily use, including requests you couldn't supply, so a stockout doesn't hide demand. Stock that will expire before it can be used is not counted as usable."
        actions={persona.role === "coordinator" && facilities ? (
          <label>Store
            <select value={picked} onChange={(e) => setPicked(e.target.value)}>
              {facilities.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
            </select>
          </label>
        ) : undefined}
      />

      {(short.length > 0 || expiring.length > 0) && (
        <Section title="Needs attention">
          <div className="attention">
            {short.map((r) => (
              <div className="attn" key={r.item_id}>
                <span className="big">{r.usable === 0 ? "Out of stock" : `${r.days_of_stock} days left`}</span>
                <h3>{r.item}</h3>
                <p>
                  {r.next_delivery_in === null ? "No delivery booked" : `Next delivery in ${r.next_delivery_in} days`}.
                  {" "}Short by {r.shortfall.toLocaleString()} {r.unit}s until then.
                </p>
                {persona.role !== "rider" && (
                  <div className="row"><button className="primary" onClick={() => setMatch({ item: r.item_id, qty: r.shortfall })}>Find stock nearby</button></div>
                )}
              </div>
            ))}
            {expiring.map((r) => (
              <div className="attn watch" key={r.item_id}>
                <span className="big">{naira(r.at_risk_value)}</span>
                <h3>{r.item}</h3>
                <p>{r.at_risk.toLocaleString()} {r.unit}s will expire before you can use them. StockTrack offers them to stores that run short.</p>
              </div>
            ))}
          </div>
        </Section>
      )}

      {canEdit && (
        <Section title="Record what happened">
        <form className="panel panel-pad stack" onSubmit={submit}>
          <div className="spread">
            <div className="seg" role="group" aria-label="Entry type">
              {OPS.map(([k, label]) => (
                <button type="button" key={k} aria-pressed={op === k} onClick={() => setOp(k)}>{label}</button>
              ))}
            </div>
            {offline && <span className="tag tag-amber">Offline: saved on this device</span>}
          </div>
          <div className="form-grid">
            <label>Item
              <select value={item} onChange={(e) => setItem(e.target.value)}>
                {items.map((i) => <option key={i.id} value={i.id}>{i.name}</option>)}
              </select>
            </label>
            <label>{op === "count" ? "Counted on the shelf" : "Quantity"}
              <input inputMode="numeric" value={qty} onChange={(e) => setQty(e.target.value.replace(/\D/g, ""))} placeholder="0" />
            </label>
            {op === "receive" && <>
              <label>Lot<input value={lot} onChange={(e) => setLot(e.target.value)} placeholder="e.g. OXY2291" /></label>
              <label>Expiry<input type="date" value={expiry} onChange={(e) => setExpiry(e.target.value)} /></label>
            </>}
            {op === "write-off" && (
              <label>Reason
                <select value={reason} onChange={(e) => setReason(e.target.value)}>
                  <option value="damaged">Damaged</option>
                  <option value="expired">Expired</option>
                </select>
              </label>
            )}
            {(op === "issue" || op === "unmet") && (
              <label>Ward or department<input value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. Labour ward" /></label>
            )}
            <button className="primary" type="submit">
              {offline ? "Save on this device" : { issue: "Record issue", receive: "Record receipt", unmet: "Record request", "write-off": "Write off", count: "Record count" }[op]}
            </button>
          </div>
          {queue.length > 0 && (
            <p className="small muted">{queue.length} entr{queue.length === 1 ? "y" : "ies"} waiting to sync: {queue.map((q) => `${q.op} ${q.quantity} ${q.item}`).join("; ")}</p>
          )}
          {lastSync && lastSync.some((r) => r.status !== "ok") && (
            <div className="small">
              {lastSync.filter((r) => r.status !== "ok").map((r) => (
                <p key={r.idem_key} className={r.status === "conflict" ? "flag" : "faint"} style={{ color: r.status === "conflict" ? "var(--red)" : undefined }}>
                  {r.status === "conflict" ? "Not saved: " : "Already saved: "}{r.detail}
                </p>
              ))}
            </div>
          )}
        </form>
        </Section>
      )}

      <Section title="All items" note={<span className="runway-key"><span><i />next delivery</span><span>Tap a row for batches</span></span>}>
      <div className="panel table-wrap">
        {error && <p className="error">{error}</p>}
        <table>
          <thead>
            <tr>
              <th>Item</th><th style={{ width: "28%" }}>Lasts until the delivery?</th><th className="r">Days left</th>
              <th className="r">Usable</th><th className="r">Next delivery</th><th>Last count</th>
            </tr>
          </thead>
          <tbody>
            {rows?.map((r) => (
              <Fragment key={r.item_id}>
                <tr className="clickable" onClick={() => setOpen(open === r.item_id ? null : r.item_id)}
                  aria-expanded={open === r.item_id}>
                  <td><b>{r.item}</b>{r.status !== "ok" && <> <Status s={r.status} /></>}{r.reserved > 0 && <div className="small faint">{r.reserved} reserved for transfers</div>}</td>
                  <td><Runway days={r.days_of_stock} delivery={r.next_delivery_in} /></td>
                  <td className="r num">{r.days_of_stock ?? "–"}</td>
                  <td className="r num">{r.usable.toLocaleString()}</td>
                  <td className="r">{r.next_delivery_in === null ? "none booked" : `in ${r.next_delivery_in}d`}</td>
                  <td><Trust c={r.confidence} /></td>
                </tr>
                {open === r.item_id && (
                  <tr>
                    <td colSpan={6} style={{ background: "#fafcfb" }}>
                      <div className="spread" style={{ alignItems: "flex-start" }}>
                        <div>
                          <p className="small muted" style={{ marginBottom: 6 }}>Uses about {r.demand_per_day} {r.unit}s a day.</p>
                          <b className="small">Batches, first expiry first out</b>
                          {r.batches.length === 0 && <p className="small muted">None on the shelf.</p>}
                          {r.batches.map((b) => (
                            <p key={b.batch_id} className="small num">Lot {b.lot}: {b.qty.toLocaleString()} {r.unit}s, expires {b.expiry}</p>
                          ))}
                          {r.at_risk > 0 && <p className="small" style={{ color: "var(--amber)", marginTop: 6 }}>{r.at_risk.toLocaleString()} will expire unused ({naira(r.at_risk_value)}).</p>}
                          {r.shortfall > 0 && <p className="small" style={{ color: "var(--red)", marginTop: 6 }}>Short by {r.shortfall} before the next delivery (with 3 days' safety).</p>}
                          {r.spare > 0 && <p className="small muted" style={{ marginTop: 6 }}>Could spare {r.spare} and still keep three weeks for its own patients.</p>}
                        </div>
                        {r.shortfall > 0 && persona.role !== "rider" && (
                          <button onClick={() => setMatch({ item: r.item_id, qty: r.shortfall })}>Find stock nearby</button>
                        )}
                      </div>
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
      </Section>

      <details className="fold">
        <summary><span>Recent entries <span className="small faint">Mistakes are reversed, never edited or deleted</span></span></summary>
        <div className="panel table-wrap">
          <table>
            <thead><tr><th>#</th><th>Date</th><th>Entry</th><th>By</th><th className="r">Moves</th><th /></tr></thead>
            <tbody>
              {events?.map((ev) => {
                const own = ev.postings.filter((p) => p.facility_id === fid && ["on_hand", "reserved", "in_transit"].includes(p.bucket));
                const delta = own.filter((p) => p.bucket === "on_hand").reduce((a, p) => a + p.qty, 0);
                return (
                  <tr key={ev.id} style={{ opacity: ev.reversed ? 0.5 : 1 }}>
                    <td className="num faint">{ev.id}</td>
                    <td className="num">{ev.on}</td>
                    <td>
                      {ev.kind.replace("_", " ")} {name(ev.item_id)}
                      {ev.kind === "unmet" && `: ${ev.quantity} asked for, none available`}
                      {ev.note && <span className="faint">, {ev.note}</span>}
                      {ev.reversed && <span className="tag tag-grey" style={{ marginLeft: 6 }}>Reversed</span>}
                    </td>
                    <td className="small">{ev.actor}</td>
                    <td className="r num">{delta > 0 ? `+${delta}` : delta || "–"} on shelf</td>
                    <td className="r">
                      {canReverse && !ev.reversed && ["receive", "issue", "write_off", "count", "unmet"].includes(ev.kind) && (
                        <button className="quiet small" onClick={() => reverse(ev)}>Reverse</button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </details>
      {match && <MatchDrawer recipient={fid} item={match.item} qty={match.qty} onClose={closeMatch} />}
    </>
  );
}
