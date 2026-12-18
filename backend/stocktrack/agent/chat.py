"""Talking to facility staff.

Staff write the way they already write in WhatsApp groups: English or Pidgin,
abbreviations, several updates in one message. They can also send a photo of
a paper bin card or a voice note. The agent can look things up freely, but
anything that changes stock becomes a Draft that a person must confirm.
"""
from datetime import date, datetime
import json
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..drafts import find_item
from ..insight import positions
from ..models import utcnow, Draft, Facility, Item, Message, Proposal, Transfer
from ..safety import find_donors
from . import llm

MAX_TOOL_ROUNDS = 6
HISTORY = 10

SYSTEM = """You are StockTrack, the stock agent for {facility} ({area}, Lagos). Today is {today}.
You talk with the facility's pharmacy and store staff, usually in short WhatsApp-style messages,
in English or Nigerian Pidgin. Reply in the same language and tone they use, in one to three short sentences.
In Pidgin, "I don draft am" means it is drafted; never write "I no draft" for something you did draft
("no" negates in Pidgin).

What you do:
- Turn stock updates into drafts with the draft_* tools: issues to wards, requests you couldn't
  serve (unmet), deliveries received, physical counts, and requests for stock from other facilities.
  Damaged or expired stock is a write-off. One message often holds several updates: draft each one.
- Answer questions about this facility's stock and alerts with check_stock and my_alerts.
- When they're short, use find_stock to see who nearby can safely spare it, then offer to draft a request.

Rules:
- Drafts are NOT recorded until a person taps Confirm. Never say something "has been recorded" or "done";
  say it's drafted and ready to confirm.
- Never invent quantities, items or batches. If a quantity or item is unclear, ask.
- "Ask for X but we no get / not available / out of stock" is an unmet request, not an issue.
- Other facilities' exact stock is private. Talk about what they can spare, not what they hold.
- You give no clinical or dosing advice. Controlled medicines (e.g. pethidine) are never moved between
  facilities; the system will escalate them instead.

Items: {items}"""


def _tool(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props, "required": required}}}


ITEM = {"type": "string", "description": "Item name as the user wrote it, e.g. 'oxy', 'malaria test kit'"}
QTY = {"type": "integer", "description": "Number of units (amps, tabs, tests, packs, vials)"}
TOOLS = [
    _tool("check_stock", "This facility's stock position: days left, expiry risk, next delivery. "
          "Omit item for everything that needs attention.", {"item": ITEM}, []),
    _tool("find_stock", "Which nearby facilities can safely spare an item, and why others can't. "
          "Leave qty out unless the user gave a number: it then searches for this facility's shortfall.",
          {"item": ITEM, "qty": QTY}, ["item"]),
    _tool("my_alerts", "Pending agent proposals and open transfers involving this facility.", {}, []),
    _tool("draft_issue", "Draft stock issued to a ward or patient.",
          {"item": ITEM, "qty": QTY, "to": {"type": "string", "description": "Ward or department"}},
          ["item", "qty"]),
    _tool("draft_unmet", "Draft a request that could not be served because the item was not available.",
          {"item": ITEM, "qty": QTY, "to": {"type": "string"}}, ["item", "qty"]),
    _tool("draft_receive", "Draft a delivery received into the store.",
          {"item": ITEM, "qty": QTY, "lot": {"type": "string"},
           "expiry": {"type": "string", "description": "YYYY-MM-DD"}}, ["item", "qty"]),
    _tool("draft_write_off", "Draft stock leaving the shelf because it is damaged or expired.",
          {"item": ITEM, "qty": QTY, "reason": {"type": "string", "enum": ["damaged", "expired"]}},
          ["item", "qty"]),
    _tool("draft_count", "Draft a physical count of the total on the shelf.", {"item": ITEM, "qty": QTY},
          ["item", "qty"]),
    _tool("draft_request", "Draft a request for stock from other facilities.", {"item": ITEM, "qty": QTY},
          ["item", "qty"]),
]


class Turn:
    """Everything one user message produced."""

    def __init__(self, s: Session, facility: Facility, today: date, message: Message):
        self.s, self.facility, self.today, self.message = s, facility, today, message
        self.drafts: list[Draft] = []
        self.model: str | None = None
        self.steps: list[dict] = []  # tool calls, shown in the UI so people can see what the agent did

    # --- read tools ---------------------------------------------------------
    def check_stock(self, item: str | None = None) -> dict:
        it = find_item(self.s, item) if item else None
        if item and not it:
            return {"error": f"no item matches '{item}'"}
        out = []
        for p in positions(self.s, self.today, facility_id=self.facility.id, item_id=it.id if it else None):
            if it or p.status != "ok":
                name = self.s.get(Item, p.item_id).name
                out.append({"item": name, "status": p.status, "usable": p.usable, "days_left": p.to_dict()["days_of_stock"],
                            "use_per_day": round(p.demand_per_day, 1), "next_delivery_in_days": p.next_delivery_in,
                            "will_expire_unused": p.at_risk, "confidence": round(p.confidence, 2)})
        return {"facility": self.facility.name, "items": out or "everything is fine"}

    def find_stock(self, item: str, qty: int | None = None) -> dict:
        it = find_item(self.s, item)
        if not it:
            return {"error": f"no item matches '{item}'"}
        pos = {p.facility_id: p for p in positions(self.s, self.today, item_id=it.id)}
        mine = pos.get(self.facility.id)
        if not qty or qty <= 1:
            # No number given: look for what this facility actually needs (or two weeks of its use).
            qty = (mine.shortfall if mine and mine.shortfall else
                   max(int(round((mine.demand_per_day if mine else 1) * 14)), 1))
        eligible, ruled_out, blocked = find_donors(
            it, self.facility, qty, mine.demand_per_day if mine else 0.0,
            list(self.s.scalars(select(Facility))), pos, self.today)
        if blocked:
            return {"blocked": blocked}
        return {"item": it.name, "searched_for": qty, "can_help": [{"facility": c.donor_name, "can_spare": c.offer, "minutes": c.minutes,
                                               "why": c.why} for c in eligible[:4]],
                "cannot_help": [{"facility": c.donor_name, "reason": c.reason} for c in ruled_out[:5]]}

    def my_alerts(self) -> dict:
        props = self.s.scalars(select(Proposal).where(Proposal.status == "pending")).all()
        mine = [p for p in props if p.facility_id == self.facility.id
                or any(l.get("donor_id") == self.facility.id for l in p.plan.get("legs", []))]
        trs = self.s.scalars(select(Transfer).where(
            Transfer.status.in_(["reserved", "dispatched"]),
            (Transfer.donor_id == self.facility.id) | (Transfer.recipient_id == self.facility.id))).all()
        return {"proposals": [{"title": p.title, "why": p.rationale} for p in mine],
                "open_transfers": [{"id": t.id, "item": t.item_id, "qty": t.quantity, "status": t.status,
                                    "direction": "out" if t.donor_id == self.facility.id else "in"} for t in trs]}

    # --- draft tools --------------------------------------------------------
    def _draft(self, kind: str, item: str, qty, **detail) -> dict:
        it = find_item(self.s, item or "")
        if not it:
            return {"error": f"no item matches '{item}'; ask the user which item they mean"}
        try:
            qty = int(qty)
        except (TypeError, ValueError):
            return {"error": "quantity must be a whole number"}
        if qty <= 0:
            return {"error": "quantity must be positive"}
        flags = list(detail.pop("flags", []))
        if kind == "issue":
            usable = next((p.usable for p in positions(self.s, self.today, self.facility.id, it.id)), 0)
            if qty > usable:
                flags.append(f"the ledger shows only {usable} on the shelf")
        if kind == "receive" and detail.get("expiry"):
            try:
                if date.fromisoformat(detail["expiry"]) <= self.today:
                    flags.append("this batch is already expired")
            except ValueError:
                flags.append(f"couldn't read expiry '{detail['expiry']}'")
                detail.pop("expiry")
        d = Draft(facility_id=self.facility.id, message_id=self.message.id, kind=kind, item_id=it.id,
                  quantity=qty, detail={k: v for k, v in detail.items() if v}, flags=flags)
        self.s.add(d)
        self.s.flush()
        self.drafts.append(d)
        return {"drafted": describe(d, it), "draft_id": d.id, "flags": flags, "needs_confirmation": True}

    def draft_issue(self, item, qty, to=None):
        return self._draft("issue", item, qty, to=to)

    def draft_unmet(self, item, qty, to=None):
        return self._draft("unmet", item, qty, to=to)

    def draft_receive(self, item, qty, lot=None, expiry=None):
        return self._draft("receive", item, qty, lot=lot, expiry=expiry)

    def draft_write_off(self, item, qty, reason="damaged"):
        return self._draft("write_off", item, qty, reason=reason if reason in ("damaged", "expired") else "damaged")

    def draft_count(self, item, qty):
        return self._draft("count", item, qty)

    def draft_request(self, item, qty):
        return self._draft("request", item, qty)

    def call(self, name: str, args: dict) -> dict:
        fn = getattr(self, name, None)
        if name not in {t["function"]["name"] for t in TOOLS} or fn is None:
            return {"error": f"unknown tool {name}"}
        try:
            out = fn(**args)
        except TypeError as e:
            out = {"error": f"bad arguments: {e}"}
        self.steps.append({"tool": name, "args": args})
        return out


def describe(d: Draft, item: Item) -> str:
    u = f"{d.quantity} {item.unit}{'' if d.quantity == 1 else 's'} of {item.name}"
    to = f" to {d.detail['to']}" if d.detail.get("to") else ""
    return {"issue": f"Issue {u}{to}", "unmet": f"Unmet request: {u}{to}",
            "receive": f"Receive {u}" + (f", lot {d.detail['lot']}" if d.detail.get("lot") else "")
                       + (f", expires {d.detail['expiry']}" if d.detail.get("expiry") else ""),
            "count": f"Physical count: {u} on the shelf",
            "write_off": f"Write off {u} ({d.detail.get('reason', 'damaged')})",
            "request": f"Ask nearby facilities for {u}"}[d.kind]


def _system(s: Session, f: Facility, today: date) -> str:
    items = "; ".join(i.name for i in s.scalars(select(Item)))
    return SYSTEM.format(facility=f.name, area=f.area, today=today.isoformat(), items=items)


def _history(s: Session, facility_id: str, before_id: int) -> list[dict]:
    rows = s.scalars(select(Message).where(Message.facility_id == facility_id, Message.id < before_id)
                     .order_by(Message.id.desc()).limit(HISTORY)).all()
    return [{"role": "user" if m.role == "user" else "assistant", "content": m.text} for m in reversed(rows)]


def respond(s: Session, facility_id: str, text: str, today: date, actor: str = "staff") -> dict:
    """Handle one message from staff. Returns the agent's reply and any drafts."""
    f = s.get(Facility, facility_id)
    msg = Message(facility_id=facility_id, role="user", text=text, created_at=utcnow())
    s.add(msg)
    s.flush()
    turn = Turn(s, f, today, msg)
    mode = "model"
    if llm.available():
        try:
            reply = _model_loop(s, turn, text)
        except llm.LLMUnavailable:
            # Keep whatever the model already drafted; the rules only fill in if it drafted nothing.
            mode, reply = "rules", summary(turn) if turn.drafts else rule_reply(turn, text)
    else:
        mode, reply = "rules", rule_reply(turn, text)
    out = Message(facility_id=facility_id, role="agent", text=reply,
                  actions=[{"draft_id": d.id} for d in turn.drafts], created_at=utcnow())
    s.add(out)
    s.flush()
    return {"reply": reply, "mode": mode, "model": turn.model, "steps": turn.steps, "message_id": out.id,
            "drafts": [draft_dict(s, d) for d in turn.drafts]}


def _model_loop(s: Session, turn: Turn, text: str) -> str:
    messages = [{"role": "system", "content": _system(s, turn.facility, turn.today)},
                *_history(s, turn.facility.id, turn.message.id), {"role": "user", "content": text}]
    for _ in range(MAX_TOOL_ROUNDS):
        m = llm.chat(messages, tools=TOOLS)
        turn.model = m.pop("_model", None)
        calls = m.get("tool_calls") or []
        if not calls:
            return _clean(m.get("content") or "") or summary(turn)
        messages.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
        for c in calls:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            result = turn.call(c["function"]["name"], args)
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(result, default=str)})
    return summary(turn)


def _clean(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def summary(turn: Turn) -> str:
    if not turn.drafts:
        return "I didn't catch a stock update there. Try something like 'gave labour ward 20 oxy'."
    return "Drafted for you to confirm: " + "; ".join(describe(d, turn.s.get(Item, d.item_id)) for d in turn.drafts) + "."


def draft_dict(s: Session, d: Draft) -> dict:
    item = s.get(Item, d.item_id)
    return {"id": d.id, "kind": d.kind, "item_id": d.item_id, "item": item.name, "unit": item.unit,
            "quantity": d.quantity, "detail": d.detail, "flags": d.flags, "status": d.status,
            "result": d.result, "summary": describe(d, item)}


# --- without a model -----------------------------------------------------------

UNMET = re.compile(r"\b(no get|not available|out of stock|we don'?t have|we no have|finish|none left|stocked out)\b")
PATTERNS = [
    ("receive", re.compile(r"\b(receiv\w*|got delivery|deliver\w*|collected|supplied)\b")),
    ("count", re.compile(r"\b(count\w*|balance (is|na)|remain\w*|left on (the )?shelf)\b")),
    ("write_off", re.compile(r"\b(broke|broken|damag\w*|spoil\w*|spilled|crack\w*|write.?off)\b")),
    ("issue", re.compile(r"\b(gave|give|issu\w*|dispens\w*|used|supply ward|send to)\b")),
]
QUESTION = re.compile(r"\b(how (much|many)|who (get|has|have)|any (one|body)|do we have|wetin)\b|\?")


def rule_reply(turn: Turn, text: str) -> str:
    """A deterministic fallback so the demo works offline or without a key."""
    low = text.lower()
    if QUESTION.search(low) and not re.search(r"\d", low):
        it = find_item(turn.s, low)
        if re.search(r"who (get|has|have)|any (one|body)", low) and it:
            need = 50
            r = turn.call("find_stock", {"item": it.id, "qty": need})
            if r.get("blocked"):
                return r["blocked"] + "."
            if r["can_help"]:
                c = r["can_help"][0]
                return f"{c['facility']} can spare {c['can_spare']} ({c['minutes']} min away). Want me to draft a request?"
            return f"No one nearby can safely spare {it.name} right now. I can raise an order instead."
        r = turn.call("check_stock", {"item": it.id} if it else {})
        if isinstance(r["items"], str):
            return "Everything looks fine here today."
        parts = [f"{x['item']}: {x['usable']} left" + (f", about {x['days_left']} days" if x['days_left'] is not None else "")
                 for x in r["items"][:4]]
        return "; ".join(parts) + "."
    clauses = re.split(r"(?<=[.;\n])|\bbut\b(?=.*\b(no get|not available|out of stock)\b)|\band\b(?=\s+(gave|give|receiv|count|ask))",
                       low)
    for clause in filter(None, (c for c in clauses if isinstance(c, str))):
        qty = re.search(r"\b(\d{1,6})\b", clause)
        it = find_item(turn.s, clause)
        if not qty or not it:
            continue
        kind = "unmet" if UNMET.search(clause) or (re.search(r"\bask\w*\b", clause) and UNMET.search(low)) else None
        if not kind:
            kind = next((k for k, rx in PATTERNS if rx.search(clause)), None)
        if kind:
            ward = re.search(r"\b(labour ward|maternity|opd|theatre|emergency|paediatrics|ward \w+|a&e)\b", clause)
            args = {"item": it.id, "qty": int(qty.group(1))}
            if ward and kind in ("issue", "unmet"):
                args["to"] = ward.group(1).upper() if ward.group(1) == "opd" else ward.group(1).title()
            turn.call(f"draft_{kind}", args)
    return summary(turn)


# --- photos and voice --------------------------------------------------------------

BIN_CARD_PROMPT = """This is a photo of a paper stock bin card from a Nigerian health facility store.
Return JSON only: {"item": "<item name on the card>", "rows": [{"date": "<exactly as written, e.g. 12/12>",
"received": <int or null>, "issued": <int or null>, "balance": <int or null>, "note": "<to/from, or ''>",
"unclear": <true if you had to guess any number>}]}. Copy every number exactly as written;
do not correct the arithmetic."""


def read_bin_card(s: Session, facility_id: str, image_b64: str, mime: str, today: date) -> dict:
    """Photo of a bin card -> rows -> balance check -> drafts for a person to confirm."""
    f = s.get(Facility, facility_id)
    msg = Message(facility_id=facility_id, role="user", text="[photo of a bin card]", created_at=utcnow())
    s.add(msg)
    s.flush()
    m = llm.chat([{"role": "user", "content": [
        {"type": "text", "text": BIN_CARD_PROMPT.replace("{today}", today.isoformat())},
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}}]}], max_tokens=1500)
    model = m.pop("_model", None)
    raw = _clean(m.get("content") or "")
    raw = re.sub(r"^```(json)?|```$", "", raw.strip(), flags=re.M).strip()
    try:
        card = json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        card = json.loads(raw[start:end + 1]) if start >= 0 else {"rows": []}
    turn = Turn(s, f, today, msg)
    item = find_item(s, card.get("item") or "")
    checked = check_balances(card.get("rows", []))
    if item:
        for r in checked:
            on = _card_date(r.get("date"), today)
            flags = list(r["flags"])
            for kind, field in (("receive", "received"), ("issue", "issued")):
                if r.get(field):
                    res = turn._draft(kind, item.id, r[field], to=r.get("note") if kind == "issue" else None,
                                      on=on.isoformat() if on else None, flags=flags)
                    if kind == "issue" and res.get("flags"):
                        # Backdated issues: today's shelf check doesn't apply.
                        turn.drafts[-1].flags = flags
    errors = [r for r in checked if any("balance" in fl for fl in r["flags"])]
    reply = (f"I read {len(checked)} lines for {item.name if item else card.get('item', 'an unknown item')}"
             + (f" and drafted {len(turn.drafts)} entries" if turn.drafts else "")
             + (f". {len(errors)} line{'s' if len(errors) != 1 else ''} don't add up: please check before confirming."
                if errors else ". The balances add up.")
             + ("" if item else " I couldn't match the item name; tell me what it is."))
    out = Message(facility_id=facility_id, role="agent", text=reply,
                  actions=[{"draft_id": d.id} for d in turn.drafts], created_at=utcnow())
    s.add(out)
    s.flush()
    return {"reply": reply, "rows": checked, "item": item.name if item else card.get("item"),
            "drafts": [draft_dict(s, d) for d in turn.drafts], "mode": "model", "model": model, "steps": []}


def check_balances(rows: list[dict]) -> list[dict]:
    """Recompute each running balance and flag the ones that don't add up."""
    out, prev = [], None
    for r in rows:
        r = dict(r)
        r["flags"] = ["number hard to read"] if r.get("unclear") else []
        rec, iss, bal = (int(r.get(k) or 0) for k in ("received", "issued", "balance"))
        if prev is not None and r.get("balance") is not None:
            expected = prev + rec - iss
            if expected != bal:
                r["flags"].append(f"balance should be {expected}, card says {bal}")
            r["expected_balance"] = expected
        if r.get("balance") is not None:
            prev = bal
        elif prev is not None:
            prev = prev + rec - iss
        out.append(r)
    return out


def _card_date(text: str | None, today: date) -> date | None:
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y"):
        try:
            d = datetime.strptime(text, fmt).date()
            return d if d <= today else None
        except ValueError:
            pass
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})$", text.strip())
    if m and int(m.group(2)) > 12:  # a model wrote year-day-month
        text = f"{m.group(2)}/{m.group(3)}"
    m = re.match(r"(\d{1,2})[/.-](\d{1,2})$", text.strip())
    if m:
        try:
            d = date(today.year, int(m.group(2)), int(m.group(1)))
            return d if d <= today else date(today.year - 1, d.month, d.day)
        except ValueError:
            return None
    return None
