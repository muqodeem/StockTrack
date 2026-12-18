import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { NavLink, Route, Routes, useLocation } from "react-router-dom";
import { PERSONAS, Proposal, ROLE_LABEL } from "./api";
import { useData, useSession } from "./session";
import Home from "./pages/Home";
import Overview from "./pages/Overview";
import Chat, { seenKey } from "./pages/Chat";
import { api } from "./api";
import Store from "./pages/Store";
import Transfers from "./pages/Transfers";
import Audit from "./pages/Audit";
import { Mark } from "./components/ui";

const Impact = lazy(() => import("./pages/Impact"));

export default function App() {
  const { pathname } = useLocation();
  if (pathname === "/") return <Home />;
  return <Shell />;
}

/** Messages the agent sent this store that nobody has opened yet. Polls, and toasts anything new. */
function useUnread(fid: string | null, onChat: boolean) {
  const { offline, toast, changed } = useSession();
  const [unread, setUnread] = useState(0);
  const toasted = useRef(0);
  useEffect(() => {
    if (!fid || offline) {
      setUnread(0);
      return;
    }
    let live = true;
    const check = async () => {
      const seen = Number(localStorage.getItem(seenKey(fid)) || 0);
      try {
        const ms = await api.get<{ id: number; role: string; kind: string; text: string }[]>(
          `/api/chat?facility_id=${fid}&after=${seen}`);
        if (!live) return;
        const said = ms.filter((m) => m.role === "agent" && m.kind !== "chat");
        setUnread(said.length);
        const newest = said[said.length - 1];
        if (newest && newest.id > toasted.current) {
          if (toasted.current && !onChat) {
            toast(`StockTrack: ${newest.text.length > 110 ? newest.text.slice(0, 107) + "…" : newest.text}`);
            changed();
          }
          toasted.current = newest.id;
        }
      } catch {
        /* next time */
      }
    };
    check();
    const t = setInterval(check, 15000);
    const onSeen = () => check();
    window.addEventListener("st-seen", onSeen);
    return () => {
      live = false;
      clearInterval(t);
      window.removeEventListener("st-seen", onSeen);
    };
  }, [fid, offline, onChat]);
  return onChat ? 0 : unread;
}

function Shell() {
  const { persona, choose, offline, setOffline, queue, sync, toast } = useSession();
  const { data: proposals } = useData<Proposal[]>("/api/proposals");
  const { data: verify } = useData<{ ok: boolean; events: number }>("/api/ledger/verify");
  const urgent = proposals?.filter((p) => p.urgency === 1).length ?? 0;
  const { pathname } = useLocation();
  const unread = useUnread(persona.facility_id ?? null, pathname === "/app/chat");

  const goOnline = async () => {
    setOffline(false);
    if (!queue.length) return;
    try {
      const res = await sync();
      const ok = res.filter((r) => r.status === "ok").length;
      const dup = res.filter((r) => r.status === "duplicate").length;
      const bad = res.filter((r) => r.status === "conflict").length;
      toast(`Synced: ${ok} saved` + (dup ? `, ${dup} already saved` : "") + (bad ? `, ${bad} need attention` : ""), bad ? "bad" : "ok");
    } catch (e: any) {
      setOffline(true);
      toast(`Sync failed: ${e.message}. Your entries are still on this device.`, "bad");
    }
  };

  const links: [string, string, number?][] = [
    ["/app", "What to do now", urgent],
    ["/app/chat", "Talk to StockTrack", unread],
    ["/app/store", persona.role === "coordinator" ? "Stores" : "My store"],
    ["/app/transfers", "Transfers"],
    ["/app/impact", "Impact"],
    ["/app/audit", "Audit"],
  ];

  return (
    <div className="shell">
      <aside className="rail">
        <NavLink to="/" className="brand" aria-label="StockTrack home">
          <span className="brand-mark"><Mark /></span>
          <span className="brand-name">StockTrack</span>
        </NavLink>
        <nav className="nav" aria-label="Main">
          {links.map(([to, label, count]) => (
            <NavLink key={to} to={to} end={to === "/app"}>
              {label}
              {count ? <span className="count" aria-label={to === "/app/chat" ? `${count} new messages` : `${count} urgent`}>{count}</span> : null}
            </NavLink>
          ))}
        </nav>
        <div className="rail-foot">
          <label className="persona">
            <span className="who">Acting as</span>
            <select value={persona.id} onChange={(e) => choose(e.target.value)} aria-label="Acting as">
              {PERSONAS.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
            <span className="who">{ROLE_LABEL[persona.role]}, {persona.facility}</span>
          </label>
          <label className="offline-switch">
            {offline ? `Offline (${queue.length} waiting)` : "Online"}
            <input type="checkbox" checked={offline} aria-label="Work offline"
              onChange={(e) => (e.target.checked ? setOffline(true) : goOnline())} />
          </label>
          {verify && (
            <span className="ledger-ok">
              {verify.ok ? `Ledger balanced across ${verify.events.toLocaleString()} entries` : "Ledger check failed"}
            </span>
          )}
        </div>
      </aside>
      <main className="main">
        {offline && (
          <div className="offline-bar">
            <span>You're offline. Store entries are saved on this device and sent once when you reconnect.</span>
            <button onClick={goOnline}>Reconnect and sync {queue.length ? `(${queue.length})` : ""}</button>
          </div>
        )}
        <Routes>
          <Route path="/app" element={<Overview />} />
          <Route path="/app/chat" element={<Chat />} />
          <Route path="/app/store" element={<Store />} />
          <Route path="/app/transfers" element={<Transfers />} />
          <Route path="/app/impact" element={<Suspense fallback={<p className="muted">Loading the replay…</p>}><Impact /></Suspense>} />
          <Route path="/app/audit" element={<Audit />} />
          <Route path="*" element={<Overview />} />
        </Routes>
      </main>
      <nav className="tabbar" aria-label="Main">
        {links.slice(0, 5).map(([to, label]) => (
          <NavLink key={to} to={to} end={to === "/app"}>
            {label.replace("What to do now", "Now").replace("Talk to StockTrack", "Chat").replace("My store", "Store")}
          </NavLink>
        ))}
      </nav>
    </div>
  );
}
