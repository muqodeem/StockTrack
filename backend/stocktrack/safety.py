"""Hard rules the agent can never override, then a transparent ranking.

Every donor is either eligible (with a score and the reasons behind it) or
ruled out (with the first rule it failed). Nothing is hidden.
"""
from dataclasses import dataclass, field
from datetime import date
import math

from .insight import Position
from .models import Facility, Item

ROAD_SPEED_KMH = 22          # Lagos traffic, door to door
ROAD_FACTOR = 1.35           # roads are not straight lines
MAX_COLD_CHAIN_MINUTES = 90  # a validated cold box holds well beyond this
MAX_MINUTES = 150
MIN_CONFIDENCE = 0.35        # figures older than ~10 days without a count are not trusted


def travel_minutes(a: Facility, b: Facility) -> int:
    r = 6371.0
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp, dl = p2 - p1, math.radians(b.lon - a.lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    km = 2 * r * math.asin(math.sqrt(h)) * ROAD_FACTOR
    return int(round(km / ROAD_SPEED_KMH * 60)) + 10


@dataclass
class Candidate:
    donor_id: str
    donor_name: str
    eligible: bool
    reason: str
    minutes: int
    offer: int = 0
    rescues: int = 0          # units that would otherwise expire at the donor
    score: float = 0.0
    why: list[str] = field(default_factory=list)


def item_blocked(item: Item) -> str | None:
    if item.controlled:
        return f"{item.name} is a controlled medicine and is never moved between facilities"
    return None


def assess(item: Item, recipient: Facility, need: int, recipient_rate: float,
           donor: Facility, pos: Position | None, today: date) -> Candidate:
    minutes = travel_minutes(donor, recipient)
    c = Candidate(donor.id, donor.name, False, "", minutes)

    def no(reason: str) -> Candidate:
        c.reason = reason
        return c

    if donor.licence_valid_until < today:
        return no(f"pharmacy premises licence lapsed on {donor.licence_valid_until:%d %b %Y}")
    if pos is None or pos.usable == 0:
        return no("has none in stock")
    if item.cold_chain and not donor.cold_chain:
        return no("no cold storage, so its stock can't be trusted")
    if item.cold_chain and not recipient.cold_chain:
        return no("recipient has no cold storage")
    if item.cold_chain and minutes > MAX_COLD_CHAIN_MINUTES:
        return no(f"{minutes} min away, too far for a cold-chain run")
    if minutes > MAX_MINUTES:
        return no(f"{minutes} min away, too far")
    if pos.confidence < MIN_CONFIDENCE:
        days = round(math.log(pos.confidence, 0.5) * 7) if pos.confidence > 0 else 99
        return no(f"last counted {days} days ago, figure not trusted until recounted")
    if pos.shortfall > 0:
        return no("is short itself")
    if pos.spare <= 0:
        return no(f"needs all {pos.usable} for its own patients")

    # Only batches the recipient can use before they expire.
    usable_spare = 0
    for b in pos.batches:
        days_left = (date.fromisoformat(b["expiry"]) - today).days
        days_to_use = min(b["qty"], need) / recipient_rate if recipient_rate > 0 else 999
        if days_left > days_to_use + 2:
            usable_spare += b["qty"]
    offer = min(pos.spare, usable_spare, need)
    if offer <= 0:
        return no("spare stock expires before the recipient could use it")

    c.eligible, c.offer = True, offer
    c.rescues = min(pos.at_risk, offer)
    cover = offer / need
    c.score = round(50 * cover + 30 * (c.rescues / offer) + 20 * max(0.0, 1 - minutes / MAX_MINUTES)
                    + 10 * pos.confidence, 1)
    c.why.append(f"can spare {offer} and still keep 3 weeks for itself")
    if c.rescues:
        c.why.append(f"{c.rescues} of them would otherwise expire unused")
    c.why.append(f"{minutes} min away")
    c.why.append(f"counted {'recently' if pos.confidence > 0.7 else 'within ten days'}")
    return c


def find_donors(item: Item, recipient: Facility, need: int, recipient_rate: float,
                facilities: list[Facility], pos_by_fac: dict[str, Position], today: date):
    blocked = item_blocked(item)
    if blocked:
        return [], [], blocked
    cands = [assess(item, recipient, need, recipient_rate, f, pos_by_fac.get(f.id), today)
             for f in facilities if f.id != recipient.id]
    eligible = sorted([c for c in cands if c.eligible], key=lambda c: -c.score)
    ruled_out = sorted([c for c in cands if not c.eligible], key=lambda c: c.minutes)
    return eligible, ruled_out, None
