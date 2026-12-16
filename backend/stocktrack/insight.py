"""What the agent knows about each facility and item, derived from the ledger."""
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
import math

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import ON_HAND, RESERVED, Batch, Event, ExpectedDelivery, Facility, Item, Posting

DEMAND_WINDOW_DAYS = 42
DEMAND_HALF_LIFE_DAYS = 14
CONFIDENCE_HALF_LIFE_DAYS = 7
SAFETY_DAYS = 3          # cover we want beyond the next delivery
DONOR_KEEP_DAYS = 21     # a donor always keeps this many days of its own demand


@dataclass
class Position:
    facility_id: str
    item_id: str
    on_hand: int
    usable: int
    reserved: int
    demand_per_day: float
    days_of_stock: float | None
    next_delivery_in: int | None
    next_delivery_qty: int
    shortfall: int            # units needed to reach the next delivery plus safety days
    at_risk: int              # units projected to expire unused
    at_risk_value: float
    spare: int                # what the facility could give away and still keep DONOR_KEEP_DAYS
    confidence: float
    batches: list[dict] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.usable == 0 and self.demand_per_day > 0:
            return "stocked_out"
        if self.shortfall > 0:
            return "short"
        if self.at_risk > 0:
            return "expiring"
        return "ok"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["status"] = self.status
        d["days_of_stock"] = None if self.days_of_stock is None else round(self.days_of_stock, 1)
        d["demand_per_day"] = round(self.demand_per_day, 2)
        d["confidence"] = round(self.confidence, 2)
        return d


def confidence(last_count_on: date, today: date) -> float:
    """Trust in a stock figure halves every week since the last physical count."""
    return 0.5 ** (max((today - last_count_on).days, 0) / CONFIDENCE_HALF_LIFE_DAYS)


def _demand(s: Session, today: date) -> dict[tuple[str, str], float]:
    """Recency-weighted daily demand: issues plus unmet requests, so stockouts don't hide need."""
    start = today - timedelta(days=DEMAND_WINDOW_DAYS)
    issued = s.execute(
        select(Event.facility_id, Event.item_id, Event.on, func.sum(Posting.qty))
        .join(Posting, Posting.event_id == Event.id)
        .where(Event.kind == "issue", Posting.bucket == "consumed", Event.on > start, Event.on <= today)
        .group_by(Event.facility_id, Event.item_id, Event.on)
    ).all()
    unmet = s.execute(
        select(Event.facility_id, Event.item_id, Event.on, func.sum(Event.quantity))
        .where(Event.kind == "unmet", Event.on > start, Event.on <= today)
        .group_by(Event.facility_id, Event.item_id, Event.on)
    ).all()
    decay = math.log(2) / DEMAND_HALF_LIFE_DAYS
    weights = [math.exp(-decay * age) for age in range(DEMAND_WINDOW_DAYS)]
    total_w = sum(weights)
    out: dict[tuple[str, str], float] = defaultdict(float)
    for f, i, on, q in [*issued, *unmet]:
        age = (today - on).days
        if 0 <= age < DEMAND_WINDOW_DAYS:
            out[(f, i)] += weights[age] * float(q)
    return {k: v / total_w for k, v in out.items()}


def _projected_waste(batches: list[tuple[date, int]], rate: float, today: date) -> int:
    """Units that will still be on the shelf when their batch expires, using FEFO."""
    waste, consumed_until = 0, 0.0  # consumed_until = day offset by which earlier batches are used
    for expiry, qty in sorted(batches):
        days_left = (expiry - today).days
        start = consumed_until
        usable_days = max(days_left - start, 0)
        used = min(qty, rate * usable_days)
        waste += qty - int(round(used))
        consumed_until = start + (used / rate if rate > 0 else 0)
    return max(waste, 0)


def positions(s: Session, today: date, facility_id: str | None = None,
              item_id: str | None = None) -> list[Position]:
    items = {i.id: i for i in s.scalars(select(Item))}
    facilities = {f.id: f for f in s.scalars(select(Facility))}
    q = (select(Posting.facility_id, Posting.batch_id, Posting.bucket, func.sum(Posting.qty))
         .where(Posting.bucket.in_([ON_HAND, RESERVED]))
         .group_by(Posting.facility_id, Posting.batch_id, Posting.bucket))
    if facility_id:
        q = q.where(Posting.facility_id == facility_id)
    rows = s.execute(q).all()
    batches = {b.id: b for b in s.scalars(select(Batch))}
    demand = _demand(s, today)
    deliveries: dict[tuple[str, str], ExpectedDelivery] = {}
    for d in s.scalars(select(ExpectedDelivery).where(ExpectedDelivery.eta >= today).order_by(ExpectedDelivery.eta)):
        deliveries.setdefault((d.facility_id, d.item_id), d)

    stock: dict[tuple[str, str], dict] = defaultdict(lambda: {ON_HAND: defaultdict(int), RESERVED: 0})
    for f, bid, bucket, qty in rows:
        if not qty:
            continue
        b = batches[bid]
        key = (f, b.item_id)
        if bucket == ON_HAND:
            stock[key][ON_HAND][bid] += int(qty)
        else:
            stock[key][RESERVED] += int(qty)

    out = []
    for fid, fac in facilities.items():
        if facility_id and fid != facility_id:
            continue
        for iid, item in items.items():
            if item_id and iid != item_id:
                continue
            st = stock.get((fid, iid), {ON_HAND: {}, RESERVED: 0})
            rate = demand.get((fid, iid), 0.0)
            if not st[ON_HAND] and not st[RESERVED] and rate == 0:
                continue
            lots = [(batches[b].expiry, q, b) for b, q in st[ON_HAND].items() if q > 0]
            on_hand = sum(q for _, q, _ in lots)
            usable = sum(q for e, q, _ in lots if e > today)
            dlv = deliveries.get((fid, iid))
            horizon = ((dlv.eta - today).days if dlv else 14) + SAFETY_DAYS
            shortfall = max(int(math.ceil(rate * horizon - usable)), 0) if rate > 0 else 0
            live = [(e, q) for e, q, _ in lots if e > today]
            at_risk = _projected_waste(live, rate, today)
            spare = max(usable - at_risk - int(math.ceil(rate * DONOR_KEEP_DAYS)), 0) + at_risk
            out.append(Position(
                facility_id=fid, item_id=iid, on_hand=on_hand, usable=usable, reserved=st[RESERVED],
                demand_per_day=rate, days_of_stock=(usable / rate) if rate > 0 else None,
                next_delivery_in=(dlv.eta - today).days if dlv else None,
                next_delivery_qty=dlv.quantity if dlv else 0,
                shortfall=shortfall, at_risk=at_risk, at_risk_value=at_risk * item.unit_cost,
                spare=min(spare, usable), confidence=confidence(fac.last_count_on, today),
                batches=[{"batch_id": b, "lot": batches[b].lot, "expiry": e.isoformat(), "qty": q}
                         for e, q, b in sorted(lots)],
            ))
    return out
