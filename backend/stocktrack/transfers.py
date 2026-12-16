"""Transfer lifecycle: reserved -> dispatched -> received (or cancelled).

Approving a transfer reserves the donor's units at once, so they cannot be
promised twice. They stay in transit, unusable at both ends, until the
recipient confirms what actually arrived.
"""
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from .ledger import LedgerError, batch_balances, fefo, record
from .models import IN_TRANSIT, ON_HAND, RESERVED, VARIANCE, Item, Transfer
from .safety import item_blocked


def create(s: Session, *, item_id, donor_id, recipient_id, qty, on: date, actor: str,
           idem_key: str | None = None) -> Transfer:
    item = s.get(Item, item_id)
    if (why := item_blocked(item)):
        raise LedgerError(why)
    if donor_id == recipient_id:
        raise LedgerError("donor and recipient are the same facility")
    t = Transfer(item_id=item_id, donor_id=donor_id, recipient_id=recipient_id, quantity=qty,
                 status="reserved", created_on=on)
    s.add(t)
    s.flush()
    lines = []
    for bid, q in fefo(s, donor_id, item_id, qty, on):
        lines += [(donor_id, bid, ON_HAND, -q), (donor_id, bid, RESERVED, q)]
    record(s, kind="reserve", facility_id=donor_id, item_id=item_id, on=on, lines=lines,
           actor=actor, transfer_id=t.id, idem_key=idem_key, note=f"for {recipient_id}")
    return t


def _reserved_batches(s: Session, t: Transfer) -> dict[str, int]:
    """Batches reserved for this transfer (not other transfers at the same donor)."""
    from .models import Event, Posting
    rows = s.execute(
        select(Posting.batch_id, Posting.qty).join(Event, Event.id == Posting.event_id)
        .where(Event.transfer_id == t.id, Posting.bucket == RESERVED, Posting.facility_id == t.donor_id)
    ).all()
    out: dict[str, int] = {}
    for b, q in rows:
        out[b] = out.get(b, 0) + q
    return {b: q for b, q in out.items() if q}


def dispatch(s: Session, t: Transfer, on: date, actor: str) -> Transfer:
    if t.status != "reserved":
        raise LedgerError(f"transfer is {t.status}, cannot dispatch")
    lines = []
    for bid, q in _reserved_batches(s, t).items():
        lines += [(t.donor_id, bid, RESERVED, -q), (t.recipient_id, bid, IN_TRANSIT, q)]
    record(s, kind="dispatch", facility_id=t.donor_id, item_id=t.item_id, on=on, lines=lines,
           actor=actor, transfer_id=t.id)
    t.status = "dispatched"
    return t


def receive(s: Session, t: Transfer, received_qty: int, on: date, actor: str) -> Transfer:
    if t.status != "dispatched":
        raise LedgerError(f"transfer is {t.status}, cannot receive")
    if not 0 <= received_qty <= t.quantity:
        raise LedgerError("received quantity must be between 0 and the quantity sent")
    in_transit = batch_balances(s, t.recipient_id, t.item_id, IN_TRANSIT)
    # Units from this transfer, earliest expiry first; any shortfall is a loss in transit.
    from .models import Batch
    sent = {}
    from .models import Event, Posting
    for b, q in s.execute(select(Posting.batch_id, Posting.qty).join(Event, Event.id == Posting.event_id)
                          .where(Event.transfer_id == t.id, Event.kind == "dispatch",
                                 Posting.bucket == IN_TRANSIT)).all():
        sent[b] = min(q, in_transit.get(b, 0))
    order = sorted(sent, key=lambda b: s.get(Batch, b).expiry)
    left, lines = received_qty, []
    for bid in order:
        got = min(sent[bid], left)
        lost = sent[bid] - got
        left -= got
        lines += [(t.recipient_id, bid, IN_TRANSIT, -sent[bid]), (t.recipient_id, bid, ON_HAND, got)]
        if lost:
            lines.append((t.recipient_id, bid, VARIANCE, lost))
    record(s, kind="arrive", facility_id=t.recipient_id, item_id=t.item_id, on=on, lines=lines,
           actor=actor, transfer_id=t.id,
           note="" if received_qty == t.quantity else f"short by {t.quantity - received_qty}")
    t.status, t.received_qty = "received", received_qty
    return t


def cancel(s: Session, t: Transfer, on: date, actor: str) -> Transfer:
    if t.status != "reserved":
        raise LedgerError(f"transfer is {t.status}, only reserved transfers can be cancelled")
    lines = []
    for bid, q in _reserved_batches(s, t).items():
        lines += [(t.donor_id, bid, RESERVED, -q), (t.donor_id, bid, ON_HAND, q)]
    record(s, kind="release", facility_id=t.donor_id, item_id=t.item_id, on=on, lines=lines,
           actor=actor, transfer_id=t.id)
    t.status = "cancelled"
    return t
