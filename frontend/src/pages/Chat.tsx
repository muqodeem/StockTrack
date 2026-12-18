import { FormEvent, useEffect, useRef, useState } from "react";
import { api, Draft } from "../api";
import { useData, useSession } from "../session";
import { Verdict } from "../components/ui";

interface ProposalRef { id: number; kind: string; status: string; can_decide: boolean }
interface TransferRef { id: number; status: string }

interface Msg {
  id: number | string;
  role: "user" | "agent";
  kind?: "chat" | "alert" | "update";
  text: string;
  drafts: Draft[];
  proposals?: ProposalRef[];
  transfers?: TransferRef[];
  steps?: { tool: string; args: any }[];
  rows?: any[];
  pending?: boolean;
}

const SUGGESTIONS = [
  "Gave labour ward 20 oxy amp this morning. OPD ask for malaria test kit 10 but we no get.",
  "How far, who get oxytocin wey fit help us?",
  "What's running low here?",
  "Received 200 amoxicillin, lot AMX2291, expires 2028-03-31",
];

const PROPOSAL_STATUS: Record<string, string> = {
  approved: "Approved", dismissed: "Not now", superseded: "No longer needed",
};
const TRANSFER_STATUS: Record<string, string> = {
  requested: "Waiting for approval", reserved: "Reserved", dispatched: "On the road", completed: "Delivered",
  disputed: "Short delivery", rejected: "Declined", cancelled: "Cancelled",
};

export const seenKey = (fid: string) => `st-seen-${fid}`;
const lastId = (ms: Msg[]) => ms.reduce((n, m) => (typeof m.id === "number" && m.id > n ? m.id : n), 0);

const TOOL_LABEL: Record<string, string> = {
  check_stock: "checked stock", find_stock: "searched the network", my_alerts: "checked alerts",
  draft_issue: "drafted an issue", draft_unmet: "drafted an unmet request", draft_receive: "drafted a receipt",
  draft_count: "drafted a count", draft_request: "drafted a request", draft_write_off: "drafted a write-off",
};

export default function Chat() {
  const { persona, offline, toast, changed } = useSession();
  const { data: facilities } = useData<{ id: string; name: string }[]>("/api/facilities");
  const [facility, setFacility] = useState<string>(persona.facility_id ?? "ikorodu-gh");
  const fid = persona.facility_id ?? facility;
  const { data: history } = useData<Msg[]>(`/api/chat?facility_id=${fid}`);
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [recording, setRecording] = useState<MediaRecorder | null>(null);
  const log = useRef<HTMLDivElement>(null);
  const file = useRef<HTMLInputElement>(null);

  // Load history once per facility, and never over messages already on screen (a slow
  // history response must not wipe a message the user just sent).
  const loadedFor = useRef<string | null>(null);
  useEffect(() => {
    setMsgs([]);
    loadedFor.current = null;
  }, [fid]);
  useEffect(() => {
    if (history && loadedFor.current !== fid) {
      loadedFor.current = fid;
      setMsgs((cur) => (cur.length ? cur : history));
    }
  }, [history, fid]);
  useEffect(() => {
    log.current?.scrollTo({ top: log.current.scrollHeight, behavior: "smooth" });
    const n = lastId(msgs);
    if (n) {
      localStorage.setItem(seenKey(fid), String(n));
      window.dispatchEvent(new Event("st-seen"));
    }
  }, [msgs, fid]);

  // The agent speaks first: pick up its new messages without a reload.
  const busyRef = useRef(busy);
  busyRef.current = busy;
  const msgsRef = useRef(msgs);
  msgsRef.current = msgs;
  const poll = async () => {
    if (busyRef.current || offline || loadedFor.current !== fid) return;
    try {
      const fresh = await api.get<Msg[]>(`/api/chat?facility_id=${fid}&after=${lastId(msgsRef.current)}`);
      const have = new Set(msgsRef.current.map((m) => m.id));
      const add = fresh.filter((m) => !have.has(m.id) && m.role === "agent");
      if (add.length) setMsgs((x) => [...x, ...add]);
    } catch {
      /* try again next time */
    }
  };
  useEffect(() => {
    const t = setInterval(poll, 12000);
    return () => clearInterval(t);
  }, [fid, offline]);

  const push = (m: Msg) => setMsgs((x) => [...x, m]);
  const replace = (id: Msg["id"], m: Msg) => setMsgs((x) => x.map((y) => (y.id === id ? m : y)));

  const reply = (r: any): Msg => ({ id: r.message_id ?? Math.random(), role: "agent", text: r.reply, drafts: r.drafts, steps: r.steps, rows: r.rows });

  const send = async (t: string) => {
    if (!t.trim() || busy) return;
    if (offline) return toast("Chat needs a connection. Use My store to record entries offline.", "bad");
    setText("");
    setBusy(true);
    push({ id: `u${Date.now()}`, role: "user", text: t, drafts: [] });
    const pid = `p${Date.now()}`;
    push({ id: pid, role: "agent", text: "Reading…", drafts: [], pending: true });
    try {
      replace(pid, reply(await api.post("/api/chat", { text: t, facility_id: fid })));
    } catch (e: any) {
      replace(pid, { id: pid, role: "agent", text: `I couldn't process that: ${e.message}`, drafts: [] });
    } finally {
      setBusy(false);
    }
  };

  const sendPhoto = async (blob: Blob, name: string) => {
    if (offline) return toast("Reading photos needs a connection.", "bad");
    setBusy(true);
    push({ id: `u${Date.now()}`, role: "user", text: "📷 Photo of a bin card", drafts: [] });
    const pid = `p${Date.now()}`;
    push({ id: pid, role: "agent", text: "Reading the card line by line and checking every balance…", drafts: [], pending: true });
    try {
      replace(pid, reply(await api.upload(`/api/chat/photo?facility_id=${fid}`, blob, name)));
    } catch (e: any) {
      replace(pid, { id: pid, role: "agent", text: `I couldn't read that photo: ${e.message}`, drafts: [] });
    } finally {
      setBusy(false);
    }
  };

  const sample = async () => {
    const b = await fetch("/sample-bincard.png").then((r) => r.blob());
    sendPhoto(b, "sample-bincard.png");
  };

  const toggleVoice = async () => {
    if (recording) {
      recording.stop();
      return;
    }
    if (offline) return toast("Voice notes need a connection.", "bad");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const rec = new MediaRecorder(stream);
      const chunks: Blob[] = [];
      rec.ondataavailable = (e) => chunks.push(e.data);
      rec.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        setRecording(null);
        const blob = new Blob(chunks, { type: rec.mimeType });
        setBusy(true);
        const pid = `p${Date.now()}`;
        push({ id: pid, role: "agent", text: "Listening to your voice note…", drafts: [], pending: true });
        try {
          const r = await api.upload<any>(`/api/chat/voice?facility_id=${fid}`, blob, "note.webm");
          setMsgs((x) => [...x.filter((m) => m.id !== pid),
            { id: `u${Date.now()}`, role: "user", text: `🎙 “${r.transcript}”`, drafts: [] }, reply(r)]);
        } catch (e: any) {
          replace(pid, { id: pid, role: "agent", text: `I couldn't hear that: ${e.message}`, drafts: [] });
        } finally {
          setBusy(false);
        }
      };
      rec.start();
      setRecording(rec);
    } catch {
      toast("Allow microphone access to send a voice note.", "bad");
    }
  };

  const decide = async (d: Draft, action: "confirm" | "discard") => {
    try {
      const nd = await api.post<Draft>(`/api/drafts/${d.id}/${action}`);
      setMsgs((x) => x.map((m) => ({ ...m, drafts: m.drafts.map((y) => (y.id === d.id ? nd : y)) })));
      if (action === "confirm") {
        toast(nd.result);
        changed();
        setTimeout(poll, 300);
      }
    } catch (e: any) {
      toast(e.message, "bad");
    }
  };

  const decideProposal = async (p: ProposalRef, action: "approve" | "dismiss") => {
    try {
      await api.post(`/api/proposals/${p.id}/${action}`);
      const mark = (q: ProposalRef) => (q.id === p.id ? { ...q, status: action === "approve" ? "approved" : "dismissed", can_decide: false } : q);
      setMsgs((x) => x.map((m) => ({ ...m, proposals: m.proposals?.map(mark) })));
      toast(action === "approve" ? "Approved. The units are reserved and the other store has been told." : "Noted. StockTrack will look for another way.");
      changed();
      setTimeout(poll, 300);
    } catch (e: any) {
      toast(e.message, "bad");
    }
  };

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    send(text);
  };

  return (
    <>
      <Verdict tone="plain"
        title="Tell StockTrack what happened"
        detail="Write the way you write in the WhatsApp group, in English or Pidgin, or send a bin card photo or a voice note. It drafts the entries; you confirm them."
        how="StockTrack also writes to you first: when something here is running short, when another store needs help, and at every step of a transfer. Nothing is recorded until a person confirms it."
        actions={persona.role === "coordinator" && facilities ? (
          <label>Speaking for
            <select value={facility} onChange={(e) => setFacility(e.target.value)}>
              {facilities.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
            </select>
          </label>
        ) : undefined}
      />
      <div className="chat">
        <div className="chat-log" ref={log} aria-live="polite">
          {msgs.length === 0 && (
            <div className="bubble agent">
              Good day. Tell me what you issued, what came in, or what people asked for that you didn't have. You can also ask who nearby can spare something.
              <div className="suggestions" style={{ marginTop: 10 }}>
                {SUGGESTIONS.map((s) => <button key={s} onClick={() => send(s)}>{s}</button>)}
                <button onClick={sample}>Send the sample bin card photo</button>
              </div>
            </div>
          )}
          {msgs.map((m) => (
            <div key={m.id} className={`bubble ${m.role} ${m.kind && m.kind !== "chat" ? `said-first ${m.kind}` : ""}`}>
              {m.kind === "alert" && <span className="said-first-label">StockTrack noticed</span>}
              {m.kind === "update" && <span className="said-first-label">Transfer update</span>}
              <span className={m.pending ? "faint" : ""}>{m.text}</span>
              {m.proposals?.map((p) => (
                <div key={p.id} className="row said-first-actions">
                  {p.can_decide ? (
                    <>
                      <button className="primary" onClick={() => decideProposal(p, "approve")}>
                        {p.kind === "transfer" ? "Approve and reserve" : p.kind === "escalate" ? "Approve the order" : "Done"}
                      </button>
                      <button className="quiet" onClick={() => decideProposal(p, "dismiss")}>Not now</button>
                    </>
                  ) : p.status === "pending" ? (
                    <span className="tag tag-grey">{p.kind === "transfer" ? "Waiting for the other store" : p.kind === "escalate" ? "Waiting for the coordinator" : "Open"}</span>
                  ) : (
                    <span className={`tag ${p.status === "approved" ? "tag-green" : "tag-grey"}`}>{PROPOSAL_STATUS[p.status] ?? p.status}</span>
                  )}
                </div>
              ))}
              {m.transfers?.map((t) => (
                <div key={t.id} className="row said-first-actions">
                  <span className={`tag ${t.status === "completed" ? "tag-green" : "tag-grey"}`}>#{t.id} {TRANSFER_STATUS[t.status] ?? t.status}</span>
                  {["requested", "reserved", "dispatched"].includes(t.status) && <a className="small" href="/app/transfers">Open in Transfers</a>}
                </div>
              ))}
              {m.steps && m.steps.length > 0 && (
                <div className="steps">StockTrack {[...new Set(m.steps.map((s) => TOOL_LABEL[s.tool] ?? s.tool))].join(", ")}</div>
              )}
              {m.rows && m.rows.some((r) => r.flags?.length) && (
                <div className="draft" style={{ background: "var(--amber-2)", borderColor: "#ecd3a4" }}>
                  {m.rows.filter((r) => r.flags?.length).map((r, i) => (
                    <span key={i} className="flag">{r.date}: {r.flags.join("; ")}</span>
                  ))}
                </div>
              )}
              {m.drafts.map((d) => (
                <div key={d.id} className={`draft ${d.status}`}>
                  <div className="spread">
                    <b>{d.summary}</b>
                    {d.status === "confirmed" && <span className="tag tag-green">Recorded</span>}
                    {d.status === "discarded" && <span className="tag tag-grey">Discarded</span>}
                  </div>
                  {d.detail?.on && <span className="small faint">Dated {d.detail.on}</span>}
                  {d.flags.map((f) => <span key={f} className="flag">Check: {f}</span>)}
                  {d.status === "draft" && (
                    <div className="row">
                      <button className="primary" onClick={() => decide(d, "confirm")}>Confirm</button>
                      <button className="quiet" onClick={() => decide(d, "discard")}>Discard</button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          ))}
          {msgs.length > 0 && !busy && (
            <div className="suggestions" style={{ alignSelf: "flex-end" }}>
              <button onClick={sample}>Send the sample bin card</button>
            </div>
          )}
        </div>
        <form className="composer" onSubmit={onSubmit}>
          <input ref={file} type="file" accept="image/*" capture="environment" hidden
            onChange={(e) => e.target.files?.[0] && sendPhoto(e.target.files[0], e.target.files[0].name)} />
          <button type="button" className="quiet" onClick={() => file.current?.click()} disabled={busy} aria-label="Send a photo">Photo</button>
          <button type="button" className={`quiet ${recording ? "rec" : ""}`} onClick={toggleVoice} disabled={busy && !recording}
            aria-label={recording ? "Stop and send voice note" : "Record a voice note"}>
            {recording ? "Stop and send" : "Voice"}
          </button>
          <textarea rows={1} value={text} placeholder="e.g. gave theatre 5 oxy, received 2 cartons of ORS"
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(text); } }}
            aria-label="Message" />
          <button className="primary" disabled={busy || !text.trim()}>Send</button>
        </form>
      </div>
    </>
  );
}
