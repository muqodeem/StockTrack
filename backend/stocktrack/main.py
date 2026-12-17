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
from .agent import chat, llm, planner  # noqa: E402
from .db import Base, SessionLocal, engine, get_session  # noqa: E402
from .insight import positions  # noqa: E402
from .ledger import LedgerError  # noqa: E402
from .models import AuditEntry, Draft, Facility, Item, Message, Proposal, Transfer  # noqa: E402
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
            planner.scan(s, today())
            s.commit()


@asynccontextmanager
async def lifespan(_app):
    bootstrap()
    yield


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


def fail(e: Exception):
    raise HTTPException(404 if isinstance(e, LookupError) else 409, str(e))


# --- network --------------------------------------------------------------------

@app.get("/api/status")
def status(s: Session = Depends(get_session)):
    p = llm.provider()
    return {"today": today().isoformat(), "model": p["model"] if p else None,
            "provider": p["name"] if p else None, "ledger": ledger.verify(s)}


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
    return [proposal_dict(s, p) for p in rows]


@app.post("/api/agent/scan")
def scan(s: Session = Depends(get_session), a: Actor = Depends(actor)):
    new = planner.scan(s, today())
    s.commit()
    return {"proposals": len(new)}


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
    s.commit()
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
    s.commit()
    return proposal_dict(s, p)


# --- transfers ------------------------------------------------------------------------

def transfer_dict(s: Session, t: Transfer) -> dict:
    it = s.get(Item, t.item_id)
    return {"id": t.id, "item": it.name, "unit": it.unit, "quantity": t.quantity, "status": t.status,
            "donor_id": t.donor_id, "donor": s.get(Facility, t.donor_id).name,
            "recipient_id": t.recipient_id, "recipient": s.get(Facility, t.recipient_id).name,
            "received_qty": t.received_qty, "created_on": t.created_on.isoformat()}


@app.get("/api/transfers")
def list_transfers(s: Session = Depends(get_session), a: Actor = Depends(actor)):
    q = select(Transfer).order_by(Transfer.id.desc())
    if a.role != "coordinator":
        q = q.where((Transfer.donor_id == a.facility_id) | (Transfer.recipient_id == a.facility_id))
    return [transfer_dict(s, t) for t in s.scalars(q)]


class ReceiveIn(BaseModel):
    received_qty: int = Field(ge=0)


@app.post("/api/transfers/{tid}/{action}")
def transfer_action(tid: int, action: str, body: ReceiveIn | None = None,
                    s: Session = Depends(get_session), a: Actor = Depends(actor)):
    t = s.get(Transfer, tid) or fail(LookupError("no such transfer"))
    who = f"{a.name} ({a.role})"
    at_donor = a.role == "coordinator" or a.facility_id == t.donor_id
    at_recipient = a.role == "coordinator" or a.facility_id == t.recipient_id
    try:
        if action == "dispatch" and at_donor and a.role != "storekeeper":
            transfers.dispatch(s, t, today(), who)
        elif action == "receive" and at_recipient:
            transfers.receive(s, t, body.received_qty if body else t.quantity, today(), who)
        elif action == "cancel" and (at_donor or at_recipient) and a.role in ("pharmacist", "coordinator"):
            transfers.cancel(s, t, today(), who)
        elif action in ("dispatch", "receive", "cancel"):
            raise HTTPException(403, f"your role can't {action} this transfer")
        else:
            raise HTTPException(404, "unknown action")
    except LedgerError as e:
        s.rollback()
        fail(e)
    s.add(AuditEntry(actor=who, action=f"transfer {action}", detail=f"#{t.id} {t.quantity} {t.item_id}"))
    s.commit()
    return transfer_dict(s, t)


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


@app.get("/api/chat")
def chat_history(facility_id: str | None = None, s: Session = Depends(get_session), a: Actor = Depends(actor)):
    fid = scoped_facility(a, facility_id)
    msgs = s.scalars(select(Message).where(Message.facility_id == fid).order_by(Message.id)).all()[-60:]
    out = []
    for m in msgs:
        ds = [s.get(Draft, x["draft_id"]) for x in m.actions]
        out.append({"id": m.id, "role": m.role, "text": m.text, "at": m.created_at.isoformat(),
                    "drafts": [chat.draft_dict(s, d) for d in ds if d]})
    return out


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
    s.commit()
    return chat.draft_dict(s, d)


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
