"""Tables.

Stock is never stored as a number that gets edited. Every change is an Event
with Postings that move units between buckets and sum to zero per batch, so
a balance is always the sum of its postings and the network conserves stock.
"""
from datetime import date, datetime, timezone

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)

# Buckets a unit of stock can sit in.
SUPPLIER = "supplier"      # outside the network (manufacturer, medical store)
ON_HAND = "on_hand"        # on the shelf, usable
RESERVED = "reserved"      # promised to a transfer, not yet dispatched
IN_TRANSIT = "in_transit"  # on the road, held against the recipient
CONSUMED = "consumed"      # issued to a ward or patient
EXPIRED = "expired"
DAMAGED = "damaged"        # broken, contaminated, cold chain failed
LOSS = "loss"              # went missing in transit
VARIANCE = "variance"      # physical count corrections
PHYSICAL = (ON_HAND, RESERVED, IN_TRANSIT)


class Facility(Base):
    __tablename__ = "facilities"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str]
    kind: Mapped[str]  # public_hospital | private_clinic | phc
    area: Mapped[str]
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    cold_chain: Mapped[bool] = mapped_column(Boolean)
    licence_valid_until: Mapped[date] = mapped_column(Date)
    last_count_on: Mapped[date] = mapped_column(Date)
    phone: Mapped[str] = mapped_column(String, default="")


class Item(Base):
    __tablename__ = "items"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str]
    unit: Mapped[str]
    cold_chain: Mapped[bool] = mapped_column(Boolean)
    controlled: Mapped[bool] = mapped_column(Boolean, default=False)
    unit_cost: Mapped[float] = mapped_column(Float)  # naira per unit
    aliases: Mapped[list] = mapped_column(JSON, default=list)


class Batch(Base):
    __tablename__ = "batches"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id"))
    lot: Mapped[str]
    expiry: Mapped[date] = mapped_column(Date)


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str]  # receive | issue | expire | count | reserve | release | dispatch | arrive | unmet
    facility_id: Mapped[str] = mapped_column(ForeignKey("facilities.id"), index=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id"), index=True)
    on: Mapped[date] = mapped_column(Date, index=True)
    actor: Mapped[str] = mapped_column(String, default="system")
    idem_key: Mapped[str | None] = mapped_column(String, unique=True, nullable=True)
    quantity: Mapped[int] = mapped_column(Integer, default=0)  # for 'unmet', which moves no stock
    note: Mapped[str] = mapped_column(String, default="")
    transfer_id: Mapped[int | None] = mapped_column(ForeignKey("transfers.id"), nullable=True)
    reverses_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reversed: Mapped[bool] = mapped_column(Boolean, default=False)
    postings: Mapped[list["Posting"]] = relationship(back_populates="event", cascade="all, delete-orphan")


class Posting(Base):
    __tablename__ = "postings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), index=True)
    facility_id: Mapped[str] = mapped_column(ForeignKey("facilities.id"), index=True)
    batch_id: Mapped[str] = mapped_column(ForeignKey("batches.id"), index=True)
    bucket: Mapped[str] = mapped_column(String, index=True)
    qty: Mapped[int] = mapped_column(Integer)
    event: Mapped[Event] = relationship(back_populates="postings")


class ExpectedDelivery(Base):
    __tablename__ = "expected_deliveries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    facility_id: Mapped[str] = mapped_column(ForeignKey("facilities.id"))
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id"))
    quantity: Mapped[int]
    eta: Mapped[date] = mapped_column(Date)


class Transfer(Base):
    __tablename__ = "transfers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id"))
    donor_id: Mapped[str] = mapped_column(ForeignKey("facilities.id"))
    recipient_id: Mapped[str] = mapped_column(ForeignKey("facilities.id"))
    quantity: Mapped[int]
    # requested -> reserved (donor approved) -> dispatched -> completed, or disputed on a short receipt.
    # requested -> rejected; reserved -> cancelled.
    status: Mapped[str]
    created_on: Mapped[date] = mapped_column(Date)
    requested_by: Mapped[str] = mapped_column(String, default="")
    proposal_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cold_box_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    received_qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(String, default="")
    history: Mapped[list] = mapped_column(JSON, default=list)  # [{status, at, by, note}]


class Proposal(Base):
    """Something the agent wants a human to approve."""
    __tablename__ = "proposals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str]  # transfer | escalate | recount | expiry_alert
    facility_id: Mapped[str] = mapped_column(ForeignKey("facilities.id"))
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id"))
    urgency: Mapped[int]  # 1 (highest) .. 3
    title: Mapped[str]
    rationale: Mapped[str]
    plan: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String, default="pending")  # pending | approved | dismissed | superseded
    decided_by: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Message(Base):
    """One line of a conversation between facility staff and the agent."""
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    facility_id: Mapped[str] = mapped_column(ForeignKey("facilities.id"), index=True)
    role: Mapped[str]  # user | agent
    text: Mapped[str]
    # chat: a reply in a conversation. alert: the agent spoke first. update: news on a transfer.
    kind: Mapped[str] = mapped_column(String, default="chat")
    # [{"draft_id": n}] | [{"proposal_id": n}] | [{"transfer_id": n}]
    actions: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Draft(Base):
    """A change the agent understood from a message, waiting for a person to confirm it."""
    __tablename__ = "drafts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    facility_id: Mapped[str] = mapped_column(ForeignKey("facilities.id"), index=True)
    message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id"), nullable=True)
    kind: Mapped[str]  # issue | unmet | receive | count | request
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id"))
    quantity: Mapped[int]
    detail: Mapped[dict] = mapped_column(JSON, default=dict)  # lot, expiry, ward, flags
    flags: Mapped[list] = mapped_column(JSON, default=list)   # things a person should check
    status: Mapped[str] = mapped_column(String, default="draft")  # draft | confirmed | discarded
    result: Mapped[str] = mapped_column(String, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AgentNote(Base):
    """What the agent has already told whom, so it speaks once per change, not every round."""
    __tablename__ = "agent_notes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String, unique=True, index=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditEntry(Base):
    __tablename__ = "audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    actor: Mapped[str]
    action: Mapped[str]
    detail: Mapped[str]
