"""A simulated network of fictional Lagos facilities with 60 days of history.

Every number is made up. The scenarios are chosen so the agent has real work:
a maternity shortage it can solve with stock about to expire elsewhere, a
diagnostic shortage nobody can cover, a controlled medicine it must refuse
to move, a stale count blocking a donor, and stock about to be wasted.
"""
from datetime import date, timedelta
import random

from sqlalchemy.orm import Session

from .db import Base
from .ledger import record
from .models import CONSUMED, ON_HAND, SUPPLIER, Batch, ExpectedDelivery, Facility, Item

HISTORY_DAYS = 60

FACILITIES = [
    # id, name, kind, area, lat, lon, cold_chain
    ("ikorodu-gh", "Ikorodu General Hospital", "public_hospital", "Ikorodu", 6.6194, 3.5105, True),
    ("maryland-sh", "Maryland Specialist Hospital", "private_clinic", "Maryland", 6.5720, 3.3650, True),
    ("ogudu-mc", "Ogudu Maternity Centre", "private_clinic", "Ogudu", 6.5720, 3.3920, True),
    ("ketu-phc", "Ketu Primary Health Centre", "phc", "Ketu", 6.5967, 3.3920, False),
    ("ojota-cc", "Ojota Community Clinic", "private_clinic", "Ojota", 6.5850, 3.3800, True),
    ("agege-gh", "Agege General Hospital", "public_hospital", "Agege", 6.6180, 3.3209, True),
    ("ikeja-phc", "Ikeja Primary Health Centre", "phc", "Ikeja", 6.6018, 3.3515, True),
    ("mushin-gh", "Mushin General Hospital", "public_hospital", "Mushin", 6.5273, 3.3540, True),
    ("isolo-phc", "Isolo Primary Health Centre", "phc", "Isolo", 6.5340, 3.3220, False),
    ("lekki-fc", "Lekki Family Clinic", "private_clinic", "Lekki", 6.4478, 3.4723, True),
    ("epe-gh", "Epe General Hospital", "public_hospital", "Epe", 6.5841, 3.9834, True),
]

ITEMS = [
    # id, name, unit, cold, controlled, naira, aliases
    ("oxytocin", "Oxytocin 10 IU injection", "amp", True, False, 450, ["oxy", "oxytocin", "pitocin"]),
    ("misoprostol", "Misoprostol 200 mcg", "tab", False, False, 120, ["miso", "misoprostol", "cytotec"]),
    ("mgso4", "Magnesium sulfate 50% injection", "amp", False, False, 900, ["mag", "mgso4", "magnesium"]),
    ("amoxicillin", "Amoxicillin 500 mg", "cap", False, False, 40, ["amox", "amoxil", "amoxicillin"]),
    ("act", "Artemether-lumefantrine 20/120", "pack", False, False, 1500, ["act", "coartem", "al", "lonart"]),
    ("rdt", "Malaria rapid diagnostic test", "test", False, False, 600, ["rdt", "malaria test", "test kit", "mrdt"]),
    ("ors", "ORS + zinc co-pack", "pack", False, False, 350, ["ors", "zinc"]),
    ("pethidine", "Pethidine 100 mg injection", "amp", False, True, 2500, ["pethidine", "peth"]),
    ("insulin", "Insulin (soluble) 100 IU/ml", "vial", True, False, 4500, ["insulin"]),
]

# Typical daily use by facility kind.
BASE_RATE = {
    "oxytocin": {"public_hospital": 5, "private_clinic": 2, "phc": 1.5},
    "misoprostol": {"public_hospital": 6, "private_clinic": 3, "phc": 2},
    "mgso4": {"public_hospital": 2, "private_clinic": 1, "phc": 0.5},
    "amoxicillin": {"public_hospital": 40, "private_clinic": 20, "phc": 25},
    "act": {"public_hospital": 12, "private_clinic": 6, "phc": 10},
    "rdt": {"public_hospital": 22, "private_clinic": 10, "phc": 18},
    "ors": {"public_hospital": 8, "private_clinic": 3, "phc": 6},
    "pethidine": {"public_hospital": 1, "private_clinic": 0.5, "phc": 0},
    "insulin": {"public_hospital": 1.5, "private_clinic": 1, "phc": 0},
}

# Hand-set situations: (facility, item) -> dict(rate, final=[(qty, expiry offset)], eta, out_days_ago)
SCENARIOS = {
    ("ikorodu-gh", "oxytocin"): {"rate": 7, "final": [(26, 220)], "eta": 8},
    ("maryland-sh", "oxytocin"): {"rate": 2, "final": [(90, 30), (60, 300)], "eta": 20},
    ("ogudu-mc", "oxytocin"): {"rate": 2, "final": [(200, 260)], "eta": 25},
    ("ketu-phc", "oxytocin"): {"rate": 1.5, "final": [(80, 200)], "eta": 30},
    ("ojota-cc", "oxytocin"): {"rate": 1.5, "final": [(100, 240)], "eta": 30},
    ("epe-gh", "oxytocin"): {"rate": 3, "final": [(180, 280)], "eta": 30},
    ("ikorodu-gh", "pethidine"): {"rate": 1, "final": [(1, 200)], "eta": None},
    ("mushin-gh", "amoxicillin"): {"rate": 30, "final": [(3000, 25)], "eta": 40},
    ("ikorodu-gh", "rdt"): {"rate": 25, "final": [], "eta": 12, "out_days_ago": 4},
    ("ketu-phc", "rdt"): {"rate": 18, "final": [(30, 300)], "eta": 14},
    ("isolo-phc", "rdt"): {"rate": 18, "final": [(20, 300)], "eta": 15},
}

STALE_COUNT = {"ogudu-mc": 25}
LAPSED_LICENCE = {"ojota-cc": 12}


def reset(engine) -> None:
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


def seed(s: Session, today: date, rng_seed: int = 7) -> None:
    rng = random.Random(rng_seed)
    for fid, name, kind, area, lat, lon, cold in FACILITIES:
        s.add(Facility(
            id=fid, name=name, kind=kind, area=area, lat=lat, lon=lon, cold_chain=cold,
            licence_valid_until=today + timedelta(days=-LAPSED_LICENCE[fid] if fid in LAPSED_LICENCE else 200),
            last_count_on=today - timedelta(days=STALE_COUNT.get(fid, rng.randint(0, 5))),
        ))
    for iid, name, unit, cold, controlled, cost, aliases in ITEMS:
        s.add(Item(id=iid, name=name, unit=unit, cold_chain=cold, controlled=controlled,
                   unit_cost=cost, aliases=aliases))
    s.flush()

    start = today - timedelta(days=HISTORY_DAYS)
    lot_no = 1000
    for fid, _, kind, *_ in FACILITIES:
        for iid, *_ in ITEMS:
            spec = SCENARIOS.get((fid, iid))
            base = BASE_RATE[iid][kind]
            if base == 0 and not spec:
                continue
            if spec is None:
                eta = rng.randint(12, 28)
                if iid == "rdt":
                    days = eta + rng.randint(4, 12)  # malaria tests are tight everywhere
                else:
                    days = eta + 3 + rng.randint(10, 40)
                spec = {"rate": base * rng.uniform(0.8, 1.25), "eta": eta,
                        "final": [(max(int(base * days), 1), rng.randint(120, 400))]}
            rate = spec["rate"]

            # Daily demand for the history window.
            daily = [max(int(round(rng.gauss(rate, rate * 0.35))), 0) for _ in range(HISTORY_DAYS)]
            out_from = HISTORY_DAYS - spec.get("out_days_ago", 0)
            served = [d if i < out_from else 0 for i, d in enumerate(daily)]

            # One historical batch that is used up by today (expires tomorrow, so FEFO takes it first),
            # plus the batches that make up today's shelf.
            lot_no += 1
            old = Batch(id=f"{fid}-{iid}-L{lot_no}", item_id=iid, lot=f"L{lot_no}",
                        expiry=today + timedelta(days=1))
            s.add(old)
            finals = []
            for qty, exp_off in spec["final"]:
                lot_no += 1
                b = Batch(id=f"{fid}-{iid}-L{lot_no}", item_id=iid, lot=f"L{lot_no}",
                          expiry=today + timedelta(days=exp_off))
                s.add(b)
                finals.append((b, qty))
            s.flush()

            if sum(served):
                record(s, kind="receive", facility_id=fid, item_id=iid, on=start,
                       lines=[(fid, old.id, SUPPLIER, -sum(served)), (fid, old.id, ON_HAND, sum(served))],
                       note="opening stock", flush=False)
            for b, qty in finals:
                received = start + timedelta(days=rng.randint(5, HISTORY_DAYS - 3))
                record(s, kind="receive", facility_id=fid, item_id=iid, on=received,
                       lines=[(fid, b.id, SUPPLIER, -qty), (fid, b.id, ON_HAND, qty)], note="delivery", flush=False)
            for i, (d, got) in enumerate(zip(daily, served)):
                on = start + timedelta(days=i + 1)
                if got:
                    record(s, kind="issue", facility_id=fid, item_id=iid, on=on, actor="storekeeper",
                           lines=[(fid, old.id, ON_HAND, -got), (fid, old.id, CONSUMED, got)], flush=False)
                if d > got:
                    record(s, kind="unmet", facility_id=fid, item_id=iid, on=on, lines=[],
                           quantity=d - got, actor="storekeeper", flush=False)
            if spec.get("eta"):
                s.add(ExpectedDelivery(facility_id=fid, item_id=iid,
                                       quantity=int(rate * 30), eta=today + timedelta(days=spec["eta"])))
    s.flush()
