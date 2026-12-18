"""The behaviours that make StockTrack trustworthy enough to move medicines."""
from datetime import timedelta

import pytest
from sqlalchemy import select

from stocktrack import drafts, ledger, transfers
from stocktrack.agent import autopilot, chat, planner
from stocktrack.insight import positions
from stocktrack.ledger import LedgerError
from stocktrack.models import Batch, Draft, Facility, Item, Message, Proposal
from stocktrack.safety import find_donors

from .conftest import COORD, staff


def pos(s, today, fid, iid):
    return next(p for p in positions(s, today, facility_id=fid, item_id=iid))


# --- ledger --------------------------------------------------------------------------

def test_seeded_ledger_balances(s):
    v = ledger.verify(s)
    assert v["ok"] and v["network_total"] == 0 and v["events"] > 5000


def test_unbalanced_event_is_refused(s, today):
    b = s.scalars(select(Batch)).first()
    with pytest.raises(LedgerError):
        ledger.record(s, kind="bad", facility_id="ikorodu-gh", item_id=b.item_id, on=today,
                      lines=[("ikorodu-gh", b.id, "on_hand", 5)])


def test_issue_uses_first_expiry_first(s, today):
    before = pos(s, today, "maryland-sh", "oxytocin").batches
    ledger.issue(s, "maryland-sh", "oxytocin", 10, today)
    after = pos(s, today, "maryland-sh", "oxytocin").batches
    assert after[0]["qty"] == before[0]["qty"] - 10 and after[1]["qty"] == before[1]["qty"]


def test_cannot_issue_more_than_usable(s, today):
    with pytest.raises(LedgerError):
        ledger.issue(s, "ikorodu-gh", "oxytocin", 10_000, today)


def test_idempotency_key_records_once(s, today):
    ledger.issue(s, "maryland-sh", "oxytocin", 3, today, idem_key="phone-1-op-7")
    _, created = ledger.issue(s, "maryland-sh", "oxytocin", 3, today, idem_key="phone-1-op-7")
    assert not created


def test_expired_batches_are_never_usable(s, today):
    b = Batch(id="x-old", item_id="act", lot="OLD", expiry=today - timedelta(days=1))
    s.add(b)
    s.flush()
    ledger.record(s, kind="receive", facility_id="isolo-phc", item_id="act", on=today - timedelta(days=30),
                  lines=[("isolo-phc", b.id, "supplier", -50), ("isolo-phc", b.id, "on_hand", 50)])
    p = pos(s, today, "isolo-phc", "act")
    assert p.on_hand - p.usable == 50
    ledger.expire_due(s, "isolo-phc", "act", today)
    assert pos(s, today, "isolo-phc", "act").on_hand == p.on_hand - 50


# --- forecasting and safety --------------------------------------------------------------

def test_unmet_requests_count_as_demand(s, today):
    p = pos(s, today, "ikorodu-gh", "rdt")
    assert p.usable == 0 and p.demand_per_day > 10 and p.status == "stocked_out"


def test_projected_expiry_found(s, today):
    p = pos(s, today, "maryland-sh", "oxytocin")
    assert p.at_risk > 0 and p.spare >= p.at_risk


def test_rules_rule_out_unsafe_donors(s, today):
    item = s.get(Item, "oxytocin")
    rec = s.get(Facility, "ikorodu-gh")
    p = {x.facility_id: x for x in positions(s, today, item_id="oxytocin")}
    eligible, out, _ = find_donors(item, rec, 60, 7, list(s.scalars(select(Facility))), p, today)
    reasons = {c.donor_id: c.reason for c in out}
    assert eligible[0].donor_id == "maryland-sh" and eligible[0].rescues > 0
    assert "licence lapsed" in reasons["ojota-cc"]
    assert "cold storage" in reasons["ketu-phc"]
    assert "not trusted" in reasons["ogudu-mc"]
    assert "too far" in reasons["epe-gh"]


def test_controlled_medicine_never_matched(s, today):
    item = s.get(Item, "pethidine")
    eligible, _, blocked = find_donors(item, s.get(Facility, "ikorodu-gh"), 5, 1,
                                       list(s.scalars(select(Facility))), {}, today)
    assert not eligible and "controlled" in blocked
    with pytest.raises(LedgerError):
        transfers.create(s, item_id="pethidine", donor_id="agege-gh", recipient_id="ikorodu-gh",
                         qty=1, on=today, actor="t")


# --- the agent ------------------------------------------------------------------------------

def test_scan_finds_the_work(s, today):
    props = planner.scan(s, today)
    kinds = {(p.kind, p.item_id) for p in props}
    assert ("transfer", "oxytocin") in kinds
    assert ("escalate", "pethidine") in kinds
    assert ("recount", "oxytocin") in kinds
    assert ("expiry_alert", "amoxicillin") in kinds
    oxy = next(p for p in props if p.kind == "transfer" and p.item_id == "oxytocin")
    assert oxy.urgency == 1 and oxy.plan["legs"][0]["donor_id"] == "maryland-sh"


def test_scan_never_promises_the_same_units_twice(s, today):
    props = planner.scan(s, today)
    given: dict[tuple, int] = {}
    for p in props:
        for leg in p.plan.get("legs", []):
            given[(leg["donor_id"], p.item_id)] = given.get((leg["donor_id"], p.item_id), 0) + leg["qty"]
    for (donor, item), qty in given.items():
        assert qty <= pos(s, today, donor, item).spare


def test_rescan_keeps_proposals_that_are_still_needed(s, today):
    first = {p.id for p in planner.scan(s, today)}
    again = {p.id for p in planner.scan(s, today)}
    assert first and first == again  # same ids, so buttons in old messages keep working


def test_stock_on_its_way_counts_against_a_shortage(s, today):
    ask = next(p for p in planner.scan(s, today)
               if p.kind == "transfer" and p.facility_id == "ikorodu-gh" and p.item_id == "oxytocin")
    planner.approve(s, ask, "pharmacist", today)
    again = planner.scan(s, today)
    assert not any(p.kind == "transfer" and p.facility_id == "ikorodu-gh" and p.item_id == "oxytocin"
                   for p in again)


# --- the agent acting on its own ------------------------------------------------------------

def _alerts(s, fid):
    return s.scalars(select(Message).where(Message.facility_id == fid, Message.kind != "chat")).all()


def test_round_tells_the_short_store_and_asks_the_donor(s, today):
    autopilot.run_round(s, today, "test")
    mine = [m.text for m in _alerts(s, "ikorodu-gh")]
    theirs = [m.text for m in _alerts(s, "maryland-sh")]
    assert any("Oxytocin" in t and "asked" in t for t in mine)
    assert any("Ikorodu" in t and "Can you send" in t for t in theirs)
    msg = next(m for m in _alerts(s, "maryland-sh") if "Can you send" in m.text)
    assert msg.actions and "proposal_id" in msg.actions[0]


def test_donor_is_told_when_the_amount_asked_for_changes(s, today):
    autopilot.run_round(s, today, "test")
    ask = next(m for m in _alerts(s, "maryland-sh") if "Can you send" in m.text and "Oxytocin" in m.text)
    # Ikorodu turns patients away: the need grows, so the amount asked of Maryland must too.
    ledger.unmet(s, "ikorodu-gh", "oxytocin", 120, today)
    autopilot.run_round(s, today, "test")
    fixes = [m for m in _alerts(s, "maryland-sh") if m.text.startswith("Correction") and "Oxytocin" in m.text]
    assert len(fixes) == 1 and fixes[0].actions == ask.actions
    p = s.get(Proposal, ask.actions[0]["proposal_id"])
    qty = next(l["qty"] for l in p.plan["legs"] if l["donor_id"] == "maryland-sh")
    assert f"needs {qty} amps" in fixes[0].text
    assert autopilot.run_round(s, today, "test")["messages"] == 0


def test_round_says_nothing_twice(s, today):
    first = autopilot.run_round(s, today, "test")["messages"]
    assert first > 0
    assert autopilot.run_round(s, today, "test")["messages"] == 0


def test_transfer_steps_are_reported_to_the_other_side(s, today):
    autopilot.run_round(s, today, "test")
    t = transfers.create(s, item_id="oxytocin", donor_id="maryland-sh", recipient_id="ikorodu-gh",
                         qty=20, on=today, actor="t")
    autopilot.run_round(s, today, "test")
    assert any("approved 20 amps" in m.text for m in _alerts(s, "ikorodu-gh"))
    transfers.dispatch(s, t, today, "rider", cold_box_confirmed=True)
    transfers.receive(s, t, 20, today, "store")
    autopilot.run_round(s, today, "test")
    assert any("received 20 amps" in m.text and "Thank you" in m.text for m in _alerts(s, "maryland-sh"))


def test_round_never_moves_stock(s, today):
    before = ledger.verify(s)["events"]
    autopilot.run_round(s, today, "test")
    assert ledger.verify(s)["events"] == before


def test_agent_alerts_reach_chat_with_buttons(client):
    client.post("/api/agent/scan", headers=COORD)
    hist = client.get("/api/chat", headers=staff("maryland-sh", "pharmacist")).json()
    ask = next(m for m in hist if m["kind"] == "alert" and m["proposals"])
    assert ask["proposals"][0]["can_decide"]
    last = hist[-1]["id"]
    assert client.get(f"/api/chat?after={last}", headers=staff("maryland-sh", "pharmacist")).json() == []


# --- transfers ----------------------------------------------------------------------------

def test_transfer_lifecycle_conserves_stock(s, today):
    donor_before = pos(s, today, "maryland-sh", "oxytocin")
    t = transfers.create(s, item_id="oxytocin", donor_id="maryland-sh", recipient_id="ikorodu-gh",
                         qty=40, on=today, actor="t")
    assert pos(s, today, "maryland-sh", "oxytocin").usable == donor_before.usable - 40
    with pytest.raises(LedgerError):  # reserved units can't be promised again
        transfers.create(s, item_id="oxytocin", donor_id="maryland-sh", recipient_id="ikorodu-gh",
                         qty=donor_before.usable, on=today, actor="t")
    rec_before = pos(s, today, "ikorodu-gh", "oxytocin").usable
    with pytest.raises(LedgerError, match="cold box"):
        transfers.dispatch(s, t, today, "rider")
    transfers.dispatch(s, t, today, "rider", cold_box_confirmed=True)
    assert pos(s, today, "ikorodu-gh", "oxytocin").usable == rec_before  # in transit: usable nowhere
    transfers.receive(s, t, 38, today, "pharmacist")
    assert pos(s, today, "ikorodu-gh", "oxytocin").usable == rec_before + 38
    assert t.status == "disputed"  # 2 missing: posted to loss, dispute opened
    transfers.resolve(s, t, "coord", "two amps broke in transit")
    assert t.status == "completed"
    assert ledger.verify(s)["ok"]


def test_full_receipt_completes(s, today):
    t = transfers.create(s, item_id="amoxicillin", donor_id="mushin-gh", recipient_id="isolo-phc",
                         qty=100, on=today, actor="t")
    transfers.dispatch(s, t, today, "rider")  # not cold chain: no cold box needed
    transfers.receive(s, t, 100, today, "p")
    assert t.status == "completed" and [h["status"] for h in t.history] == [
        "requested", "reserved", "dispatched", "completed"]


def test_rejected_request_moves_nothing(s, today):
    before = pos(s, today, "maryland-sh", "oxytocin").usable
    t = transfers.request(s, item_id="oxytocin", donor_id="maryland-sh", recipient_id="ikorodu-gh",
                          qty=30, on=today, actor="t")
    assert pos(s, today, "maryland-sh", "oxytocin").usable == before
    transfers.reject(s, t, "maryland pharmacist", "keeping it for a scheduled C-section list")
    assert t.status == "rejected" and pos(s, today, "maryland-sh", "oxytocin").usable == before
    with pytest.raises(LedgerError):
        transfers.approve(s, t, today, "x")


def test_reversal_undoes_an_entry(s, today):
    before = pos(s, today, "maryland-sh", "oxytocin").usable
    ev, _ = ledger.issue(s, "maryland-sh", "oxytocin", 10, today)
    ledger.reverse(s, ev.id, today, "pharmacist", "typed 10 instead of 1")
    assert pos(s, today, "maryland-sh", "oxytocin").usable == before
    with pytest.raises(LedgerError):
        ledger.reverse(s, ev.id, today, "pharmacist", "again")
    assert ledger.verify(s)["ok"]


def test_cannot_reverse_a_receipt_already_used(s, today):
    b = Batch(id="t-new", item_id="ors", lot="NEW", expiry=today + timedelta(days=300))
    s.add(b)
    s.flush()
    ev, _ = ledger.receive(s, "ketu-phc", b, 10, today)
    ledger.write_off(s, "ketu-phc", "ors", 5, today, reason="damaged", batch_id=b.id)
    with pytest.raises(LedgerError, match="already been used"):
        ledger.reverse(s, ev.id, today, "p", "wrong receipt")


def test_write_off_moves_to_damaged(s, today):
    before = pos(s, today, "agege-gh", "ors").usable
    ledger.write_off(s, "agege-gh", "ors", 4, today, reason="damaged")
    assert pos(s, today, "agege-gh", "ors").usable == before - 4 and ledger.verify(s)["ok"]


def test_cancel_returns_stock(s, today):
    before = pos(s, today, "maryland-sh", "oxytocin").usable
    t = transfers.create(s, item_id="oxytocin", donor_id="maryland-sh", recipient_id="ikorodu-gh",
                         qty=20, on=today, actor="t")
    transfers.cancel(s, t, today, "t")
    assert pos(s, today, "maryland-sh", "oxytocin").usable == before


# --- chat and drafts ------------------------------------------------------------------------

def test_pidgin_message_becomes_drafts_not_records(s, today):
    events = ledger.verify(s)["events"]
    out = chat.respond(s, "ikorodu-gh",
                       "Gave labour ward 20 oxy amp this morning. OPD ask for malaria test kit 10 but we no get.",
                       today)
    kinds = sorted((d["kind"], d["item_id"], d["quantity"]) for d in out["drafts"])
    assert kinds == [("issue", "oxytocin", 20), ("unmet", "rdt", 10)]
    assert ledger.verify(s)["events"] == events  # nothing recorded until confirmed


def test_confirming_a_draft_records_it_once(s, today):
    out = chat.respond(s, "ikorodu-gh", "gave theatre 5 oxy", today)
    d = s.get(Draft, out["drafts"][0]["id"])
    drafts.confirm(s, d, "bisi", today)
    with pytest.raises(LedgerError):
        drafts.confirm(s, d, "bisi", today)


def test_count_updates_trust(s, today):
    d = Draft(facility_id="ogudu-mc", kind="count", item_id="oxytocin", quantity=190, detail={}, flags=[])
    s.add(d)
    s.flush()
    assert pos(s, today, "ogudu-mc", "oxytocin").confidence < 0.35
    drafts.confirm(s, d, "ada", today)
    p = pos(s, today, "ogudu-mc", "oxytocin")
    assert p.usable == 190 and p.confidence == 1.0


def test_bin_card_balance_errors_are_flagged():
    rows = chat.check_balances([
        {"balance": 420}, {"issued": 60, "balance": 360}, {"received": 200, "balance": 560},
        {"issued": 200, "balance": 380}, {"issued": 45, "balance": 335}])
    assert [bool(r["flags"]) for r in rows] == [False, False, False, True, False]
    assert rows[3]["expected_balance"] == 360


# --- API access control ---------------------------------------------------------------------

def test_staff_cannot_see_another_facilitys_stock(client):
    assert client.get("/api/facilities/maryland-sh/stock", headers=staff("ikorodu-gh")).status_code == 403
    assert client.get("/api/facilities/ikorodu-gh/stock", headers=staff("ikorodu-gh")).status_code == 200
    net = client.get("/api/network", headers=staff("ikorodu-gh")).json()
    other = next(f for f in net["facilities"] if f["id"] == "maryland-sh")
    assert all("usable" not in i for i in other["items"])


def test_only_the_donor_pharmacist_or_coordinator_approves(client):
    props = client.get("/api/proposals", headers=COORD).json()
    oxy = next(p for p in props if p["kind"] == "transfer" and p["item_id"] == "oxytocin")
    assert client.post(f"/api/proposals/{oxy['id']}/approve", headers=staff("ikorodu-gh", "pharmacist")).status_code == 403
    assert client.post(f"/api/proposals/{oxy['id']}/approve", headers=staff("maryland-sh", "storekeeper")).status_code == 403
    r = client.post(f"/api/proposals/{oxy['id']}/approve", headers=staff("maryland-sh", "pharmacist"))
    assert r.status_code == 200 and r.json()["transfers"]
    tid = r.json()["transfers"][0]
    assert client.post(f"/api/transfers/{tid}/dispatch", json={"cold_box_confirmed": True},
                       headers=staff("maryland-sh", "rider")).status_code == 200
    assert client.post(f"/api/transfers/{tid}/receive", headers=staff("maryland-sh", "pharmacist")).status_code == 403
    assert client.post(f"/api/transfers/{tid}/receive", headers=staff("ikorodu-gh")).status_code == 200
    assert client.get("/api/ledger/verify").json()["ok"]


def test_offline_sync_detects_conflicts(client):
    h = staff("ikorodu-gh")
    usable = next(x for x in client.get("/api/facilities/ikorodu-gh/stock", headers=h).json()
                  if x["item_id"] == "oxytocin")["usable"]
    phone_a = {"device_id": "phone-a", "ops": [
        {"op": "issue", "item_id": "oxytocin", "quantity": usable, "idem_key": "a-1"}]}
    phone_b = {"device_id": "phone-b", "ops": [
        {"op": "issue", "item_id": "oxytocin", "quantity": 5, "idem_key": "b-1"},
        {"op": "unmet", "item_id": "rdt", "quantity": 8, "idem_key": "b-2"}]}
    assert [r["status"] for r in client.post("/api/sync", json=phone_a, headers=h).json()["results"]] == ["ok"]
    # Phone A replays after a flaky connection: applied once only.
    assert [r["status"] for r in client.post("/api/sync", json=phone_a, headers=h).json()["results"]] == ["duplicate"]
    # Phone B also issued the last units while offline: a conflict, not a negative balance.
    assert [r["status"] for r in client.post("/api/sync", json=phone_b, headers=h).json()["results"]] == ["conflict", "ok"]
    assert client.get("/api/ledger/verify").json()["ok"]


def test_request_approve_flow_over_api(client):
    r = client.post("/api/transfers", json={"item_id": "oxytocin", "donor_id": "maryland-sh", "quantity": 20},
                    headers=staff("ikorodu-gh", "pharmacist"))
    tid = r.json()["id"]
    assert r.json()["status"] == "requested"
    assert client.post(f"/api/transfers/{tid}/approve", headers=staff("ikorodu-gh", "pharmacist")).status_code == 403
    assert client.post(f"/api/transfers/{tid}/approve", headers=staff("maryland-sh", "pharmacist")).json()["status"] == "reserved"
    assert client.post(f"/api/transfers/{tid}/dispatch", headers=staff("maryland-sh", "rider")).status_code == 409
    r = client.post(f"/api/transfers/{tid}/dispatch", json={"cold_box_confirmed": True}, headers=staff("maryland-sh", "rider"))
    assert r.json()["status"] == "dispatched"
    r = client.post(f"/api/transfers/{tid}/receive", json={"received_qty": 20}, headers=staff("ikorodu-gh"))
    assert r.json()["status"] == "completed"


def test_match_explains_every_facility(client):
    r = client.get("/api/match", params={"recipient": "ikorodu-gh", "item": "oxytocin"}, headers=COORD).json()
    assert r["eligible"][0]["donor_id"] == "maryland-sh"
    assert len(r["eligible"]) + len(r["ruled_out"]) == 10 and not r["escalate"]
    r = client.get("/api/match", params={"recipient": "ikorodu-gh", "item": "pethidine"}, headers=COORD).json()
    assert r["blocked"] and r["escalate"] and not r["eligible"]


def test_simulation_is_deterministic_and_helps():
    from stocktrack.simulate import replay
    a, b = replay(worlds=2), replay(worlds=2)
    assert a["summary"] == b["summary"]
    by = {m["metric"]: m for m in a["summary"]}
    assert by["stockout_days"]["change_pct_mean"] < 0 and by["unmet_units"]["change_pct_mean"] < 0


def test_receipt_confirmed_offline_syncs_once(client):
    r = client.post("/api/transfers", json={"item_id": "amoxicillin", "donor_id": "mushin-gh", "quantity": 50},
                    headers=staff("isolo-phc", "pharmacist"))
    tid = r.json()["id"]
    client.post(f"/api/transfers/{tid}/approve", headers=staff("mushin-gh", "pharmacist"))
    client.post(f"/api/transfers/{tid}/dispatch", headers=staff("mushin-gh", "rider"))
    queue = {"device_id": "isolo-phone", "ops": [
        {"op": "transfer-receive", "transfer_id": tid, "item_id": "amoxicillin", "quantity": 50, "idem_key": "isolo-1"}]}
    first = client.post("/api/sync", json=queue, headers=staff("isolo-phc")).json()["results"]
    again = client.post("/api/sync", json=queue, headers=staff("isolo-phc")).json()["results"]
    assert first[0]["status"] == "ok" and again[0]["status"] == "duplicate"
    assert client.get("/api/transfers", headers=COORD).json()[0]["status"] == "completed"
    assert client.get("/api/ledger/verify").json()["ok"]
