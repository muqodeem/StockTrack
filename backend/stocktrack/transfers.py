"""Transfer lifecycle.

    requested ──approve──► reserved ──dispatch──► dispatched ──receive──► completed
        │                     │                                   └──(short)──► disputed ──resolve──► completed
        └──reject──► rejected └──cancel──► cancelled

A request moves no stock. The donor pharmacist's approval reserves units at
once, so they can't be promised twice. Dispatch of a cold-chain item needs a
confirmed cold box. Units stay in transit, usable at neither end, until the
recipient confirms what arrived. A short receipt posts the gap to 'loss' and
opens a dispute, so the ledger still balances while people sort it out.
"""
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from .ledger import LedgerError, fefo, record
from .models import (
    IN_TRANSIT, LOSS, ON_HAND, RESERVED, Batch, Event, Facility, Item, Posting, Transfer, utcnow,
)
from .safety import item_blocked


def _log(t: Transfer, status: str, by: str, note: str = "") -> None:
    t.status = status
    t.history = [*t.history, {"status": status, "at": utcnow().isoformat(timespec="seconds"), "by": by,
                              "note": note}]


def _check(s: Session, item_id: str, donor_id: str, recipient_id: str, qty: int) -> None:
    item = s.get(Item, item_id)
    if item is None:
        raise LedgerError("no such item")
    if (why := item_blocked(item)):
        raise LedgerError(why)
    if donor_id == recipient_id:
        raise LedgerError("donor and recipient are the same facility")
    if qty <= 0:
        raise LedgerError("quantity must be positive")
    if s.get(Facility, donor_id) is None or s.get(Facility, recipient_id) is None:
        raise LedgerError("no such facility")


def request(s: Session, *, item_id, donor_id, recipient_id, qty, on: date, actor: str,
            proposal_id: int | None = None) -> Transfer:
    """The recipient asks. Nothing moves until the donor approves."""
    _check(s, item_id, donor_id, recipient_id, qty)
    t = Transfer(item_id=item_id, donor_id=donor_id, recipient_id=recipient_id, quantity=qty,
                 status="requested", created_on=on, requested_by=actor, proposal_id=proposal_id, history=[])
    s.add(t)
    _log(t, "requested", actor)
    s.flush()
    return t


def approve(s: Session, t: Transfer, on: date, actor: str) -> Transfer:
    """The donor pharmacist verifies and approves: units are reserved immediately."""
    if t.status != "requested":
        raise LedgerError(f"transfer is {t.status}, only requested transfers can be approved")
    _check(s, t.item_id, t.donor_id, t.recipient_id, t.quantity)
    lines = []
    for bid, q in fefo(s, t.donor_id, t.item_id, t.quantity, on):
        lines += [(t.donor_id, bid, ON_HAND, -q), (t.donor_id, bid, RESERVED, q)]
    record(s, kind="reserve", facility_id=t.donor_id, item_id=t.item_id, on=on, lines=lines, actor=actor,
           transfer_id=t.id, idem_key=f"transfer-{t.id}-reserve", note=f"for {t.recipient_id}")
    _log(t, "reserved", actor, "approved and reserved")
    return t


def create(s: Session, *, item_id, donor_id, recipient_id, qty, on: date, actor: str,
           proposal_id: int | None = None, idem_key: str | None = None) -> Transfer:
    """Request and approve in one step (the donor's own pharmacist approved the agent's proposal)."""
    t = request(s, item_id=item_id, donor_id=donor_id, recipient_id=recipient_id, qty=qty, on=on,
                actor=actor, proposal_id=proposal_id)
    return approve(s, t, on, actor)


def reject(s: Session, t: Transfer, actor: str, reason: str = "") -> Transfer:
    if t.status != "requested":
        raise LedgerError(f"transfer is {t.status}, only requested transfers can be rejected")
    t.note = reason
    _log(t, "rejected", actor, reason)
    return t


def _held(s: Session, t: Transfer, bucket: str, facility_id: str) -> dict[str, int]:
    """Units this transfer currently holds in one bucket, by batch."""
    rows = s.execute(
        select(Posting.batch_id, Posting.qty).join(Event, Event.id == Posting.event_id)
        .where(Event.transfer_id == t.id, Posting.bucket == bucket, Posting.facility_id == facility_id)
    ).all()
    out: dict[str, int] = {}
    for b, q in rows:
        out[b] = out.get(b, 0) + q
    return {b: q for b, q in out.items() if q}


def dispatch(s: Session, t: Transfer, on: date, actor: str, cold_box_confirmed: bool = False) -> Transfer:
    if t.status != "reserved":
        raise LedgerError(f"transfer is {t.status}, cannot dispatch")
    item = s.get(Item, t.item_id)
    if item.cold_chain and not (cold_box_confirmed or t.cold_box_confirmed):
        raise LedgerError(f"{item.name} needs a cold box: confirm it is packed at 2–8 °C before dispatch")
    t.cold_box_confirmed = t.cold_box_confirmed or cold_box_confirmed
    lines = []
    for bid, q in _held(s, t, RESERVED, t.donor_id).items():
        lines += [(t.donor_id, bid, RESERVED, -q), (t.recipient_id, bid, IN_TRANSIT, q)]
    record(s, kind="dispatch", facility_id=t.donor_id, item_id=t.item_id, on=on, lines=lines, actor=actor,
           transfer_id=t.id, idem_key=f"transfer-{t.id}-dispatch")
    _log(t, "dispatched", actor, "cold box confirmed" if item.cold_chain else "")
    return t


def receive(s: Session, t: Transfer, received_qty: int, on: date, actor: str, note: str = "") -> Transfer:
    """The recipient confirms what arrived. Anything missing goes to 'loss' and opens a dispute."""
    if t.status != "dispatched":
        raise LedgerError(f"transfer is {t.status}, cannot receive")
    if not 0 <= received_qty <= t.quantity:
        raise LedgerError("received quantity must be between 0 and the quantity sent")
    held = _held(s, t, IN_TRANSIT, t.recipient_id)
    order = sorted(held, key=lambda b: s.get(Batch, b).expiry)
    left, lines = received_qty, []
    for bid in order:
        got = min(held[bid], left)
        left -= got
        lines += [(t.recipient_id, bid, IN_TRANSIT, -held[bid]), (t.recipient_id, bid, ON_HAND, got)]
        if held[bid] - got:
            lines.append((t.recipient_id, bid, LOSS, held[bid] - got))
    short = t.quantity - received_qty
    record(s, kind="arrive", facility_id=t.recipient_id, item_id=t.item_id, on=on, lines=lines, actor=actor,
           transfer_id=t.id, idem_key=f"transfer-{t.id}-arrive",
           note=f"short by {short}" if short else "")
    t.received_qty = received_qty
    if short:
        t.note = note or f"{short} missing on arrival"
        _log(t, "disputed", actor, t.note)
    else:
        _log(t, "completed", actor, note)
    return t


def resolve(s: Session, t: Transfer, actor: str, note: str) -> Transfer:
    """A coordinator closes a dispute. The loss already sits in the ledger; this records the outcome."""
    if t.status != "disputed":
        raise LedgerError(f"transfer is {t.status}, nothing to resolve")
    _log(t, "completed", actor, f"dispute resolved: {note}")
    return t


def cancel(s: Session, t: Transfer, on: date, actor: str) -> Transfer:
    if t.status == "requested":
        _log(t, "cancelled", actor)
        return t
    if t.status != "reserved":
        raise LedgerError(f"transfer is {t.status}; once dispatched it can only be received")
    lines = []
    for bid, q in _held(s, t, RESERVED, t.donor_id).items():
        lines += [(t.donor_id, bid, RESERVED, -q), (t.donor_id, bid, ON_HAND, q)]
    record(s, kind="release", facility_id=t.donor_id, item_id=t.item_id, on=on, lines=lines, actor=actor,
           transfer_id=t.id, idem_key=f"transfer-{t.id}-release")
    _log(t, "cancelled", actor, "reservation released")
    return t
