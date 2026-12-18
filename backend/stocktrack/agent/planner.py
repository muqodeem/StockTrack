"""The agent's scan: look at every shelf, decide what needs doing, draft it.

The planner is deterministic, so every proposal can be explained and tested.
The language model only talks to people (see chat.py); it never decides
what stock moves.
"""
from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..insight import Position, positions
from ..ledger import LedgerError
from ..models import AuditEntry, Facility, Item, Proposal, Transfer
from ..safety import MIN_CONFIDENCE, find_donors, item_blocked
from .. import transfers

EXPIRY_ALERT_MIN_VALUE = 20_000  # naira


def _urgency(p: Position) -> int:
    if p.days_of_stock is None or p.days_of_stock < 5:
        return 1
    return 2 if p.days_of_stock < 7 else 3


def _dos(p: Position, item: Item) -> str:
    if p.usable == 0:
        return f"is out of {item.name}"
    if p.days_of_stock is None:
        return f"has {units(p.usable, item.unit)} of {item.name}"
    return f"has {p.days_of_stock:.1f} days of {item.name} left"


def units(n: int, unit: str) -> str:
    return f"{n:,} {unit}{'' if n == 1 else 's'}"


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _key(p: Proposal) -> tuple:
    return (p.kind, p.facility_id, p.item_id)


def scan(s: Session, today: date) -> list[Proposal]:
    """Work out what needs doing now. A proposal that is still needed keeps its id (so a message
    or button that points at it keeps working) and is refreshed in place; one that is no longer
    needed is superseded. Proposals a person asked for directly are left alone.
    Returns the pending proposals, most urgent first."""
    items = {i.id: i for i in s.scalars(select(Item))}
    facs = {f.id: f for f in s.scalars(select(Facility))}
    all_pos = positions(s, today)
    # Stock already on its way (requested, approved or on the road) counts against a shortage,
    # so the agent doesn't ask twice for the same gap.
    inbound: dict[tuple[str, str], int] = defaultdict(int)
    for t in s.scalars(select(Transfer).where(Transfer.status.in_(["requested", "reserved", "dispatched"]))):
        inbound[(t.recipient_id, t.item_id)] += t.quantity
    by_item: dict[str, dict[str, Position]] = defaultdict(dict)
    for p in all_pos:
        if (coming := inbound.get((p.facility_id, p.item_id))):
            p.shortfall = max(p.shortfall - coming, 0)
        by_item[p.item_id][p.facility_id] = p

    new: list[Proposal] = []
    for iid, pos_by_fac in by_item.items():
        item = items[iid]
        short = sorted((p for p in pos_by_fac.values() if p.shortfall > 0),
                       key=lambda p: (p.days_of_stock or 0))
        unresolved: list[tuple[Position, int]] = []
        recount: dict[str, tuple] = {}
        for p in short:
            rec = facs[p.facility_id]
            blocked = item_blocked(item)
            eligible, ruled_out, _ = find_donors(item, rec, p.shortfall, p.demand_per_day,
                                                 list(facs.values()), pos_by_fac, today)
            legs, need = [], p.shortfall
            for c in ([] if blocked else eligible):
                if need <= 0:
                    break
                take = min(c.offer, need)
                legs.append({"donor_id": c.donor_id, "donor_name": c.donor_name, "qty": take,
                             "minutes": c.minutes, "rescues": min(c.rescues, take), "why": c.why,
                             "score": c.score})
                need -= take
                # Don't promise the same units to the next facility in this scan.
                d = pos_by_fac[c.donor_id]
                d.spare -= take
                d.at_risk = max(d.at_risk - take, 0)
            evidence = {"position": p.to_dict(),
                        "ruled_out": [{"donor_id": c.donor_id, "donor_name": c.donor_name,
                                       "reason": c.reason, "minutes": c.minutes} for c in ruled_out],
                        "eligible": [{"donor_id": c.donor_id, "donor_name": c.donor_name,
                                      "offer": c.offer, "score": c.score, "why": c.why} for c in eligible]}
            if legs:
                moved = sum(l["qty"] for l in legs)
                rescued = sum(l["rescues"] for l in legs)
                names = " and ".join(l["donor_name"] for l in legs)
                rationale = (f"{rec.name} {_dos(p, item)}"
                             + (f", and the next delivery is {p.next_delivery_in} days away"
                                if p.next_delivery_in is not None else ", with no delivery booked")
                             + f". {names} can send {units(moved, item.unit)}"
                             + (f", {rescued} of which would otherwise expire unused" if rescued else "")
                             + ".")
                new.append(Proposal(kind="transfer", facility_id=rec.id, item_id=iid,
                                    urgency=_urgency(p),
                                    title=f"Move {units(moved, item.unit)} of {item.name} to {rec.name}",
                                    rationale=rationale,
                                    plan={"legs": legs, "need": p.shortfall, "covered": moved},
                                    evidence=evidence))
            if need > 0:
                unresolved.append((p, need))
            # Low-trust donors could have helped: ask for a recount.
            stale = [c for c in ruled_out if "not trusted" in c.reason
                     and pos_by_fac.get(c.donor_id) and pos_by_fac[c.donor_id].usable > 0]
            for c in stale:
                recount.setdefault(c.donor_id, (c, []))[1].append(p)

        for donor_id, (c, helped) in recount.items():
            dp = pos_by_fac[donor_id]
            first = helped[0]
            others = len(helped) - 1
            new.append(Proposal(kind="recount", facility_id=donor_id, item_id=iid,
                                urgency=min(_urgency(h) for h in helped) + 1,
                                title=f"Recount {item.name} at {c.donor_name}",
                                rationale=(f"{c.donor_name} shows {units(dp.usable, item.unit)} of {item.name}, "
                                           f"but it was {c.reason.replace('figure not trusted until recounted', 'so the figure is not trusted')}. "
                                           f"A quick count could unlock stock for {facs[first.facility_id].name}, "
                                           f"which {_dos(first, item)}"
                                           + (f", and {plural(others, 'other facility').replace('facilitys', 'facilities')} short of it." if others else ".")),
                                plan={"for": [h.facility_id for h in helped]},
                                evidence={"position": dp.to_dict()}))

        if unresolved:
            total = sum(n for _, n in unresolved)
            names = ", ".join(facs[p.facility_id].name for p, _ in unresolved)
            why = item_blocked(item) or "no facility in the network can safely spare enough"
            new.append(Proposal(kind="escalate", facility_id=unresolved[0][0].facility_id, item_id=iid,
                                urgency=min(_urgency(p) for p, _ in unresolved),
                                title=f"Order {units(total, item.unit)} of {item.name} from the Central Medical Store",
                                rationale=(f"{why[0].upper() + why[1:]}. "
                                           + (f"One consolidated order covers {len(unresolved)} facilities "
                                              f"({names}) instead of {len(unresolved)} separate emergency purchases."
                                              if len(unresolved) > 1 else
                                              f"{names} needs {units(total, item.unit)} before its next delivery.")),
                                plan={"lines": [{"facility_id": p.facility_id,
                                                 "facility_name": facs[p.facility_id].name, "qty": n}
                                                for p, n in unresolved], "total": total},
                                evidence={"reason": why}))

        # Stock that will expire with nobody short of it right now.
        for p in pos_by_fac.values():
            if p.at_risk > 0 and p.at_risk * item.unit_cost >= EXPIRY_ALERT_MIN_VALUE:
                exp = min((b["expiry"] for b in p.batches), default=None)
                new.append(Proposal(kind="expiry_alert", facility_id=p.facility_id, item_id=iid,
                                    urgency=3,
                                    title=f"{units(p.at_risk, item.unit)} of {item.name} will expire at "
                                          f"{facs[p.facility_id].name}",
                                    rationale=(f"At current use, {units(p.at_risk, item.unit)} "
                                               f"(₦{p.at_risk * item.unit_cost:,.0f}) will expire unused, "
                                               f"first batch on {exp}. StockTrack will offer them to the "
                                               f"first facility that runs short."),
                                    plan={"offer": p.at_risk}, evidence={"position": p.to_dict()}))

    pending = s.scalars(select(Proposal).where(Proposal.status == "pending")).all()
    existing = {_key(p): p for p in pending if not p.plan.get("requested_by")}
    kept: list[Proposal] = [p for p in pending if p.plan.get("requested_by")]
    added = 0
    for pr in new:
        old = existing.pop(_key(pr), None)
        if old is None:
            s.add(pr)
            kept.append(pr)
            added += 1
            continue
        old.title, old.rationale, old.urgency = pr.title, pr.rationale, pr.urgency
        old.plan, old.evidence = pr.plan, pr.evidence
        kept.append(old)
    for gone in existing.values():
        gone.status = "superseded"
    s.add(AuditEntry(actor="agent", action="scan",
                     detail=f"{len(kept)} open, {added} new, {len(existing)} no longer needed"))
    s.flush()
    order = {"transfer": 0, "escalate": 1, "recount": 2, "expiry_alert": 3}
    return sorted(kept, key=lambda pr: (pr.urgency, order[pr.kind], pr.id))


def approve(s: Session, proposal: Proposal, actor: str, today: date) -> dict:
    """A person said yes. Turn the proposal into real actions."""
    if proposal.status != "pending":
        raise LedgerError(f"proposal is {proposal.status}")
    result: dict = {"kind": proposal.kind}
    if proposal.kind == "transfer":
        made = []
        for leg in proposal.plan["legs"]:
            t = transfers.create(s, item_id=proposal.item_id, donor_id=leg["donor_id"],
                                 recipient_id=proposal.facility_id, qty=leg["qty"], on=today,
                                 actor=actor, proposal_id=proposal.id)
            made.append(t.id)
        result["transfers"] = made
    proposal.status, proposal.decided_by = "approved", actor
    s.add(AuditEntry(actor=actor, action=f"approve {proposal.kind}", detail=proposal.title))
    return result


def dismiss(s: Session, proposal: Proposal, actor: str) -> None:
    if proposal.status != "pending":
        raise LedgerError(f"proposal is {proposal.status}")
    proposal.status, proposal.decided_by = "dismissed", actor
    s.add(AuditEntry(actor=actor, action=f"dismiss {proposal.kind}", detail=proposal.title))
