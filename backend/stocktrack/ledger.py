"""Double-entry stock ledger.

Each operation writes one Event whose Postings sum to zero for every batch.
Balances are derived, never stored. Idempotency keys make retries and offline
replays safe: the same key twice records the event once.
"""
from collections import defaultdict
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import (
    CONSUMED, DAMAGED, EXPIRED, IN_TRANSIT, ON_HAND, PHYSICAL, RESERVED, SUPPLIER, VARIANCE,
    Batch, Event, Posting,
)


class LedgerError(ValueError):
    pass


def _existing(s: Session, idem_key: str | None) -> Event | None:
    if not idem_key:
        return None
    return s.scalar(select(Event).where(Event.idem_key == idem_key))


def record(
    s: Session, *, kind: str, facility_id: str, item_id: str, on: date,
    lines: list[tuple[str, str, str, int]], actor: str = "system",
    idem_key: str | None = None, note: str = "", transfer_id: int | None = None,
    quantity: int = 0, flush: bool = True,
) -> tuple[Event, bool]:
    """Write a balanced event. lines = (facility_id, batch_id, bucket, qty).

    Returns (event, created). created is False when the idempotency key was seen before.
    """
    if (prior := _existing(s, idem_key)) is not None:
        return prior, False
    per_batch: dict[str, int] = defaultdict(int)
    for _, batch_id, _, qty in lines:
        per_batch[batch_id] += qty
    if any(v != 0 for v in per_batch.values()):
        raise LedgerError(f"unbalanced {kind} event: {dict(per_batch)}")
    ev = Event(kind=kind, facility_id=facility_id, item_id=item_id, on=on, actor=actor,
               idem_key=idem_key, note=note, transfer_id=transfer_id, quantity=quantity)
    ev.postings = [Posting(facility_id=f, batch_id=b, bucket=k, qty=q) for f, b, k, q in lines if q]
    s.add(ev)
    if flush:
        s.flush()
    return ev, True


def batch_balances(s: Session, facility_id: str, item_id: str, bucket: str = ON_HAND) -> dict[str, int]:
    """{batch_id: qty} in one bucket at one facility, zero balances dropped."""
    rows = s.execute(
        select(Posting.batch_id, func.sum(Posting.qty))
        .join(Batch, Batch.id == Posting.batch_id)
        .where(Posting.facility_id == facility_id, Posting.bucket == bucket, Batch.item_id == item_id)
        .group_by(Posting.batch_id)
    ).all()
    return {b: int(q) for b, q in rows if q}


def fefo(s: Session, facility_id: str, item_id: str, qty: int, on: date,
         bucket: str = ON_HAND) -> list[tuple[str, int]]:
    """Pick usable batches, first expiry first out. Raises if there is not enough."""
    bal = batch_balances(s, facility_id, item_id, bucket)
    batches = {b.id: b for b in s.scalars(select(Batch).where(Batch.id.in_(bal)))}
    picks, need = [], qty
    for bid in sorted(bal, key=lambda b: batches[b].expiry):
        if batches[bid].expiry <= on or need <= 0:
            continue
        take = min(bal[bid], need)
        picks.append((bid, take))
        need -= take
    if need > 0:
        raise LedgerError(f"only {qty - need} usable {item_id} at {facility_id}, {qty} needed")
    return picks


# --- operations -------------------------------------------------------------

def receive(s, facility_id, batch: Batch, qty, on, **kw):
    if qty <= 0:
        raise LedgerError("quantity must be positive")
    return record(s, kind="receive", facility_id=facility_id, item_id=batch.item_id, on=on,
                  lines=[(facility_id, batch.id, SUPPLIER, -qty), (facility_id, batch.id, ON_HAND, qty)], **kw)


def issue(s, facility_id, item_id, qty, on, **kw):
    if qty <= 0:
        raise LedgerError("quantity must be positive")
    if (prior := _existing(s, kw.get("idem_key"))) is not None:
        return prior, False
    lines = []
    for bid, q in fefo(s, facility_id, item_id, qty, on):
        lines += [(facility_id, bid, ON_HAND, -q), (facility_id, bid, CONSUMED, q)]
    return record(s, kind="issue", facility_id=facility_id, item_id=item_id, on=on, lines=lines, **kw)


def unmet(s, facility_id, item_id, qty, on, **kw):
    """Demand that could not be served. Moves no stock but feeds the forecast."""
    return record(s, kind="unmet", facility_id=facility_id, item_id=item_id, on=on, lines=[],
                  quantity=qty, **kw)


def expire_due(s, facility_id, item_id, on, **kw):
    """Move every expired batch still on the shelf to the expired bucket."""
    bal = batch_balances(s, facility_id, item_id)
    batches = s.scalars(select(Batch).where(Batch.id.in_(bal), Batch.expiry <= on)).all()
    lines = []
    for b in batches:
        lines += [(facility_id, b.id, ON_HAND, -bal[b.id]), (facility_id, b.id, EXPIRED, bal[b.id])]
    if not lines:
        return None, False
    return record(s, kind="expire", facility_id=facility_id, item_id=item_id, on=on, lines=lines, **kw)


def count(s, facility_id, item_id, counted: dict[str, int], on, **kw):
    """Physical count per batch. Differences go to variance."""
    bal = batch_balances(s, facility_id, item_id)
    lines = []
    for bid in set(bal) | set(counted):
        diff = counted.get(bid, 0) - bal.get(bid, 0)
        if diff:
            lines += [(facility_id, bid, ON_HAND, diff), (facility_id, bid, VARIANCE, -diff)]
    return record(s, kind="count", facility_id=facility_id, item_id=item_id, on=on, lines=lines, **kw)


def write_off(s, facility_id, item_id, qty, on, reason: str = "damaged", batch_id: str | None = None, **kw):
    """Damaged or expired stock leaves the shelf. Expired write-offs take expired batches first."""
    if qty <= 0:
        raise LedgerError("quantity must be positive")
    if reason not in ("damaged", "expired"):
        raise LedgerError("reason must be damaged or expired")
    if (prior := _existing(s, kw.get("idem_key"))) is not None:
        return prior, False
    bucket = DAMAGED if reason == "damaged" else EXPIRED
    bal = batch_balances(s, facility_id, item_id)
    if batch_id:
        if bal.get(batch_id, 0) < qty:
            raise LedgerError(f"batch has only {bal.get(batch_id, 0)} on the shelf")
        picks = [(batch_id, qty)]
    else:
        batches = sorted(s.scalars(select(Batch).where(Batch.id.in_(bal))), key=lambda b: b.expiry)
        picks, need = [], qty
        for b in batches:
            if need <= 0:
                break
            take = min(bal[b.id], need)
            picks.append((b.id, take))
            need -= take
        if need > 0:
            raise LedgerError(f"only {qty - need} on the shelf")
    lines = []
    for bid, q in picks:
        lines += [(facility_id, bid, ON_HAND, -q), (facility_id, bid, bucket, q)]
    return record(s, kind="write_off", facility_id=facility_id, item_id=item_id, on=on, lines=lines,
                  note=kw.pop("note", reason), **kw)


REVERSIBLE = {"receive", "issue", "write_off", "count", "unmet"}


def reverse(s: Session, event_id: int, on: date, actor: str, reason: str) -> Event:
    """Undo a mistaken entry with an equal and opposite event. Nothing is ever deleted."""
    ev = s.get(Event, event_id)
    if ev is None:
        raise LedgerError("no such event")
    if ev.kind not in REVERSIBLE:
        raise LedgerError(f"{ev.kind} events belong to a transfer; use the transfer's own actions")
    if ev.reversed:
        raise LedgerError("this entry was already reversed")
    lines = [(p.facility_id, p.batch_id, p.bucket, -p.qty) for p in ev.postings]
    # A reversal must not leave a physical balance negative (e.g. reversing a receipt already issued).
    for f, b, bucket, q in lines:
        if bucket in PHYSICAL and q < 0:
            have = int(s.scalar(select(func.coalesce(func.sum(Posting.qty), 0)).where(
                Posting.facility_id == f, Posting.batch_id == b, Posting.bucket == bucket)))
            if have + q < 0:
                raise LedgerError("can't reverse: some of those units have already been used")
    rev, _ = record(s, kind="reversal", facility_id=ev.facility_id, item_id=ev.item_id, on=on, lines=lines,
                    actor=actor, quantity=-ev.quantity, note=f"reverses #{ev.id}: {reason}")
    rev.reverses_id = ev.id
    ev.reversed = True
    return rev


# --- verification -----------------------------------------------------------

def verify(s: Session) -> dict:
    """Prove the ledger is sound: every event balances, no physical balance is negative."""
    unbalanced = s.execute(
        select(Posting.event_id, Posting.batch_id, func.sum(Posting.qty))
        .group_by(Posting.event_id, Posting.batch_id)
        .having(func.sum(Posting.qty) != 0)
    ).all()
    negative = s.execute(
        select(Posting.facility_id, Posting.batch_id, Posting.bucket, func.sum(Posting.qty))
        .where(Posting.bucket.in_(PHYSICAL))
        .group_by(Posting.facility_id, Posting.batch_id, Posting.bucket)
        .having(func.sum(Posting.qty) < 0)
    ).all()
    return {
        "events": s.scalar(select(func.count(Event.id))),
        "postings": s.scalar(select(func.count(Posting.id))),
        "network_total": int(s.scalar(select(func.coalesce(func.sum(Posting.qty), 0)))),
        "unbalanced_events": len(unbalanced),
        "negative_balances": len(negative),
        "ok": not unbalanced and not negative,
    }


__all__ = ["LedgerError", "record", "receive", "issue", "unmet", "expire_due", "count", "write_off", "reverse",
           "fefo", "batch_balances", "verify", "RESERVED", "IN_TRANSIT"]
