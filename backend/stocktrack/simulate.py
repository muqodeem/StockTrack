"""90-day impact replay: the same network, the same demand, with and without StockTrack.

Each "world" draws demand, supply delays, partial fills and short-dated deliveries
from one random seed. Both arms see exactly the same draws. The baseline plans
alone: when it runs out it waits, then makes an emergency purchase. The StockTrack
arm runs the agent every BRIDGE_RUN_DAYS days, and moves stock between facilities
under the same safety rules the live system uses (licence, cold chain, travel time,
donor keeps three weeks, batch must outlive the recipient's use, controlled
medicines never move). Transfers on the same run between the same two facilities
share one trip.

Every cost and emission factor below is an illustrative assumption, not a measurement.
"""
from collections import defaultdict
from dataclasses import dataclass, field
import math
import random
import statistics

from .safety import MAX_COLD_CHAIN_MINUTES, MAX_MINUTES, ROAD_FACTOR, ROAD_SPEED_KMH
from .seed import BASE_RATE, FACILITIES, ITEMS, LAPSED_LICENCE

DAYS = 90
BRIDGE_RUN_DAYS = 3
DONOR_KEEP_DAYS = 21
SAFETY_DAYS = 3
ORDER_CYCLE_DAYS = 30
EMERGENCY_MARKUP = 1.6            # emergency buys cost 60% more (assumption)
EMERGENCY_LEAD_DAYS = 2
EMERGENCY_COVER_DAYS = 10
UNIT_KG = {"amp": 0.012, "tab": 0.0012, "cap": 0.0015, "pack": 0.03, "test": 0.02, "vial": 0.02}
WASTE_KG_CO2E = 2.0               # high-temperature incineration of pharmaceutical waste, per kg (assumption)
TRIP_KG_CO2E_PER_KM = 0.12        # motorbike courier with a cold box, per km (assumption)
SHORT_DATED_SHARE = 0.18          # share of deliveries that arrive with 25–70 days of shelf life
EMERGENCY_TRIP_KM = 30            # a dedicated distributor run for each emergency purchase (assumption)
MIN_MOVE_DAYS = 2                 # don't send a courier for less than two days of the recipient's use


@dataclass
class Lot:
    expiry: int  # day index
    qty: int


@dataclass
class Totals:
    stockout_days: int = 0
    unmet_units: int = 0
    demand_units: int = 0
    expired_units: int = 0
    expired_value: float = 0.0
    waste_kg: float = 0.0
    emergency_buys: int = 0
    emergency_spend: float = 0.0
    transfers: int = 0
    units_moved: int = 0
    units_rescued: int = 0
    trips: int = 0
    km: float = 0.0
    co2e_kg: float = 0.0
    daily: list = field(default_factory=list)


def _km(a, b) -> float:
    r = 6371.0
    p1, p2 = math.radians(a[4]), math.radians(b[4])
    dp, dl = p2 - p1, math.radians(b[5] - a[5])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h)) * ROAD_FACTOR


def _tour_km(nodes: list) -> float:
    route, left = [nodes[0]], nodes[1:]
    while left:
        nxt = min(left, key=lambda n: _km(route[-1], n))
        route.append(nxt)
        left.remove(nxt)
    return sum(_km(a, b) for a, b in zip(route, route[1:] + route[:1]))


def _world(seed: int):
    """Draw everything random for one world, shared by both arms."""
    rng = random.Random(seed)
    items = {i[0]: i for i in ITEMS}
    rates, opening, deliveries, demand = {}, {}, defaultdict(list), {}
    for f in FACILITIES:
        for iid in items:
            base = BASE_RATE[iid][f[2]]
            if base == 0:
                continue
            rate = base * rng.uniform(0.6, 1.5)
            rates[(f[0], iid)] = rate
            # Opening shelf: 5–55 days of stock in one or two lots.
            lots = []
            for _ in range(rng.choice([1, 2])):
                lots.append(Lot(expiry=rng.randint(20, 400), qty=int(rate * rng.uniform(3, 28))))
            opening[(f[0], iid)] = lots
            # Regular resupply: every ~30 days, often late, often a partial fill.
            day = rng.randint(3, ORDER_CYCLE_DAYS)
            while day < DAYS:
                delay = rng.choice([0, 0, 0, 2, 5, 9, 14])
                qty = int(rate * ORDER_CYCLE_DAYS * rng.uniform(0.55, 1.25))
                life = rng.randint(25, 70) if rng.random() < SHORT_DATED_SHARE else rng.randint(180, 540)
                deliveries[(f[0], iid)].append((day + delay, qty, day + delay + life, day))
                day += ORDER_CYCLE_DAYS + rng.randint(-4, 6)
            # Daily demand with a mid-quarter surge for malaria items (rainy-season style).
            surge = iid in ("rdt", "act") and rng.random() < 0.5
            demand[(f[0], iid)] = [
                _poisson(rng, rate * (1.5 if surge and 30 <= d < 60 else 1.0)) for d in range(DAYS)]
    return rates, opening, deliveries, demand


def _poisson(rng: random.Random, lam: float) -> int:
    if lam > 30:
        return max(int(round(rng.gauss(lam, math.sqrt(lam)))), 0)
    l, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= l:
            return k
        k += 1


def _run(seed: int, with_agent: bool) -> Totals:
    rates, opening, deliveries, demand = _world(seed)
    items = {i[0]: i for i in ITEMS}
    facs = {f[0]: f for f in FACILITIES}
    shelf = {k: [Lot(l.expiry, l.qty) for l in v] for k, v in opening.items()}
    pending_emergency: dict[tuple, list] = defaultdict(list)
    last_emergency: dict[tuple, int] = {}
    issued_hist: dict[tuple, list] = defaultdict(list)
    t = Totals()

    def usable(key, day):
        return sum(l.qty for l in shelf[key] if l.expiry > day)

    def take(key, qty, day, latest_first=False) -> list[Lot]:
        out, need = [], qty
        for l in sorted(shelf[key], key=lambda l: l.expiry, reverse=latest_first):
            if need <= 0:
                break
            if l.expiry <= day or l.qty == 0:
                continue
            n = min(l.qty, need)
            l.qty -= n
            need -= n
            out.append(Lot(l.expiry, n))
        shelf[key] = [l for l in shelf[key] if l.qty > 0]
        return out

    for day in range(DAYS):
        day_unmet = 0
        # Arrivals.
        for key, dl in deliveries.items():
            for arrive, qty, expiry, _ in dl:
                if arrive == day:
                    shelf[key].append(Lot(expiry, qty))
        for key, dl in list(pending_emergency.items()):
            for arrive, qty in dl:
                if arrive == day:
                    shelf[key].append(Lot(day + 365, qty))
        # Expiry.
        for key, lots in shelf.items():
            gone = sum(l.qty for l in lots if l.expiry <= day)
            if gone:
                item = items[key[1]]
                t.expired_units += gone
                t.expired_value += gone * item[5]
                t.waste_kg += gone * UNIT_KG[item[2]]
                shelf[key] = [l for l in lots if l.expiry > day]
        # The agent's bridge run.
        if with_agent and day % BRIDGE_RUN_DAYS == 0:
            _bridge_run(day, shelf, rates, issued_hist, deliveries, facs, items, t, usable, take)
        # Serve today's patients, first expiry first out.
        for key, dem in demand.items():
            want = dem[day]
            t.demand_units += want
            got = sum(l.qty for l in take(key, want, day))
            issued_hist[key].append(got + 0)
            if got < want:
                t.unmet_units += want - got
                day_unmet += want - got
                t.stockout_days += 1
                # Wait two days, then buy in an emergency (both arms behave the same way).
                if day - last_emergency.get(key, -99) > EMERGENCY_COVER_DAYS and \
                        sum(1 for x in issued_hist[key][-3:] if x == 0) >= 2:
                    qty = int(rates[key] * EMERGENCY_COVER_DAYS)
                    pending_emergency[key].append((day + EMERGENCY_LEAD_DAYS, qty))
                    last_emergency[key] = day
                    t.emergency_buys += 1
                    t.km += EMERGENCY_TRIP_KM
                    t.emergency_spend += qty * items[key[1]][5] * EMERGENCY_MARKUP
        t.daily.append({"day": day, "unmet": day_unmet})
    t.co2e_kg = t.waste_kg * WASTE_KG_CO2E + t.km * TRIP_KG_CO2E_PER_KM
    return t


def _bridge_run(day, shelf, rates, issued_hist, deliveries, facs, items, t, usable, take):
    est = {}
    for key in shelf:
        hist = issued_hist[key][-28:]
        est[key] = max(statistics.fmean(hist) if len(hist) >= 7 else rates[key], 0.01)

    def next_delivery(key):
        upcoming = [ordered for arrive, _, _, ordered in deliveries[key] if arrive > day]
        known = [o for o in upcoming if o <= day]  # an order already placed is visible; its delay isn't
        return (min(known) + 3 - day) if known else ORDER_CYCLE_DAYS

    def at_risk(key):
        waste, used_until = 0, 0.0
        r = est[key]
        for l in sorted(shelf[key], key=lambda l: l.expiry):
            usable_days = max(l.expiry - day - used_until, 0)
            used = min(l.qty, r * usable_days)
            waste += l.qty - used
            used_until += used / r
        return int(waste)

    stops: set[str] = set()  # every facility the courier visits on this run
    needs = []
    for key in shelf:
        if items[key[1]][4]:  # controlled
            continue
        horizon = max(next_delivery(key), 1) + SAFETY_DAYS
        short = int(est[key] * horizon - usable(key, day))
        if short > 0 and usable(key, day) / est[key] < horizon:
            needs.append((usable(key, day) / est[key], key, short))
    for _, (rid, iid), short in sorted(needs):
        rec, item = facs[rid], items[iid]
        days_left = usable((rid, iid), day) / est[(rid, iid)]
        if short < est[(rid, iid)] * MIN_MOVE_DAYS and days_left >= SAFETY_DAYS:
            continue
        cands = []
        for did, donor in facs.items():
            dkey = (did, iid)
            if did == rid or dkey not in shelf or did in LAPSED_LICENCE:
                continue
            km = _km(donor, rec)
            minutes = km / ROAD_SPEED_KMH * 60 + 10
            if minutes > MAX_MINUTES:
                continue
            if item[3] and (not donor[6] or not rec[6] or minutes > MAX_COLD_CHAIN_MINUTES):
                continue
            risk = at_risk(dkey)
            spare = max(usable(dkey, day) - risk - int(est[dkey] * DONOR_KEEP_DAYS), 0) + risk
            # Only lots the recipient can use before they expire.
            usable_lots = sum(l.qty for l in shelf[dkey]
                              if l.expiry - day > min(l.qty, short) / est[(rid, iid)] + 2)
            offer = min(spare, usable_lots, short)
            if offer > 0:
                cands.append((-(offer / short * 50 + min(risk, offer) / offer * 30 + (1 - minutes / MAX_MINUTES) * 20),
                              did, offer, min(risk, offer), km))
        for _, did, offer, rescue, km in sorted(cands):
            if short <= 0:
                break
            n = min(offer, short)
            lots = take((did, iid), n, day)
            moved = sum(l.qty for l in lots)
            if not moved:
                continue
            shelf[(rid, iid)].extend(Lot(l.expiry, l.qty) for l in lots)  # arrives same day on the run
            short -= moved
            t.transfers += 1
            t.units_moved += moved
            t.units_rescued += min(rescue, moved)
            stops.update((did, rid))
    if stops:
        # One courier loop per run through every stop (nearest-neighbour tour, a fair upper bound).
        t.trips += 1
        t.km += _tour_km([facs[f] for f in sorted(stops)])


def replay(worlds: int = 10, first_seed: int = 100) -> dict:
    """Run every world twice and report the change, with the range across worlds."""
    rows = []
    for w in range(worlds):
        base, agent = _run(first_seed + w, False), _run(first_seed + w, True)
        rows.append({"world": w + 1, "baseline": _public(base), "stocktrack": _public(agent)})
    metrics = [("stockout_days", "Stockout days (facility-item-days)"),
               ("unmet_units", "Patient demand left unmet (units)"),
               ("expired_value", "Value of medicines expired (₦)"),
               ("waste_kg", "Pharmaceutical waste (kg)"),
               ("emergency_buys", "Emergency purchases"),
               ("emergency_spend", "Emergency procurement spend (₦)"),
               ("co2e_kg", "Waste + transport CO₂e (kg)")]
    summary = []
    for key, label in metrics:
        changes, bases, agents = [], [], []
        for r in rows:
            b, a = r["baseline"][key], r["stocktrack"][key]
            bases.append(b)
            agents.append(a)
            changes.append((a - b) / b * 100 if b else 0.0)
        summary.append({"metric": key, "label": label,
                        "baseline_mean": round(statistics.fmean(bases), 1),
                        "stocktrack_mean": round(statistics.fmean(agents), 1),
                        "change_pct_mean": round(statistics.fmean(changes), 1),
                        "change_pct_min": round(min(changes), 1), "change_pct_max": round(max(changes), 1),
                        "saved_mean": round(statistics.fmean(bases) - statistics.fmean(agents), 1)})
    agent_moves = [r["stocktrack"] for r in rows]
    return {"days": DAYS, "worlds": worlds, "facilities": len(FACILITIES), "summary": summary,
            "activity": {k: round(statistics.fmean(a[k] for a in agent_moves), 1)
                         for k in ("transfers", "units_moved", "units_rescued", "trips", "km")},
            "worlds_detail": rows,
            "assumptions": {"emergency_markup": EMERGENCY_MARKUP, "bridge_run_days": BRIDGE_RUN_DAYS,
                            "donor_keep_days": DONOR_KEEP_DAYS, "waste_kg_co2e": WASTE_KG_CO2E,
                            "trip_kg_co2e_per_km": TRIP_KG_CO2E_PER_KM, "short_dated_share": SHORT_DATED_SHARE}}


def _public(t: Totals) -> dict:
    d = {k: (round(v, 1) if isinstance(v, float) else v) for k, v in t.__dict__.items() if k != "daily"}
    d["daily_unmet"] = [x["unmet"] for x in t.daily]
    return d
