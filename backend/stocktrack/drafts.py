"""Turning a confirmed draft into ledger events.

The agent only ever writes drafts. This module is the one place that turns
a draft into real stock movement, and only after a person confirms it.
"""
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import ledger
from .insight import positions
from .ledger import LedgerError
from .models import AuditEntry, Batch, Draft, Facility, Item, Proposal
from .safety import find_donors, item_blocked


def find_item(s: Session, text: str) -> Item | None:
    """Match free text ('oxy', 'malaria test kit', 'Coartem') to an item."""
    t = text.lower().strip()
    items = list(s.scalars(select(Item)))
    for it in items:
        if t == it.id or t == it.name.lower():
            return it
    best, best_len = None, 0
    for it in items:
        for alias in [it.id, *it.aliases]:
            if alias in t and len(alias) > best_len:
                best, best_len = it, len(alias)
    if best:
        return best
    for it in items:  # 'oxytocin injection' -> first word of the name
        if it.name.lower().split()[0] in t:
            return it
    return None


def _receive_batch(s: Session, item: Item, lot: str | None, expiry: date | None, today: date) -> Batch:
    lot = (lot or f"RCV{today:%y%m%d}").upper()
    bid = f"{item.id}-{lot}"
    b = s.get(Batch, bid)
    if b is None:
        b = Batch(id=bid, item_id=item.id, lot=lot, expiry=expiry or today + timedelta(days=365))
        s.add(b)
        s.flush()
    return b


def confirm(s: Session, d: Draft, actor: str, today: date) -> str:
    if d.status != "draft":
        raise LedgerError(f"draft is already {d.status}")
    item = s.get(Item, d.item_id)
    key = d.detail.get("idem_key") or f"draft-{d.id}"
    on = date.fromisoformat(d.detail["on"]) if d.detail.get("on") else today
    if d.quantity < 0 or (d.quantity == 0 and d.kind != "count"):
        raise LedgerError("quantity must be positive")
    if d.kind == "issue":
        ledger.issue(s, d.facility_id, d.item_id, d.quantity, on, actor=actor, idem_key=key,
                     note=d.detail.get("to", ""))
        result = f"Recorded: issued {d.quantity} {item.unit} of {item.name}"
    elif d.kind == "unmet":
        ledger.unmet(s, d.facility_id, d.item_id, d.quantity, on, actor=actor, idem_key=key,
                     note=d.detail.get("to", ""))
        result = f"Recorded: {d.quantity} {item.unit} of {item.name} requested but not available"
    elif d.kind == "receive":
        exp = d.detail.get("expiry")
        b = _receive_batch(s, item, d.detail.get("lot"), date.fromisoformat(exp) if exp else None, today)
        if b.expiry <= today:
            raise LedgerError(f"batch {b.lot} expired on {b.expiry}; it can't go on the shelf")
        ledger.receive(s, d.facility_id, b, d.quantity, on, actor=actor, idem_key=key)
        result = f"Recorded: received {d.quantity} {item.unit} of {item.name} (lot {b.lot}, expires {b.expiry})"
    elif d.kind == "count":
        # A total count: keep the latest-expiring stock, the gap comes off the earliest batches.
        bal = ledger.batch_balances(s, d.facility_id, d.item_id)
        batches = sorted(s.scalars(select(Batch).where(Batch.id.in_(bal))), key=lambda b: b.expiry,
                         reverse=True)
        left, counted = d.quantity, {}
        for b in batches:
            counted[b.id] = min(bal[b.id], left)
            left -= counted[b.id]
        if left > 0:
            if batches:
                counted[batches[0].id] += left
            else:
                b = _receive_batch(s, item, "FOUND", None, today)
                counted[b.id] = left
        ledger.count(s, d.facility_id, d.item_id, counted, today, actor=actor, idem_key=key)
        s.get(Facility, d.facility_id).last_count_on = today
        diff = d.quantity - sum(bal.values())
        result = (f"Count recorded: {d.quantity} {item.unit} of {item.name}"
                  + (f" ({'+' if diff > 0 else ''}{diff} vs. the ledger)" if diff else ", matches the ledger"))
    elif d.kind == "write_off":
        reason = d.detail.get("reason", "damaged")
        ledger.write_off(s, d.facility_id, d.item_id, d.quantity, on, reason=reason,
                         batch_id=d.detail.get("batch_id"), actor=actor, idem_key=key)
        result = f"Written off: {d.quantity} {item.unit} of {item.name} ({reason})"
    elif d.kind == "request":
        result = request_stock(s, d.facility_id, item, d.quantity, actor, today)
    else:
        raise LedgerError(f"unknown draft kind {d.kind}")
    d.status, d.result = "confirmed", result
    s.add(AuditEntry(actor=actor, action=f"confirm {d.kind}", detail=result))
    return result


def request_stock(s: Session, facility_id: str, item: Item, qty: int, actor: str, today: date) -> str:
    """Ask the network for stock: the agent drafts a transfer for donors to approve, or escalates."""
    rec = s.get(Facility, facility_id)
    if (why := item_blocked(item)):
        p = Proposal(kind="escalate", facility_id=facility_id, item_id=item.id, urgency=1,
                     title=f"Order {qty} {item.unit} of {item.name} for {rec.name}",
                     rationale=f"{why[0].upper() + why[1:]}. Requested by {actor}.",
                     plan={"lines": [{"facility_id": facility_id, "facility_name": rec.name, "qty": qty}],
                           "total": qty, "requested_by": actor}, evidence={"reason": why})
        s.add(p)
        return f"{item.name} can't be moved between facilities, so I raised an order request instead"
    pos = {p.facility_id: p for p in positions(s, today, item_id=item.id)}
    mine = pos.get(facility_id)
    rate = mine.demand_per_day if mine else 0.0
    eligible, ruled_out, _ = find_donors(item, rec, qty, rate, list(s.scalars(select(Facility))), pos, today)
    if not eligible:
        top = "; ".join(f"{c.donor_name}: {c.reason}" for c in ruled_out[:3])
        s.add(Proposal(kind="escalate", facility_id=facility_id, item_id=item.id, urgency=1,
                       title=f"Order {qty} {item.unit} of {item.name} for {rec.name}",
                       rationale=f"No facility can safely spare it ({top}). Requested by {actor}.",
                       plan={"lines": [{"facility_id": facility_id, "facility_name": rec.name, "qty": qty}],
                             "total": qty, "requested_by": actor}, evidence={}))
        return f"No one nearby can safely spare {item.name}, so I raised an order request"
    legs, need = [], qty
    for c in eligible:
        if need <= 0:
            break
        take = min(c.offer, need)
        legs.append({"donor_id": c.donor_id, "donor_name": c.donor_name, "qty": take, "minutes": c.minutes,
                     "rescues": min(c.rescues, take), "why": c.why, "score": c.score})
        need -= take
    moved = qty - need
    names = " and ".join(l["donor_name"] for l in legs)
    s.add(Proposal(kind="transfer", facility_id=facility_id, item_id=item.id, urgency=1,
                   title=f"Move {moved} {item.unit} of {item.name} to {rec.name}",
                   rationale=f"Requested by {actor} at {rec.name}. {names} can send {moved} {item.unit}.",
                   plan={"legs": legs, "need": qty, "covered": moved, "requested_by": actor},
                   evidence={"eligible": [{"donor_id": c.donor_id, "donor_name": c.donor_name,
                                           "offer": c.offer, "score": c.score, "why": c.why} for c in eligible],
                             "ruled_out": [{"donor_id": c.donor_id, "donor_name": c.donor_name,
                                            "reason": c.reason, "minutes": c.minutes} for c in ruled_out]}))
    return f"Asked {names} for {moved} {item.unit}; they'll be asked to approve" + (
        f". {need} more couldn't be found nearby" if need else "")
