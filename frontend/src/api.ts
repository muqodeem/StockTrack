export type Role = "storekeeper" | "pharmacist" | "rider" | "coordinator";

export interface Persona {
  id: string;
  name: string;
  role: Role;
  facility_id: string | null;
  facility: string;
}

// Fictional people for the demo. Switching persona changes what the API lets you see and do.
export const PERSONAS: Persona[] = [
  { id: "bisi", name: "Bisi Adeyemi", role: "storekeeper", facility_id: "ikorodu-gh", facility: "Ikorodu General Hospital" },
  { id: "tunde", name: "Pharm. Tunde Ajayi", role: "pharmacist", facility_id: "ikorodu-gh", facility: "Ikorodu General Hospital" },
  { id: "kemi", name: "Pharm. Kemi Bello", role: "pharmacist", facility_id: "maryland-sh", facility: "Maryland Specialist Hospital" },
  { id: "musa", name: "Musa Garba", role: "rider", facility_id: "maryland-sh", facility: "Maryland Specialist Hospital" },
  { id: "ada", name: "Ada Nwosu", role: "storekeeper", facility_id: "ogudu-mc", facility: "Ogudu Maternity Centre" },
  { id: "tayo", name: "Tayo Lawal", role: "storekeeper", facility_id: "mushin-gh", facility: "Mushin General Hospital" },
  { id: "ngozi", name: "Ngozi Eze", role: "coordinator", facility_id: null, facility: "Lagos network" },
];

export const ROLE_LABEL: Record<Role, string> = {
  storekeeper: "Storekeeper",
  pharmacist: "Pharmacist",
  rider: "Logistics rider",
  coordinator: "Network coordinator",
};

let current: Persona = PERSONAS[0];
export function setPersona(p: Persona) {
  current = p;
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

function headers(json = true): Record<string, string> {
  const h: Record<string, string> = { "X-Actor": current.name, "X-Role": current.role };
  if (current.facility_id) h["X-Facility"] = current.facility_id;
  if (json) h["Content-Type"] = "application/json";
  return h;
}

async function handle<T>(r: Response): Promise<T> {
  if (!r.ok) {
    let msg = r.statusText;
    try {
      const j = await r.json();
      msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch {
      /* not json */
    }
    throw new ApiError(r.status, msg);
  }
  return r.json();
}

export const api = {
  get: <T = any>(path: string) => fetch(path, { headers: headers(false) }).then((r) => handle<T>(r)),
  post: <T = any>(path: string, body?: unknown) =>
    fetch(path, { method: "POST", headers: headers(), body: body === undefined ? undefined : JSON.stringify(body) }).then(
      (r) => handle<T>(r),
    ),
  upload: <T = any>(path: string, file: Blob, name: string) => {
    const fd = new FormData();
    fd.append("file", file, name);
    return fetch(path, { method: "POST", headers: headers(false), body: fd }).then((r) => handle<T>(r));
  },
};

// ---- shapes returned by the API (only the fields the UI uses) ----

export interface Proposal {
  id: number;
  kind: "transfer" | "escalate" | "recount" | "expiry_alert";
  urgency: 1 | 2 | 3;
  title: string;
  rationale: string;
  facility_id: string;
  facility: string;
  item_id: string;
  item: string;
  unit: string;
  plan: any;
  evidence: any;
  status: string;
  decided_by: string | null;
  can_decide?: boolean;
}

export interface StockRow {
  item_id: string;
  item: string;
  unit: string;
  status: "stocked_out" | "short" | "expiring" | "ok";
  usable: number;
  on_hand: number;
  reserved: number;
  demand_per_day: number;
  days_of_stock: number | null;
  next_delivery_in: number | null;
  shortfall: number;
  at_risk: number;
  at_risk_value: number;
  spare: number;
  confidence: number;
  batches: { batch_id: string; lot: string; expiry: string; qty: number }[];
}

export interface Transfer {
  id: number;
  item_id: string;
  item: string;
  unit: string;
  cold_chain: boolean;
  quantity: number;
  status: "requested" | "reserved" | "dispatched" | "completed" | "disputed" | "rejected" | "cancelled";
  donor_id: string;
  donor: string;
  recipient_id: string;
  recipient: string;
  received_qty: number | null;
  created_on: string;
  requested_by: string;
  note: string;
  history: { status: string; at: string; by: string; note: string }[];
}

export interface Draft {
  id: number;
  kind: string;
  item: string;
  unit: string;
  quantity: number;
  detail: any;
  flags: string[];
  status: "draft" | "confirmed" | "discarded";
  result: string;
  summary: string;
}

export const naira = (n: number) => "₦" + Math.round(n).toLocaleString("en-NG");
export const plural = (n: number, w: string) => `${n.toLocaleString()} ${w}${n === 1 ? "" : "s"}`;
