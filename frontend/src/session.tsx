import { createContext, ReactNode, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { api, Persona, PERSONAS, setPersona } from "./api";

/** One store action captured while offline. The idem_key makes the replay safe to repeat. */
export interface QueuedOp {
  op: "receive" | "issue" | "write-off" | "count" | "unmet" | "transfer-receive";
  transfer_id?: number;
  item_id: string;
  item: string;
  quantity: number;
  facility_id: string;
  idem_key: string;
  on: string;
  note?: string;
  reason?: string;
}

export interface SyncResult {
  idem_key: string;
  status: "ok" | "duplicate" | "conflict";
  detail: string;
}

interface Session {
  persona: Persona;
  choose: (id: string) => void;
  offline: boolean;
  setOffline: (v: boolean) => void;
  queue: QueuedOp[];
  enqueue: (op: Omit<QueuedOp, "idem_key" | "on">) => void;
  sync: () => Promise<SyncResult[]>;
  lastSync: SyncResult[] | null;
  version: number; // bump to refetch after any change
  changed: () => void;
  toast: (msg: string, tone?: "ok" | "bad") => void;
}

const Ctx = createContext<Session>(null as unknown as Session);
export const useSession = () => useContext(Ctx);

const DEVICE = (() => {
  let id = localStorage.getItem("st-device");
  if (!id) {
    id = "web-" + Math.random().toString(36).slice(2, 8);
    localStorage.setItem("st-device", id);
  }
  return id;
})();

export function SessionProvider({ children }: { children: ReactNode }) {
  const [persona, setP] = useState<Persona>(() => {
    const saved = PERSONAS.find((p) => p.id === localStorage.getItem("st-persona"));
    return saved ?? PERSONAS[0];
  });
  setPersona(persona);
  const [offline, setOffline] = useState(false);
  const [queue, setQueue] = useState<QueuedOp[]>(() => JSON.parse(localStorage.getItem("st-queue") || "[]"));
  const [lastSync, setLastSync] = useState<SyncResult[] | null>(null);
  const [version, setVersion] = useState(0);
  const [toasts, setToasts] = useState<{ id: number; msg: string; tone: "ok" | "bad" }[]>([]);

  useEffect(() => localStorage.setItem("st-queue", JSON.stringify(queue)), [queue]);

  const choose = useCallback((id: string) => {
    const p = PERSONAS.find((x) => x.id === id)!;
    localStorage.setItem("st-persona", id);
    setPersona(p);
    setP(p);
    setVersion((v) => v + 1);
  }, []);

  const toast = useCallback((msg: string, tone: "ok" | "bad" = "ok") => {
    const id = Date.now() + Math.random();
    setToasts((t) => [...t, { id, msg, tone }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 4200);
  }, []);

  const enqueue = useCallback((op: Omit<QueuedOp, "idem_key" | "on">) => {
    const q: QueuedOp = {
      ...op,
      idem_key: `${DEVICE}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      on: new Date().toISOString().slice(0, 10),
    };
    setQueue((x) => [...x, q]);
  }, []);

  const sync = useCallback(async () => {
    if (!queue.length) return [];
    const res = await api.post<{ results: SyncResult[] }>("/api/sync", {
      device_id: DEVICE,
      ops: queue.map(({ item: _item, ...rest }) => rest),
    });
    setQueue([]);
    setLastSync(res.results);
    setVersion((v) => v + 1);
    return res.results;
  }, [queue]);

  const value = useMemo<Session>(
    () => ({
      persona, choose, offline, setOffline, queue, enqueue, sync, lastSync, version,
      changed: () => setVersion((v) => v + 1), toast,
    }),
    [persona, choose, offline, queue, enqueue, sync, lastSync, version, toast],
  );

  return (
    <Ctx.Provider value={value}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast-${t.tone}`}>{t.msg}</div>
        ))}
      </div>
    </Ctx.Provider>
  );
}

/** Fetch on mount and whenever anything changes. */
export function useData<T>(path: string | null): { data: T | null; error: string | null; reload: () => void } {
  const { version, persona } = useSession();
  // Remember which path the data came from, so a page never shows another path's data
  // (e.g. the previous store's chat) while the new request is still in flight.
  const [got, setGot] = useState<{ path: string; data: T } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!path) return;
    let live = true;
    api.get<T>(path).then(
      (d) => live && (setGot({ path, data: d }), setError(null)),
      (e) => live && setError(e.message),
    );
    return () => {
      live = false;
    };
  }, [path, version, persona.id, tick]);
  const data = got && got.path === path ? got.data : null;
  return { data, error, reload: () => setTick((t) => t + 1) };
}
