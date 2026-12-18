"""HTTP API. Run: uvicorn stocktrack.main:app --reload (from backend/)."""
import base64
from contextlib import asynccontextmanager
from datetime import date
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

from fastapi import Depends, FastAPI, File, Header, HTTPException, UploadFile  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402
from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from . import drafts as draft_ops, ledger, transfers  # noqa: E402
from .agent import autopilot, chat, llm, planner  # noqa: E402
from .db import Base, SessionLocal, engine, get_session  # noqa: E402
from .insight import positions  # noqa: E402
from .safety import find_donors  # noqa: E402
from .ledger import LedgerError  # noqa: E402
from .models import AuditEntry, Draft, Event, Facility, Item, Message, Proposal, Transfer  # noqa: E402
from .seed import reset as reset_db, seed  # noqa: E402

ROLES = ("storekeeper", "pharmacist", "rider", "coordinator")


def today() -> date:
    return date.today()


def bootstrap(force: bool = False) -> None:
    if force:
        reset_db(engine)
    Base.metadata.create_all(engine)
    with SessionLocal() as s:
        if s.scalar(select(func.count(Facility.id))) == 0:
            seed(s, today())
            autopilot.run_round(s, today(), "start of day")
            s.commit()


@asynccontextmanager
async def lifespan(_app):
    bootstrap()
    # Warm the impact replay in the background so the first visitor doesn't wait for it.
    import threading
    threading.Thread(target=impact, daemon=True).start()
    autopilot.start_scheduler(SessionLocal, today, int(os.getenv("AGENT_INTERVAL_MIN", "15")))
    if os.getenv("KEEP_AWAKE") == "1" and os.getenv("RENDER_EXTERNAL_URL"):
        threading.Thread(target=_keep_awake, args=(os.environ["RENDER_EXTERNAL_URL"],), daemon=True).start()
    yield


_awake: dict = {"enabled": False, "last_ping_at": None, "last_result": None, "pings": 0}


def _keep_awake(url: str, every: int = 600) -> None:
    """Free Render services sleep after 15 idle minutes, which also resets the demo data.
    An outside request every 10 minutes keeps it up. (GitHub Actions pings too, as a backup.)"""
    import time
    from datetime import datetime, timezone
    import httpx
    _awake["enabled"] = True
    while True:
        time.sleep(every)
        try:
            r = httpx.get(f"{url}/api/status?ping=self", timeout=20)
            _awake["last_result"] = f"HTTP {r.status_code}"
        except httpx.HTTPError as e:
            _awake["last_result"] = type(e).__name__
        _awake["last_ping_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _awake["pings"] += 1


app = FastAPI(title="StockTrack", lifespan=lifespan)


# --- identity -----------------------------------------------------------------
# The demo passes identity in headers. Production would use signed tokens; the checks stay the same.

class Actor(BaseModel):
    name: str
    role: str
    facility_id: str | None


def actor(x_actor: str = Header("demo user"), x_role: str = Header("coordinator"),
          x_facility: str | None = Header(None)) -> Actor:
    if x_role not in ROLES:
        raise HTTPException(400, f"role must be one of {ROLES}")
    if x_role != "coordinator" and not x_facility:
        raise HTTPException(400, "X-Facility is required for facility staff")
    return Actor(name=x_actor, role=x_role, facility_id=x_facility)


def scoped_facility(a: Actor, facility_id: str | None) -> str:
    fid = facility_id or a.facility_id
    if not fid:
        raise HTTPException(400, "choose a facility")
    if a.role != "coordinator" and fid != a.facility_id:
        raise HTTPException(403, "you can only act for your own facility")
    return fid


def react(s: Session, reason: str) -> None:
    """Something changed: let the agent re-plan and message whoever needs to act, then save."""
    s.flush()
    autopilot.run_round(s, today(), reason)
    s.commit()


def fail(e: Exception):
    raise HTTPException(404 if isinstance(e, LookupError) else 409, str(e))


# --- network --------------------------------------------------------------------

@app.get("/api/status")
def status(s: Session = Depends(get_session)):
    p = llm.provider()
    from .agent.llm import chain
    return {"today": today().isoformat(), "model": p["model"] if p else None,
            "provider": p["name"] if p else None, "models": [l["model"] for l in chain()],
            "keep_awake": _awake, "ledger": ledger.verify(s)}


@app.get("/api/facilities")
def facilities(s: Session = Depends(get_session)):
    return [{"id": f.id, "name": f.name, "kind": f.kind, "area": f.area} for f in s.scalars(select(Facility))]


@app.get("/api/network")
def network(s: Session = Depends(get_session), a: Actor = Depends(actor)):
    """Everyone sees statuses and bands; exact stock is private to the facility and coordinators."""
    t = today()
    pos = positions(s, t)
    items = {i.id: i for i in s.scalars(select(Item))}
    facs = []
    for f in s.scalars(select(Facility)):
        mine = [p for p in pos if p.facility_id == f.id]
        see = a.role == "coordinator" or a.facility_id == f.id
        facs.append({
            "id": f.id, "name": f.name, "kind": f.kind, "area": f.area, "lat": f.lat, "lon": f.lon,
            "cold_chain": f.cold_chain, "licence_ok": f.licence_valid_until >= t,
            "days_since_count": (t - f.last_count_on).days,
            "short": [items[p.item_id].name for p in mine if p.status in ("short", "stocked_out")],
            "expiring_value": round(sum(p.at_risk_value for p in mine)),
            "items": [{"item": items[p.item_id].name, "status": p.status,
                       **({"usable": p.usable, "days": p.to_dict()["days_of_stock"]} if see else {})}
                      for p in mine],
        })
    pending = s.scalars(select(Proposal).where(Proposal.status == "pending")).all()
    return {
        "today": t.isoformat(), "facilities": facs,
        "kpis": {
            "facilities": len(facs),
            "short": sum(1 for p in pos if p.status in ("short", "stocked_out")),
            "stocked_out": sum(1 for p in pos if p.status == "stocked_out"),
            "expiring_value": round(sum(p.at_risk_value for p in pos)),
            "pending_proposals": len(pending),
            "open_transfers": s.scalar(select(func.count(Transfer.id)).where(
                Transfer.status.in_(["reserved", "dispatched"]))),
        },
    }


@app.get("/api/facilities/{facility_id}/stock")
def stock(facility_id: str, s: Session = Depends(get_session), a: Actor = Depends(actor)):
    fid = scoped_facility(a, facility_id)
    items = {i.id: i for i in s.scalars(select(Item))}
    return [{**p.to_dict(), "item": items[p.item_id].name, "unit": items[p.item_id].unit}
            for p in sorted(positions(s, today(), facility_id=fid),
                            key=lambda p: ({"stocked_out": 0, "short": 1, "expiring": 2, "ok": 3}[p.status],
                                           p.days_of_stock or 0))]


# --- agent proposals -------------------------------------------------------------------

def proposal_dict(s: Session, p: Proposal) -> dict:
    f, it = s.get(Facility, p.facility_id), s.get(Item, p.item_id)
    return {"id": p.id, "kind": p.kind, "urgency": p.urgency, "title": p.title, "rationale": p.rationale,
            "facility_id": p.facility_id, "facility": f.name, "item_id": p.item_id, "item": it.name,
            "unit": it.unit, "plan": p.plan, "evidence": p.evidence, "status": p.status,
            "decided_by": p.decided_by, "created_at": p.created_at.isoformat()}


@app.get("/api/proposals")
def proposals(status: str = "pending", s: Session = Depends(get_session), a: Actor = Depends(actor)):
    rows = s.scalars(select(Proposal).where(Proposal.status == status)
                     .order_by(Proposal.urgency, Proposal.id)).all()
    if a.role != "coordinator":
        rows = [p for p in rows if p.facility_id == a.facility_id
                or any(l.get("donor_id") == a.facility_id for l in p.plan.get("legs", []))]
    return [{**proposal_dict(s, p), "can_decide": _can_decide(a, p)} for p in rows]


@app.post("/api/agent/scan")
def scan(s: Session = Depends(get_session), a: Actor = Depends(actor)):
    r = autopilot.run_round(s, today(), f"asked by {a.name}")
    s.commit()
    return {"proposals": r["open"], "messages": r["messages"]}


def _can_decide(a: Actor, p: Proposal) -> bool:
    if a.role == "coordinator":
        return True
    if a.role != "pharmacist":
        return False
    donors = {l.get("donor_id") for l in p.plan.get("legs", [])}
    return a.facility_id in donors if p.kind == "transfer" else a.facility_id == p.facility_id


@app.post("/api/proposals/{pid}/approve")
def approve(pid: int, s: Session = Depends(get_session), a: Actor = Depends(actor)):
    p = s.get(Proposal, pid) or fail(LookupError("no such proposal"))
    if not _can_decide(a, p):
        raise HTTPException(403, "a pharmacist at the donor facility or a coordinator must approve this")
    try:
        result = planner.approve(s, p, f"{a.name} ({a.role})", today())
    except LedgerError as e:
        s.rollback()
        fail(e)
    react(s, f"{a.name} approved: {p.title}")
    return {"proposal": proposal_dict(s, p), **result}


@app.post("/api/proposals/{pid}/dismiss")
def dismiss(pid: int, s: Session = Depends(get_session), a: Actor = Depends(actor)):
    p = s.get(Proposal, pid) or fail(LookupError("no such proposal"))
    if not _can_decide(a, p):
        raise HTTPException(403, "not allowed")
    try:
        planner.dismiss(s, p, f"{a.name} ({a.role})")
    except LedgerError as e:
        fail(e)
    react(s, f"{a.name} dismissed: {p.title}")
    return proposal_dict(s, p)


# --- transfers ------------------------------------------------------------------------

def transfer_dict(s: Session, t: Transfer) -> dict:
    it = s.get(Item, t.item_id)
    return {"id": t.id, "item_id": t.item_id, "item": it.name, "unit": it.unit, "cold_chain": it.cold_chain,
            "quantity": t.quantity, "status": t.status,
            "donor_id": t.donor_id, "donor": s.get(Facility, t.donor_id).name,
            "recipient_id": t.recipient_id, "recipient": s.get(Facility, t.recipient_id).name,
            "received_qty": t.received_qty, "created_on": t.created_on.isoformat(),
            "requested_by": t.requested_by, "cold_box_confirmed": t.cold_box_confirmed,
            "note": t.note, "history": t.history}


@app.get("/api/transfers")
def list_transfers(s: Session = Depends(get_session), a: Actor = Depends(actor)):
    q = select(Transfer).order_by(Transfer.id.desc())
    if a.role != "coordinator":
        q = q.where((Transfer.donor_id == a.facility_id) | (Transfer.recipient_id == a.facility_id))
    return [transfer_dict(s, t) for t in s.scalars(q)]


class TransferIn(BaseModel):
    item_id: str
    donor_id: str
    quantity: int = Field(gt=0)
    recipient_id: str | None = None


@app.post("/api/transfers")
def request_transfer(body: TransferIn, s: Session = Depends(get_session), a: Actor = Depends(actor)):
    """The recipient asks a specific donor. Nothing moves until the donor approves."""
    rid = scoped_facility(a, body.recipient_id)
    if a.role == "rider":
        raise HTTPException(403, "riders can't request stock")
    try:
        t = transfers.request(s, item_id=body.item_id, donor_id=body.donor_id, recipient_id=rid,
                              qty=body.quantity, on=today(), actor=f"{a.name} ({a.role})")
    except LedgerError as e:
        s.rollback()
        fail(e)
    s.add(AuditEntry(actor=f"{a.name} ({a.role})", action="transfer request",
                     detail=f"#{t.id} {t.quantity} {t.item_id} from {t.donor_id} to {t.recipient_id}"))
    react(s, f"{a.name} requested a transfer")
    return transfer_dict(s, t)


class TransferActionIn(BaseModel):
    received_qty: int | None = Field(default=None, ge=0)
    cold_box_confirmed: bool = False
    note: str = ""


@app.post("/api/transfers/{tid}/{action}")
def transfer_action(tid: int, action: str, body: TransferActionIn | None = None,
                    s: Session = Depends(get_session), a: Actor = Depends(actor)):
    t = s.get(Transfer, tid) or fail(LookupError("no such transfer"))
    body = body or TransferActionIn()
    who = f"{a.name} ({a.role})"
    coord = a.role == "coordinator"
    at_donor = coord or a.facility_id == t.donor_id
    at_recipient = coord or a.facility_id == t.recipient_id
    pharmacist = coord or a.role == "pharmacist"
    allowed = {
        "approve": at_donor and pharmacist,          # a licensed person at the donor verifies
        "reject": at_donor and pharmacist,
        "dispatch": at_donor and a.role in ("pharmacist", "rider", "coordinator"),
        "receive": at_recipient and a.role != "rider",
        "cancel": (at_donor or at_recipient) and pharmacist,
        "resolve": coord,
    }
    if action not in allowed:
        raise HTTPException(404, "unknown action")
    if not allowed[action]:
        raise HTTPException(403, f"your role can't {action} this transfer")
    try:
        if action == "approve":
            transfers.approve(s, t, today(), who)
        elif action == "reject":
            transfers.reject(s, t, who, body.note)
        elif action == "dispatch":
            transfers.dispatch(s, t, today(), who, cold_box_confirmed=body.cold_box_confirmed)
        elif action == "receive":
            qty = t.quantity if body.received_qty is None else body.received_qty
            transfers.receive(s, t, qty, today(), who, body.note)
        elif action == "cancel":
            transfers.cancel(s, t, today(), who)
        else:
            transfers.resolve(s, t, who, body.note or "closed by coordinator")
    except LedgerError as e:
        s.rollback()
        fail(e)
    s.add(AuditEntry(actor=who, action=f"transfer {action}", detail=f"#{t.id} {t.quantity} {t.item_id}"
                     + (f" ({body.note})" if body.note else "")))
    react(s, f"transfer #{t.id} {action}")
    return transfer_dict(s, t)


@app.get("/api/match")
def match(recipient: str, item: str, qty: int | None = None, s: Session = Depends(get_session),
          a: Actor = Depends(actor)):
    """Eligible donors (ranked, with reasons) and every facility ruled out (with the rule it failed)."""
    rid = scoped_facility(a, recipient)
    it = s.get(Item, item) or fail(LookupError("no such item"))
    rec = s.get(Facility, rid)
    pos = {p.facility_id: p for p in positions(s, today(), item_id=it.id)}
    mine = pos.get(rid)
    need = qty or (mine.shortfall if mine and mine.shortfall else 1)
    eligible, ruled_out, blocked = find_donors(it, rec, need, mine.demand_per_day if mine else 0.0,
                                               list(s.scalars(select(Facility))), pos, today())
    plan, left = [], need
    for c in eligible:
        if left <= 0:
            break
        take = min(c.offer, left)
        plan.append({"donor_id": c.donor_id, "donor_name": c.donor_name, "qty": take})
        left -= take
    return {
        "recipient": rec.name, "item": it.name, "unit": it.unit, "need": need,
        "position": mine.to_dict() if mine and (a.role == "coordinator" or a.facility_id == rid) else None,
        "blocked": blocked,
        "eligible": [{"donor_id": c.donor_id, "donor_name": c.donor_name, "offer": c.offer, "score": c.score,
                      "minutes": c.minutes, "rescues": c.rescues, "why": c.why} for c in eligible],
        "ruled_out": [{"donor_id": c.donor_id, "donor_name": c.donor_name, "reason": c.reason,
                       "minutes": c.minutes} for c in ruled_out],
        "plan": plan, "uncovered": max(left, 0),
        "escalate": bool(blocked) or left > 0,
    }


# --- inventory (direct entry, and offline replay) ---------------------------------------------

class InventoryIn(BaseModel):
    item_id: str
    quantity: int = Field(ge=0)  # 0 is a valid count
    facility_id: str | None = None
    idem_key: str | None = None
    on: date | None = None
    lot: str | None = None           # receive
    expiry: date | None = None       # receive
    reason: str = "damaged"          # write-off
    batch_id: str | None = None      # write-off
    note: str = ""


INVENTORY_OPS = ("receive", "issue", "write-off", "count", "unmet")


def _inventory(s: Session, op: str, body: InventoryIn, a: Actor) -> str:
    if op not in INVENTORY_OPS:
        raise HTTPException(404, "unknown operation")
    if a.role == "rider":
        raise HTTPException(403, "riders can't change store records")
    fid = scoped_facility(a, body.facility_id)
    on = min(body.on or today(), today())
    if s.get(Item, body.item_id) is None:
        raise LedgerError("no such item")
    who = f"{a.name} ({a.role})"
    d = Draft(facility_id=fid, kind={"write-off": "write_off"}.get(op, op), item_id=body.item_id,
              quantity=body.quantity, flags=[],
              detail={k: v for k, v in {"lot": body.lot, "expiry": body.expiry.isoformat() if body.expiry else None,
                                        "on": on.isoformat(), "to": body.note, "reason": body.reason,
                                        "batch_id": body.batch_id, "idem_key": body.idem_key}.items() if v})
    s.add(d)
    s.flush()
    return draft_ops.confirm(s, d, who, today())


@app.post("/api/inventory/{op}")
def inventory(op: str, body: InventoryIn, s: Session = Depends(get_session), a: Actor = Depends(actor)):
    try:
        result = _inventory(s, op, body, a)
    except LedgerError as e:
        s.rollback()
        fail(e)
    react(s, f"{a.name}: {op}")
    return {"ok": True, "result": result}


class SyncOp(InventoryIn):
    op: str
    transfer_id: int | None = None  # for op 'transfer-receive'


class SyncIn(BaseModel):
    device_id: str
    ops: list[SyncOp] = Field(max_length=500)


def _offline_receipt(s: Session, op: SyncOp, a: Actor) -> str | None:
    """A delivery confirmed on a phone with no signal. Returns None if it was already confirmed."""
    t = s.get(Transfer, op.transfer_id or 0)
    if t is None:
        raise LedgerError("no such transfer")
    scoped_facility(a, t.recipient_id)
    if a.role == "rider":
        raise LedgerError("the receiving store confirms deliveries, not the rider")
    if t.status in ("completed", "disputed"):
        return None  # a delivery is received once; a replayed queue just reports it
    transfers.receive(s, t, op.quantity, min(op.on or today(), today()), f"{a.name} ({a.role})",
                      note="confirmed offline, synced later")
    return f"received {op.quantity} of {t.quantity} ({t.status})"


@app.post("/api/sync")
def sync(body: SyncIn, s: Session = Depends(get_session), a: Actor = Depends(actor)):
    """Replay a phone's offline queue in order. Each op is ok, duplicate (already applied) or conflict
    (e.g. another phone already issued the last units). Conflicts are reported, never silently applied."""
    results = []
    for op in body.ops:
        if not op.idem_key:
            results.append({"idem_key": None, "status": "conflict", "detail": "offline ops need an idem_key"})
            continue
        if s.scalar(select(Event.id).where(Event.idem_key == op.idem_key)) is not None:
            results.append({"idem_key": op.idem_key, "status": "duplicate", "detail": "already applied"})
            continue
        sp = s.begin_nested()
        try:
            if op.op == "transfer-receive":
                detail = _offline_receipt(s, op, a)
                if detail is None:
                    sp.rollback()
                    results.append({"idem_key": op.idem_key, "status": "duplicate",
                                    "detail": "this delivery was already confirmed"})
                    continue
            else:
                detail = _inventory(s, op.op, op, a)
            sp.commit()
            results.append({"idem_key": op.idem_key, "status": "ok", "detail": detail})
        except (LedgerError, HTTPException) as e:
            sp.rollback()
            results.append({"idem_key": op.idem_key, "status": "conflict",
                            "detail": getattr(e, "detail", None) or str(e)})
    s.add(AuditEntry(actor=f"{a.name} ({a.role})", action="sync",
                     detail=f"device {body.device_id}: " + ", ".join(
                         f"{k} {sum(r['status'] == k for r in results)}" for k in ("ok", "duplicate", "conflict"))))
    react(s, f"{a.name} synced {len(body.ops)} offline entries")
    return {"results": results}


@app.get("/api/ledger/events")
def events(facility_id: str | None = None, item_id: str | None = None, limit: int = 100,
           s: Session = Depends(get_session), a: Actor = Depends(actor)):
    fid = scoped_facility(a, facility_id) if (facility_id or a.role != "coordinator") else None
    q = select(Event).order_by(Event.id.desc()).limit(min(limit, 500))
    if fid:
        q = q.where(Event.facility_id == fid)
    if item_id:
        q = q.where(Event.item_id == item_id)
    return [{"id": e.id, "kind": e.kind, "facility_id": e.facility_id, "item_id": e.item_id,
             "on": e.on.isoformat(), "actor": e.actor, "note": e.note, "quantity": e.quantity,
             "reversed": e.reversed, "reverses_id": e.reverses_id, "transfer_id": e.transfer_id,
             "postings": [{"facility_id": p.facility_id, "batch_id": p.batch_id, "bucket": p.bucket,
                           "qty": p.qty} for p in e.postings]} for e in s.scalars(q)]


class ReverseIn(BaseModel):
    reason: str = Field(min_length=3)


@app.post("/api/ledger/events/{eid}/reverse")
def reverse_event(eid: int, body: ReverseIn, s: Session = Depends(get_session), a: Actor = Depends(actor)):
    ev = s.get(Event, eid) or fail(LookupError("no such entry"))
    scoped_facility(a, ev.facility_id)
    if a.role not in ("pharmacist", "coordinator"):
        raise HTTPException(403, "only a pharmacist or coordinator can reverse an entry")
    try:
        rev = ledger.reverse(s, eid, today(), f"{a.name} ({a.role})", body.reason)
    except LedgerError as e:
        s.rollback()
        fail(e)
    s.add(AuditEntry(actor=f"{a.name} ({a.role})", action="reverse", detail=f"#{eid}: {body.reason}"))
    react(s, f"{a.name} reversed #{eid}")
    return {"reversal_id": rev.id}


# --- chat -----------------------------------------------------------------------------

class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    facility_id: str | None = None


@app.post("/api/chat")
def chat_message(body: ChatIn, s: Session = Depends(get_session), a: Actor = Depends(actor)):
    fid = scoped_facility(a, body.facility_id)
    out = chat.respond(s, fid, body.text, today(), actor=a.name)
    s.commit()
    return out


MAX_UPLOAD = 8 * 1024 * 1024


@app.post("/api/chat/photo")
async def chat_photo(file: UploadFile = File(...), facility_id: str | None = None,
                     s: Session = Depends(get_session), a: Actor = Depends(actor)):
    fid = scoped_facility(a, facility_id)
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "photo is larger than 8 MB")
    if not (file.content_type or "").startswith("image/"):
        raise HTTPException(415, "send a photo")
    try:
        out = chat.read_bin_card(s, fid, base64.b64encode(data).decode(), file.content_type, today())
    except llm.LLMUnavailable as e:
        raise HTTPException(503, f"reading photos needs a model key ({e})")
    s.commit()
    return out


@app.post("/api/chat/voice")
async def chat_voice(file: UploadFile = File(...), facility_id: str | None = None,
                     s: Session = Depends(get_session), a: Actor = Depends(actor)):
    fid = scoped_facility(a, facility_id)
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "voice note is larger than 8 MB")
    try:
        text = llm.transcribe(data, file.filename or "note.webm")
    except llm.LLMUnavailable as e:
        raise HTTPException(503, str(e))
    out = chat.respond(s, fid, text, today(), actor=a.name)
    s.commit()
    return {"transcript": text, **out}


def message_dict(s: Session, m: Message, a: Actor) -> dict:
    ds = [s.get(Draft, x["draft_id"]) for x in m.actions if "draft_id" in x]
    ps = [s.get(Proposal, x["proposal_id"]) for x in m.actions if "proposal_id" in x]
    ts = [s.get(Transfer, x["transfer_id"]) for x in m.actions if "transfer_id" in x]
    return {"id": m.id, "role": m.role, "kind": m.kind, "text": m.text, "at": m.created_at.isoformat(),
            "drafts": [chat.draft_dict(s, d) for d in ds if d],
            "proposals": [{"id": p.id, "kind": p.kind, "title": p.title, "status": p.status,
                           "can_decide": _can_decide(a, p) and p.status == "pending",
                           "facility_id": p.facility_id, "item_id": p.item_id} for p in ps if p],
            "transfers": [{"id": t.id, "status": t.status, "quantity": t.quantity, "item": t.item_id}
                          for t in ts if t]}


@app.get("/api/chat")
def chat_history(facility_id: str | None = None, after: int = 0, s: Session = Depends(get_session),
                 a: Actor = Depends(actor)):
    """A facility's conversation. Pass after=<last id> to poll for what's new."""
    fid = scoped_facility(a, facility_id)
    q = select(Message).where(Message.facility_id == fid, Message.id > after).order_by(Message.id)
    msgs = s.scalars(q).all()[-60:]
    return [message_dict(s, m, a) for m in msgs]


@app.get("/api/agent/status")
def agent_status():
    return {**autopilot.STATE, "next_round_at": autopilot.next_round_at()}


@app.get("/api/agent/activity")
def agent_activity(limit: int = 25, s: Session = Depends(get_session), a: Actor = Depends(actor)):
    """What the agent has said on its own: alerts and transfer updates, newest first."""
    q = select(Message).where(Message.role == "agent", Message.kind != "chat").order_by(Message.id.desc())
    if a.role != "coordinator":
        q = q.where(Message.facility_id == a.facility_id)
    names = {f.id: f.name for f in s.scalars(select(Facility))}
    return [{**message_dict(s, m, a), "facility": names.get(m.facility_id, m.facility_id)}
            for m in s.scalars(q.limit(min(limit, 100)))]


@app.post("/api/drafts/{did}/{action}")
def draft_action(did: int, action: str, s: Session = Depends(get_session), a: Actor = Depends(actor)):
    d = s.get(Draft, did) or fail(LookupError("no such draft"))
    scoped_facility(a, d.facility_id)
    if a.role == "rider":
        raise HTTPException(403, "riders can't change store records")
    if action == "discard":
        if d.status != "draft":
            fail(LedgerError(f"draft is already {d.status}"))
        d.status = "discarded"
    elif action == "confirm":
        try:
            draft_ops.confirm(s, d, f"{a.name} ({a.role})", today())
        except LedgerError as e:
            s.rollback()
            fail(e)
    else:
        raise HTTPException(404, "unknown action")
    react(s, f"{a.name}: {action} {d.kind}")
    return chat.draft_dict(s, d)


# --- impact ---------------------------------------------------------------------------------

_impact_cache: dict = {}


@app.get("/api/impact")
def impact():
    """The 90-day replay across 10 worlds (simulated; computed once per server start)."""
    if "r" not in _impact_cache:
        from .simulate import replay
        _impact_cache["r"] = replay()
    return _impact_cache["r"]


# --- trust ------------------------------------------------------------------------------

@app.get("/api/ledger/verify")
def verify(s: Session = Depends(get_session)):
    return ledger.verify(s)


@app.get("/api/audit")
def audit(s: Session = Depends(get_session), a: Actor = Depends(actor)):
    rows = s.scalars(select(AuditEntry).order_by(AuditEntry.id.desc()).limit(200))
    return [{"at": r.at.isoformat(), "actor": r.actor, "action": r.action, "detail": r.detail} for r in rows]


@app.post("/api/admin/reset")
def admin_reset(x_reset_token: str | None = Header(None)):
    token = os.getenv("RESET_TOKEN")
    if token and x_reset_token != token:
        raise HTTPException(403, "bad reset token")
    bootstrap(force=True)
    return {"ok": True}


# --- the web app (built frontend), if present --------------------------------------------------

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if DIST.exists():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        f = DIST / path
        return FileResponse(f if path and f.is_file() else DIST / "index.html")
