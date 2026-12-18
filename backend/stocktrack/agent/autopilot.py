"""The agent acting on its own.

A round runs on a schedule and straight after anything changes stock. It
re-plans the network, then messages the people who need to act, first:

  * the store running short: what will run out, and who it has asked
  * the donor store: the request, with Approve / Not now in the message
  * a store whose stale count blocks a donation: please recount
  * a store with stock about to expire: the value at risk
  * transfers: approved, on the road, arrived, short, declined, or stuck

It never moves stock by itself: a pharmacist still approves every transfer.
Each message is sent once per change (AgentNote), so a round that finds
nothing new says nothing.
"""
from datetime import date, datetime, timedelta, timezone
import threading

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AgentNote, AuditEntry, Facility, Item, Message, Proposal, Transfer, utcnow
from . import planner

STATE: dict = {"last_round_at": None, "last_reason": None, "last_messages": 0, "interval_min": None,
               "rounds": 0}
_lock = threading.Lock()


def _units(n: int, unit: str) -> str:
    return f"{n:,} {unit}{'' if n == 1 else 's'}"


def _once(s: Session, key: str) -> bool:
    """True the first time a key is seen (and records it)."""
    if s.scalar(select(AgentNote.id).where(AgentNote.key == key)) is not None:
        return False
    s.add(AgentNote(key=key))
    s.flush()
    return True


def say(s: Session, facility_id: str, text: str, kind: str = "alert", actions: list | None = None) -> Message:
    m = Message(facility_id=facility_id, role="agent", text=text, kind=kind, actions=actions or [],
                created_at=utcnow())
    s.add(m)
    s.flush()
    return m


def _short_phrase(pos: dict, item: Item) -> str:
    if pos.get("usable", 0) == 0:
        return f"is out of {item.name}"
    days = pos.get("days_of_stock")
    return f"has about {days:g} days of {item.name} left" if days is not None else f"is short of {item.name}"


# --- proposals -------------------------------------------------------------------------

def _asked_key(p: Proposal, donor_id: str) -> str:
    return f"proposal:{p.id}:asked:{donor_id}:q"


def _ask_donor(s: Session, p: Proposal, leg: dict) -> int:
    """Ask a donor store for its share of a transfer, and remember how much we asked for."""
    item, fac = s.get(Item, p.item_id), s.get(Facility, p.facility_id)
    pos = p.evidence.get("position", {})
    s.add(AgentNote(key=_asked_key(p, leg["donor_id"]) + str(leg["qty"])))
    say(s, leg["donor_id"],
        f"{fac.name} {_short_phrase(pos, item)}. Can you send them {_units(leg['qty'], item.unit)}? "
        f"You can spare that and still keep three weeks for your own patients"
        + (f", and {leg['rescues']} of them would otherwise expire on your shelf" if leg.get("rescues") else "")
        + f". They're {leg['minutes']} minutes away. A pharmacist here can approve it.",
        actions=[{"proposal_id": p.id}])
    return 1


def _donor_changes(s: Session, p: Proposal) -> int:
    """A pending transfer was re-planned: tell each donor if what we're asking them for changed.

    A new donor gets the full ask; a donor whose amount moved by 15% or more gets a
    short correction, so nobody approves a number we no longer mean.
    """
    item, fac = s.get(Item, p.item_id), s.get(Facility, p.facility_id)
    sent = 0
    for leg in p.plan.get("legs", []):
        prefix = _asked_key(p, leg["donor_id"])
        last = s.scalar(select(AgentNote.key).where(AgentNote.key.like(prefix + "%"))
                        .order_by(AgentNote.id.desc()).limit(1))
        if last is None:
            sent += _ask_donor(s, p, leg)
            continue
        before = int(last[len(prefix):])
        if abs(leg["qty"] - before) < max(1, 0.15 * before):
            continue
        s.add(AgentNote(key=prefix + str(leg["qty"])))
        say(s, leg["donor_id"],
            f"Correction to my request for {item.name}: {fac.name} now needs "
            f"{_units(leg['qty'], item.unit)} from you, not {before:,}. "
            + ("You can still spare that and keep three weeks for your own patients."
               if leg["qty"] > before else "Their need has gone down.")
            + " Approving sends the new amount.",
            actions=[{"proposal_id": p.id}])
        sent += 1
    return sent


def _notify_proposal(s: Session, p: Proposal, today: date) -> int:
    # Speak when a proposal first appears, and again only if it becomes more urgent.
    said = [f"proposal:{p.id}:u{u}" for u in range(1, p.urgency + 1)]
    if s.scalar(select(AgentNote.id).where(AgentNote.key.in_(said))) is not None:
        return _donor_changes(s, p) if p.kind == "transfer" and p.status == "pending" else 0
    _once(s, said[-1])
    item, fac = s.get(Item, p.item_id), s.get(Facility, p.facility_id)
    pos = p.evidence.get("position", {})
    sent = 0
    if p.kind == "transfer":
        legs = p.plan.get("legs", [])
        names = " and ".join(l["donor_name"] for l in legs)
        rescued = sum(l.get("rescues", 0) for l in legs)
        days = pos.get("days_of_stock")
        when = (f"You're out of {item.name}" if pos.get("usable", 0) == 0 else
                f"{item.name} will run out in about {days:g} days at your current use" if days is not None else
                f"You're short of {item.name}")
        nxt = pos.get("next_delivery_in")
        say(s, fac.id,
            f"{when}" + (f", and your next delivery is {nxt} days away" if nxt is not None else ", with no delivery booked")
            + f". I've asked {names} for {_units(p.plan['covered'], item.unit)}"
            + (f" ({rescued} would otherwise expire there)" if rescued else "")
            + ". I'll tell you as soon as their pharmacist approves.",
            actions=[{"proposal_id": p.id}])
        sent += 1
        for leg in legs:
            sent += _ask_donor(s, p, leg)
    elif p.kind == "escalate":
        for line in p.plan.get("lines", []):
            reason = p.evidence.get("reason", "")
            opening = (f"{item.name} is a controlled medicine, so it can't be moved between stores."
                       if "controlled" in reason else f"No store nearby can safely spare {item.name}.")
            say(s, line["facility_id"],
                f"{opening} I've put your "
                f"{_units(line['qty'], item.unit)} into one order to the Central Medical Store"
                + (f", together with {len(p.plan['lines']) - 1} other stores" if len(p.plan["lines"]) > 1 else "")
                + ". The network coordinator approves it.",
                actions=[{"proposal_id": p.id}])
            sent += 1
    elif p.kind == "recount":
        helped = p.plan.get("for", [])
        first = s.get(Facility, helped[0]) if helped else None
        count_days = (today - fac.last_count_on).days
        say(s, fac.id,
            f"Please count your {item.name} when you have a moment. The ledger shows "
            f"{_units(pos.get('usable', 0), item.unit)}, but the last count was {count_days} days ago, "
            f"so I can't offer any of it" + (f" to {first.name}, who needs it" if first else "")
            + f". Just reply with the number, for example \"count {item.aliases[0] if item.aliases else item.id} "
            f"{max(pos.get('usable', 0) - 10, 0)}\".",
            actions=[{"proposal_id": p.id}])
        sent += 1
    elif p.kind == "expiry_alert":
        first = min((b["expiry"] for b in pos.get("batches", [])), default="soon")
        say(s, fac.id,
            f"{_units(pos.get('at_risk', 0), item.unit)} of {item.name} (worth ₦{pos.get('at_risk_value', 0):,.0f}) "
            f"will expire before you can use them; the first batch expires on {first}. "
            f"I'll offer them to the first store that runs short.",
            actions=[{"proposal_id": p.id}])
        sent += 1
    return sent


# --- transfers -------------------------------------------------------------------------

def _rescued(s: Session, t: Transfer) -> int:
    if not t.proposal_id:
        return 0
    p = s.get(Proposal, t.proposal_id)
    for leg in (p.plan.get("legs", []) if p else []):
        if leg.get("donor_id") == t.donor_id:
            return min(leg.get("rescues", 0), t.received_qty or 0)
    return 0


def on_transfer(s: Session, t: Transfer) -> int:
    """Tell the other side what just happened to a transfer. Safe to call repeatedly."""
    if not _once(s, f"transfer:{t.id}:{t.status}"):
        return 0
    item = s.get(Item, t.item_id)
    donor, rec = s.get(Facility, t.donor_id), s.get(Facility, t.recipient_id)
    u = _units(t.quantity, item.unit)
    act = [{"transfer_id": t.id}]
    if t.status == "requested":
        say(s, donor.id, f"{rec.name} is asking for {u} of {item.name}. A pharmacist here can approve or decline it.",
            "update", act)
    elif t.status == "reserved":
        say(s, rec.id, f"{donor.name} approved {u} of {item.name}. They're reserved for you and a rider will bring them.",
            "update", act)
    elif t.status == "dispatched":
        say(s, rec.id, f"{u} of {item.name} just left {donor.name}"
            + (" in a cold box" if item.cold_chain else "") + ". Count them when they arrive and confirm here.",
            "update", act)
    elif t.status == "completed":
        saved = _rescued(s, t)
        say(s, donor.id, f"{rec.name} received {u} of {item.name}."
            + (f" That's {saved} that would have expired on your shelf." if saved else "") + " Thank you.",
            "update", act)
    elif t.status == "disputed":
        msg = (f"{rec.name} counted {t.received_qty} of the {u} of {item.name}. The missing "
               f"{t.quantity - (t.received_qty or 0)} are recorded as lost in transit, and the coordinator will follow up.")
        say(s, donor.id, msg, "update", act)
        say(s, rec.id, msg, "update", act)
    elif t.status == "rejected":
        say(s, rec.id, f"{donor.name} can't send the {item.name}" + (f": {t.note}" if t.note else "")
            + ". I'll look for another store.", "update", act)
    elif t.status == "cancelled":
        say(s, rec.id, f"The transfer of {u} of {item.name} from {donor.name} was cancelled. I'll look again.",
            "update", act)
    else:
        return 0
    return 1


def _nudges(s: Session, today: date) -> int:
    sent = 0
    for t in s.scalars(select(Transfer).where(Transfer.status.in_(["reserved", "dispatched"]))):
        since = t.history[-1]["at"] if t.history else None
        if not since or datetime.fromisoformat(since).date() >= today:
            continue
        if not _once(s, f"transfer:{t.id}:nudge:{t.status}:{today}"):
            continue
        item = s.get(Item, t.item_id)
        if t.status == "reserved":
            say(s, t.donor_id, f"The {_units(t.quantity, item.unit)} of {item.name} reserved for "
                f"{s.get(Facility, t.recipient_id).name} are still waiting to be collected.", "update",
                [{"transfer_id": t.id}])
        else:
            say(s, t.recipient_id, f"Did the {_units(t.quantity, item.unit)} of {item.name} from "
                f"{s.get(Facility, t.donor_id).name} arrive? Confirm the count so both stores' records match.",
                "update", [{"transfer_id": t.id}])
        sent += 1
    return sent


# --- rounds ----------------------------------------------------------------------------

def run_round(s: Session, today: date, reason: str) -> dict:
    """Re-plan the network and message whoever needs to act. Caller commits."""
    with _lock:
        proposals = planner.scan(s, today)
        sent = sum(_notify_proposal(s, p, today) for p in proposals)
        for t in s.scalars(select(Transfer)):
            sent += on_transfer(s, t)
        sent += _nudges(s, today)
        s.add(AuditEntry(actor="agent", action="round", detail=f"{reason}: {len(proposals)} open, {sent} messages"))
        STATE.update(last_round_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     last_reason=reason, last_messages=sent, rounds=STATE["rounds"] + 1)
        return {"open": len(proposals), "messages": sent}


def start_scheduler(session_factory, today_fn, every_min: int) -> None:
    """Run a round every few minutes in the background."""
    import time

    STATE["interval_min"] = every_min or None
    if every_min <= 0:
        return

    def loop():
        while True:
            time.sleep(every_min * 60)
            try:
                with session_factory() as s:
                    run_round(s, today_fn(), "scheduled check")
                    s.commit()
            except Exception as e:  # keep the loop alive; the next round will try again
                STATE["last_error"] = f"{type(e).__name__}: {e}"

    threading.Thread(target=loop, daemon=True, name="agent-rounds").start()


def next_round_at() -> str | None:
    if not STATE["last_round_at"] or not STATE["interval_min"]:
        return None
    last = datetime.fromisoformat(STATE["last_round_at"])
    return (last + timedelta(minutes=STATE["interval_min"])).isoformat(timespec="seconds")
