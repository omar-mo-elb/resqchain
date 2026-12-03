"""
ResQChain decision engine - batch execution layer
=================================================
The weekly integrated plan (resqchain_engine_prototype.py) decides HOW MUCH of each SKU goes
to each channel. This layer decides WHICH BATCHES go where: near-expiry and heat-exposed
stock is matched to the customers that can still accept it, so food is sold or donated
safely instead of being rejected or destroyed.

A distributor DC holds batches of Nestle-portfolio SKUs. Each batch has a printed
expiry AND a sensor-adjusted remaining life: ResQ Sense warehouse/fleet kits log heat
exposure, and a shelf-life model shortens the life of heat-sensitive SKUs (chocolate,
ready-to-drink coffee, PET water) that sat in hot bays or trucks.

Retail customers only accept stock with a minimum remaining life on receipt (hypermarkets
strict, wholesale less so). Over a 4-week horizon the solver decides, for every batch:
  * which customer channel receives how many cases, in which week, at which promo depth
  * how many cases go to a food-bank partner (CSR) with at least 1 week of life left
  * how many cases are kept for after the horizon, and how many must be written off
  * how many truck trips run to each customer each week
subject to: customer demand forecasts, minimum-life-on-receipt rules, the A&P/trade promo
budget, truck and fleet capacity, food-bank capacity, and a compliance rule that
infant-nutrition SKUs are never discounted or donated (placeholder - confirm with Nestle).

It maximises recovered value and is compared with a printed-date FEFO baseline. A
disruption (warehouse cooling failure + trucks down) shows instant re-optimisation.

Run:   pip install "pulp==2.9.0" highspy      then   python batch_allocation_layer.py
Data are SYNTHETIC and prices illustrative (QAR per case). Not Nestle data.
"""
from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass, field, replace

import pulp

H = 4
WEEKS = list(range(1, H + 1))
PROMO = {0: (0.00, 1.00), 1: (0.15, 1.30), 2: (0.30, 1.75)}   # tier: (discount, volume uplift)
TRUCK_CAP = 500            # cases per trip
TRIP_COST = 250.0          # QAR per trip
DISPOSAL_COST = 6.0        # QAR per case written off (handling + destruction)
RETURN_COST = 15.0         # QAR per case rejected at a customer's receiving dock (baseline only)
DONATION_VALUE = 3.0       # QAR per case (avoided disposal + CSR value) - deliberately small
FOODBANK_CAP = 300         # cases per week
CARRY_FACTOR = 0.85        # value of stock still sellable after the horizon (share of cost)
CARRY_MIN_LIFE = 3         # weeks of life needed at end of horizon to count as carry-over
PROMO_BUDGET = 9_000.0     # QAR of discount the A&P / trade budget allows over the 4 weeks
WEEK_FACTOR = {1: 1.0, 2: 1.05, 3: 1.25, 4: 1.15}               # e.g. month-end / payday peak


@dataclass(frozen=True)
class Sku:
    code: str
    name: str
    price: float          # net invoice price per case to customer
    cost: float
    base_demand: int      # cases per customer-week at scale 1.0
    heat_sensitive: bool
    infant: bool = False  # compliance: no promo, no donation


@dataclass(frozen=True)
class Customer:
    cid: str
    name: str
    scale: float
    min_life: int         # weeks of remaining life required on receipt


@dataclass(frozen=True)
class Batch:
    bid: str
    sku: str
    cases: int
    printed_weeks: int    # remaining life per printed date
    true_weeks: int       # remaining life per sensors + shelf-life model
    bay: int


@dataclass
class Instance:
    skus: dict
    customers: dict
    batches: dict
    fleet_trips: int = 24
    demand: dict = field(default_factory=dict)


def make_instance(seed: int = 13) -> Instance:
    rnd = random.Random(seed)
    skus = {s.code: s for s in [
        Sku("KITKAT", "KitKat 4-finger, case of 24", 120, 80, 14, True),
        Sku("NESRTD", "Nescafe ready-to-drink can, case of 24", 85, 55, 12, True),
        Sku("PLIFE5", "Pure Life 500ml, case of 24", 22, 14, 40, True),
        Sku("MAGGI", "Maggi noodles, case of 40", 60, 38, 18, False),
        Sku("NIDO9", "Nido 900g, case of 6", 180, 125, 8, False),
        Sku("CERE4", "Cerelac 400g, case of 12", 190, 130, 5, False, infant=True),
    ]}
    customers = {c.cid: c for c in [
        Customer("HYP_A", "Hypermarket chain A", 1.5, 6),
        Customer("HYP_B", "Hypermarket chain B", 1.3, 6),
        Customer("SUP_C", "Supermarket group C", 1.0, 4),
        Customer("GRO_D", "Traditional grocery (via van sales)", 0.9, 3),
        Customer("WHS_E", "Wholesale / cash-and-carry E", 1.2, 2),
        Customer("PHA_F", "Pharmacy channel F", 0.4, 4),
    ]}
    batches, n = {}, 0
    for code, s in skus.items():
        for _ in range(4):
            n += 1
            printed = rnd.randint(2, 11)
            loss = rnd.choice([0, 0, 1, 2, 3]) if s.heat_sensitive else 0
            true = max(0, printed - loss)
            cases = int(s.base_demand * rnd.uniform(5, 10))
            batches[f"B{n:02d}"] = Batch(f"B{n:02d}", code, cases, printed, true, bay=rnd.randint(1, 3))
    demand = {(k, c, t): round(s.base_demand * cu.scale * WEEK_FACTOR[t])
              for k, s in skus.items() for c, cu in customers.items() for t in WEEKS}
    # pharmacies only carry nutrition SKUs
    for (k, c, t) in list(demand):
        if c == "PHA_F" and k not in ("NIDO9", "CERE4"):
            demand[k, c, t] = 0
    return Instance(skus, customers, batches, demand=demand)


def life_at(b: Batch, t: int, true: bool = True) -> int:
    """Remaining weeks of life when delivered in week t."""
    return (b.true_weeks if true else b.printed_weeks) - (t - 1)


def solve(inst: Instance, time_limit: int = 30, gap: float = 0.001) -> dict:
    K, C, B = inst.skus, inst.customers, inst.batches
    m = pulp.LpProblem("nestle_near_expiry", pulp.LpMaximize)

    x = {}
    for b, bt in B.items():
        sku = K[bt.sku]
        for c, cu in C.items():
            for t in WEEKS:
                if life_at(bt, t) >= cu.min_life and inst.demand[bt.sku, c, t] > 0:
                    for k in PROMO:
                        if sku.infant and k > 0:
                            continue
                        x[b, c, t, k] = pulp.LpVariable(f"x_{b}_{c}_{t}_{k}", lowBound=0)
    don = {(b, t): pulp.LpVariable(f"don_{b}_{t}", lowBound=0)
           for b, bt in B.items() for t in WEEKS if life_at(bt, t) >= 1 and not K[bt.sku].infant}
    carry = {b: pulp.LpVariable(f"carry_{b}", lowBound=0)
             for b, bt in B.items() if bt.true_weeks - H >= CARRY_MIN_LIFE}
    waste = {b: pulp.LpVariable(f"waste_{b}", lowBound=0) for b in B}
    trips = {(c, t): pulp.LpVariable(f"trips_{c}_{t}", lowBound=0, cat="Integer") for c in C for t in WEEKS}

    revenue = pulp.lpSum(K[B[b].sku].price * (1 - PROMO[k][0]) * v for (b, c, t, k), v in x.items())
    m += (revenue + DONATION_VALUE * pulp.lpSum(don.values())
          + pulp.lpSum(CARRY_FACTOR * K[B[b].sku].cost * v for b, v in carry.items())
          - TRIP_COST * pulp.lpSum(trips.values()) - DISPOSAL_COST * pulp.lpSum(waste.values()))

    for b, bt in B.items():                                             # stock balance
        m += (pulp.lpSum(v for (bb, c, t, k), v in x.items() if bb == b)
              + pulp.lpSum(v for (bb, t), v in don.items() if bb == b)
              + (carry[b] if b in carry else 0) + waste[b] == bt.cases), f"balance_{b}"
    for (k_, c, t), d in inst.demand.items():                           # demand incl. promo uplift
        terms = [(1.0 / PROMO[k][1]) * v for (b, cc, tt, k), v in x.items()
                 if cc == c and tt == t and B[b].sku == k_]
        if terms:
            m += pulp.lpSum(terms) <= d, f"demand_{k_}_{c}_{t}"
    m += pulp.lpSum(K[B[b].sku].price * PROMO[k][0] * v for (b, c, t, k), v in x.items()) <= PROMO_BUDGET, "promo_budget"
    for c in C:                                                         # trucks
        for t in WEEKS:
            m += pulp.lpSum(v for (b, cc, tt, k), v in x.items() if cc == c and tt == t) <= TRUCK_CAP * trips[c, t], f"truck_{c}_{t}"
    for t in WEEKS:
        m += pulp.lpSum(trips[c, t] for c in C) <= inst.fleet_trips, f"fleet_{t}"
        m += pulp.lpSum(v for (b, tt), v in don.items() if tt == t) <= FOODBANK_CAP, f"foodbank_{t}"

    t0 = time.perf_counter()
    status = m.solve(pulp.HiGHS(msg=False, timeLimit=time_limit, gapRel=gap))
    secs = time.perf_counter() - t0
    val = lambda d: {k: v.value() for k, v in d.items() if v.value() and v.value() > 1e-6}
    plan = {"status": pulp.LpStatus[status], "solve_seconds": secs, "n_vars": len(m.variables()),
            "n_cons": len(m.constraints), "sales": val(x), "donations": val(don), "carry": val(carry),
            "waste": val(waste), "trips": {k: round(v.value()) for k, v in trips.items() if (v.value() or 0) > 0.5},
            "rejected": {}}
    return plan


def sensitivity(inst: Instance, base_value: float) -> dict:
    """Re-solve with one resource relaxed to price it. This is what the AI assistant calls when a
    manager asks 'what would one more truck / more promo budget be worth?'. (LP shadow prices are
    unreliable here because the model is a MIP and highly degenerate.)"""
    global PROMO_BUDGET, FOODBANK_CAP
    out = {}
    PROMO_BUDGET += 1000
    out["+QAR 1,000 promo budget"] = kpis(inst, solve(inst))["recovered_value_qar"] - base_value
    PROMO_BUDGET -= 1000
    out["+2 truck trips per week"] = kpis(inst, solve(replace_fleet(inst, inst.fleet_trips + 2)))["recovered_value_qar"] - base_value
    FOODBANK_CAP += 100
    out["+100 cases/week food-bank capacity"] = kpis(inst, solve(inst))["recovered_value_qar"] - base_value
    FOODBANK_CAP -= 100
    return out


def replace_fleet(inst: Instance, n: int) -> Instance:
    return Instance(inst.skus, inst.customers, inst.batches, fleet_trips=n, demand=inst.demand)


def baseline(inst: Instance) -> dict:
    """Printed-date FEFO; customers served largest first; 30% clearance to wholesale when
    printed life <= 2 weeks; no donations; stock that fails a customer's true min-life is
    rejected at the dock (returned and written off)."""
    K, C, B = inst.skus, inst.customers, inst.batches
    left = {b: bt.cases for b, bt in B.items()}
    sales, waste, rejected, trips = {}, {b: 0.0 for b in B}, {}, {}
    promo_spent = 0.0
    for t in WEEKS:
        for c in sorted(C, key=lambda c: -C[c].scale):
            load = 0.0
            for k_ in K:
                d = inst.demand[k_, c, t]
                for b in sorted([b for b in B if B[b].sku == k_ and left[b] > 0
                                 and life_at(B[b], t, true=False) >= C[c].min_life],
                                key=lambda b: B[b].printed_weeks):
                    if d <= 0:
                        break
                    clearance = (c == "WHS_E" and life_at(B[b], t, true=False) <= 2 and not K[k_].infant)
                    tier = 2 if clearance else 0
                    q = min(left[b], d * PROMO[tier][1])
                    left[b] -= q
                    load += q
                    if life_at(B[b], t) < C[c].min_life:          # fails true life on receipt
                        rejected[b] = rejected.get(b, 0) + q
                        waste[b] += q
                    else:
                        sales[b, c, t, tier] = sales.get((b, c, t, tier), 0) + q
                        promo_spent += K[k_].price * PROMO[tier][0] * q
                        d -= q / PROMO[tier][1]
            trips[c, t] = int(-(-load // TRUCK_CAP)) if load > 0 else 0
    carry = {}
    for b, bt in B.items():
        if left[b] > 0:
            if bt.true_weeks - H >= CARRY_MIN_LIFE:
                carry[b] = left[b]
            else:
                waste[b] += left[b]
    return {"sales": sales, "waste": {b: v for b, v in waste.items() if v > 0}, "carry": carry,
            "donations": {}, "trips": trips, "rejected": rejected, "promo_spent": promo_spent}


def kpis(inst: Instance, plan: dict) -> dict:
    K, B = inst.skus, inst.batches
    rev = sold = promo_cases = promo_spend = 0.0
    for (b, c, t, k), q in plan["sales"].items():
        p = K[B[b].sku].price
        rev += p * (1 - PROMO[k][0]) * q
        promo_spend += p * PROMO[k][0] * q
        sold += q
        promo_cases += q if k else 0
    donated, wasted = sum(plan["donations"].values()), sum(plan["waste"].values())
    rejected = sum(plan.get("rejected", {}).values())
    carry_val = sum(CARRY_FACTOR * K[B[b].sku].cost * q for b, q in plan["carry"].items())
    trips = sum(plan["trips"].values())
    total = sum(bt.cases for bt in B.values())
    unavoidable = sum(bt.cases for bt in B.values() if bt.true_weeks == 0)   # life already fully lost
    writeoff_cost = sum(K[B[b].sku].cost * q for b, q in plan["waste"].items())
    recovered = (rev + carry_val + DONATION_VALUE * donated - TRIP_COST * trips
                 - DISPOSAL_COST * wasted - RETURN_COST * rejected)
    return {"cases_total": round(total), "cases_sold": round(sold), "cases_on_promo": round(promo_cases),
            "cases_donated": round(donated), "cases_carried": round(sum(plan["carry"].values())),
            "cases_rejected_at_dock": round(rejected), "cases_written_off": round(wasted),
            "write_off_rate_pct": round(100 * wasted / total, 1),
            "of_which_unavoidable": round(unavoidable), "write_off_cost_qar": round(writeoff_cost),
            "promo_spend_qar": round(promo_spend), "truck_trips": trips,
            "recovered_value_qar": round(recovered)}


def evaluate_fixed_plan(new: Instance, plan: dict) -> dict:
    """Execute an OLD plan in a NEW reality: deliveries that now fail min-life are rejected."""
    B, C = new.batches, new.customers
    sales, don, waste, rej = {}, {}, dict(plan["waste"]), {}
    for (b, c, t, k), q in plan["sales"].items():
        if life_at(B[b], t) >= C[c].min_life:
            sales[b, c, t, k] = q
        else:
            rej[b] = rej.get(b, 0) + q
            waste[b] = waste.get(b, 0) + q
    for (b, t), q in plan["donations"].items():
        if life_at(B[b], t) >= 1:
            don[b, t] = q
        else:
            waste[b] = waste.get(b, 0) + q
    carry = {}
    for b, q in plan["carry"].items():
        if B[b].true_weeks - H >= CARRY_MIN_LIFE:
            carry[b] = q
        else:
            waste[b] = waste.get(b, 0) + q
    return {"sales": sales, "donations": don, "waste": waste, "carry": carry,
            "trips": plan["trips"], "rejected": rej}


def disrupt(inst: Instance) -> tuple[Instance, list]:
    """Cooling failure in warehouse bay 2 (41 C for 9 hours): heat-sensitive batches there lose
    3 weeks of life. Same week, a Hormuz-related delay pulls trucks onto port runs: fleet 24 -> 16."""
    hit = [b for b, bt in inst.batches.items() if bt.bay == 2 and inst.skus[bt.sku].heat_sensitive]
    nb = {b: (replace(bt, true_weeks=max(0, bt.true_weeks - 3)) if b in hit else bt) for b, bt in inst.batches.items()}
    return Instance(inst.skus, inst.customers, nb, fleet_trips=16, demand=inst.demand), hit


def run(seed: int = 13) -> dict:
    inst = make_instance(seed)
    base = kpis(inst, baseline(inst))
    plan = solve(inst)
    opt = kpis(inst, plan)
    d, hit = disrupt(inst)
    stale = kpis(d, evaluate_fixed_plan(d, plan))
    replan = solve(d)
    re = kpis(d, replan)
    return {"seed": seed, "baseline": base, "optimised": opt,
            "model_size": {"variables": plan["n_vars"], "constraints": plan["n_cons"]},
            "solve_seconds": round(plan["solve_seconds"], 2),
            "sensitivity_after_disruption": sensitivity(d, re["recovered_value_qar"]),
            "disruption": {"batches_hit": hit, "old_plan_in_new_reality": stale, "re_optimised": re,
                           "resolve_seconds": round(replan["solve_seconds"], 2)}}


if __name__ == "__main__":
    out = run()
    print(json.dumps(out, indent=2))
    json.dump(out, open("nestle_prototype_results.json", "w"), indent=2)
