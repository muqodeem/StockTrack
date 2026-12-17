"""The behaviours that make StockTrack trustworthy enough to move medicines."""
from datetime import timedelta

import pytest
from sqlalchemy import select

from stocktrack import drafts, ledger, transfers
from stocktrack.agent import chat, planner
from stocktrack.insight import positions
from stocktrack.ledger import LedgerError
from stocktrack.models import Batch, Draft, Facility, Item, Proposal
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


def test_rescan_supersedes_old_proposals(s, today):
    first = planner.scan(s, today)
    planner.scan(s, today)
    assert all(p.status == "superseded" for p in first)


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
    transfers.dispatch(s, t, today, "rider")
    assert pos(s, today, "ikorodu-gh", "oxytocin").usable == rec_before  # in transit: usable nowhere
    transfers.receive(s, t, 38, today, "pharmacist")
    assert pos(s, today, "ikorodu-gh", "oxytocin").usable == rec_before + 38
    assert ledger.verify(s)["ok"]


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
    assert client.post(f"/api/transfers/{tid}/dispatch", headers=staff("maryland-sh", "rider")).status_code == 200
    assert client.post(f"/api/transfers/{tid}/receive", headers=staff("maryland-sh", "pharmacist")).status_code == 403
    assert client.post(f"/api/transfers/{tid}/receive", headers=staff("ikorodu-gh")).status_code == 200
    assert client.get("/api/ledger/verify").json()["ok"]
