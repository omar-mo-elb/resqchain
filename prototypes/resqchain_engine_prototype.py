"""
ResQChain decision engine - integrated prototype
================================================
ONE optimisation model of a Nestle-style FMCG business in Qatar, covering all departments
at once, plus a WEAK-POINT SCANNER and SUPPLY-SHOCK STRESS TESTS.

The model (8 weeks, weekly buckets) decides together:
  Water Treatment & Bottling  production of local water SKUs on two lines (with set-ups)
  Supply Chain                imports by route (sea via Hormuz, overland via Saudi, air),
                              inventory, cool-space use, shelf-life limits, write-offs
  Sales                       cases delivered per SKU, channel and week (fleet capacity)
  Commercial Development      price tier per SKU, channel and week (list, +8%)
  A&P                         promotion depth (15%, 30%) within the promo budget
  HR                          warehouse picking hours and overtime
  Finance                     working-capital ceiling on stock value; total contribution
  (Medical Delegation is a separate scheduling model and is not part of this prototype.)

The WEAK-POINT SCANNER relaxes each shared resource by 10% and re-solves, to price every
bottleneck, then runs a library of shocks (route closure, heatwave, line breakdown, demand
spike, fleet loss) to find where the business is fragile.

The SUPPLY-SHOCK MODE adds people-first rules for essential foods: no price rises on
essentials and a fair share of available stock for every channel, including traditional
groceries. Comparing it with a profit-only re-plan shows what keeping safe, affordable food
reaching people actually costs.

Run:   pip install "pulp==2.9.0" highspy      then   python resqchain_engine_prototype.py
All data are SYNTHETIC and illustrative (QAR per case). No Nestle data.
"""
from __future__ import annotations

import copy
import json
import time
from dataclasses import dataclass, field

import pulp

H = 8
WEEKS = list(range(1, H + 1))
# price/promo tiers: (price change, volume factor)
TIERS = {"promo30": (-0.30, 1.75), "promo15": (-0.15, 1.30), "list": (0.0, 1.0), "plus8": (0.08, 0.80)}


@dataclass
class Sku:
    code: str
    name: str
    price: float          # list price per case to retail customer
    cost: float           # product cost per case (production or landed purchase)
    source: str           # "local" or "import"
    essential: bool       # staple food / water
    cool: bool            # needs cool storage
    life_weeks: int       # max weeks of forecast demand that may be held (shelf-life proxy)
    no_promo: bool = False  # compliance placeholder (infant SKU)


@dataclass
class Data:
    skus: dict
    channels: dict                       # code -> (name, price factor, serve cost per case)
    demand: dict                         # (sku, channel, week) -> cases
    init_inv: dict                       # sku -> cases at start
    pipeline: dict                       # (sku, week) -> cases already ordered by sea, arriving
    line_hours: dict = field(default_factory=lambda: {"L1": 120.0, "L2": 120.0})
    line_rate: dict = field(default_factory=lambda: {"PL500": 900.0, "PL15": 700.0})  # cases/hour
    # imported packaging (preforms, caps, film) for local water, in case-equivalents
    pack_init: dict = field(default_factory=lambda: {"PL500": 330000.0, "PL15": 180000.0})
    pack_pipeline: dict = field(default_factory=dict)    # (sku, week) -> case-equivalents arriving by sea
    pack_routes: dict = field(default_factory=lambda: {
        "sea": (3, 0.3, 400000.0), "land": (4, 0.9, 60000.0), "air": (1, 4.0, 15000.0)})
    pack_cap_override: dict = field(default_factory=dict)
    setup_cost: float = 800.0
    min_run: float = 4000.0
    routes: dict = field(default_factory=lambda: {
        # route: (lead weeks, freight QAR/case, capacity cases/week)
        "sea": (3, 2.0, 9000.0), "land": (4, 6.0, 1800.0), "air": (1, 25.0, 300.0)})
    route_cap_override: dict = field(default_factory=dict)   # (route, week) -> capacity
    cool_cap: float = 3000.0
    total_cap: float = 260000.0
    fleet_cap: dict = field(default_factory=lambda: {t: 205000.0 for t in WEEKS})
    pick_rate: float = 130.0             # cases per labour hour
    reg_hours: float = 1500.0            # warehouse labour hours per week
    ot_max: float = 0.25                 # overtime as share of regular hours
    ot_cost: float = 60.0                # QAR per overtime hour
    wc_cap: float = 3_200_000.0          # QAR of stock value allowed (working capital)
    promo_budget: float = 60_000.0       # QAR over the horizon
    hold_rate: float = 0.004             # holding cost per week as share of cost
    lost_penalty: float = 0.15           # goodwill cost of an unmet case as share of price
    writeoff_extra: float = 6.0          # disposal cost per case written off


def make_data() -> Data:
    skus = {s.code: s for s in [
        Sku("PL500", "Pure Life 500ml x24", 22, 9, "local", True, False, 20),
        Sku("PL15", "Pure Life 1.5L x12", 18, 7, "local", True, False, 20),
        Sku("KITKAT", "KitKat 4F x24", 120, 80, "import", False, True, 6),
        Sku("NESRTD", "Nescafe RTD can x24", 85, 55, "import", False, True, 8),
        Sku("MAGGI", "Maggi noodles x40", 60, 38, "import", True, False, 16),
        Sku("NIDO", "Nido 900g x6", 180, 120, "import", True, False, 20),
        Sku("CERE", "Cerelac 400g x12", 190, 130, "import", True, False, 16, no_promo=True),
    ]}
    channels = {"HYP": ("Hypermarkets", 1.00, 0.6), "SUP": ("Supermarkets", 1.00, 0.9),
                "GRO": ("Traditional groceries (van sales)", 0.97, 1.8),
                "WHS": ("Wholesale", 0.92, 0.4), "PHA": ("Pharmacies", 1.00, 1.2)}
    base = {  # cases per week per channel
        "PL500": {"HYP": 35000, "SUP": 25000, "GRO": 30000, "WHS": 20000, "PHA": 0},
        "PL15": {"HYP": 19000, "SUP": 13000, "GRO": 17000, "WHS": 11000, "PHA": 0},
        "KITKAT": {"HYP": 260, "SUP": 200, "GRO": 160, "WHS": 120, "PHA": 0},
        "NESRTD": {"HYP": 220, "SUP": 170, "GRO": 180, "WHS": 90, "PHA": 0},
        "MAGGI": {"HYP": 380, "SUP": 260, "GRO": 420, "WHS": 300, "PHA": 0},
        "NIDO": {"HYP": 150, "SUP": 110, "GRO": 120, "WHS": 60, "PHA": 70},
        "CERE": {"HYP": 70, "SUP": 55, "GRO": 40, "WHS": 20, "PHA": 60},
    }
    season = {1: 1.0, 2: 1.0, 3: 1.05, 4: 1.1, 5: 1.25, 6: 1.3, 7: 1.1, 8: 1.0}   # Ramadan in weeks 5-6
    demand = {}
    for s, row in base.items():
        for c, v in row.items():
            for t in WEEKS:
                f = season[t] if skus[s].essential else 1.0
                demand[s, c, t] = round(v * f)
    init_inv = {"PL500": 90000, "PL15": 50000, "KITKAT": 1400, "NESRTD": 1300, "MAGGI": 3500, "NIDO": 1400, "CERE": 650}
    pipeline = {}
    for s in skus:
        if skus[s].source == "import":
            wk = sum(base[s].values())
            pipeline[s, 1] = round(wk * 1.0)
            pipeline[s, 2] = round(wk * 1.0)
            pipeline[s, 3] = round(wk * 1.0)
    d = Data(skus, channels, demand, init_inv, pipeline)
    for s in ("PL500", "PL15"):
        wk = sum(base[s].values())
        for t in (1, 2, 3):
            d.pack_pipeline[s, t] = round(wk * 1.0)
    return d


# ---------------------------------------------------------------------------
def solve(d: Data, mode: str = "normal", time_limit: int = 60, gap: float = 0.0001) -> dict:
    """mode: "normal"       company policy: no price rises on essentials
             "profit_only"  shock re-plan that may raise essential prices and ignores fairness
             "people_first" shock re-plan: no essential price rises + fair share for every channel"""
    people_first = mode == "people_first"
    allow_ess_rise = mode == "profit_only"
    S, C = d.skus, d.channels
    m = pulp.LpProblem("resqchain_integrated", pulp.LpMaximize)
    V = lambda n, **k: pulp.LpVariable(n, lowBound=0, **k)

    # --- decision variables ---------------------------------------------------------------
    x = {}
    for s in S:
        for c in C:
            for t in WEEKS:
                if d.demand[s, c, t] <= 0:
                    continue
                for k in TIERS:
                    if k.startswith("promo") and S[s].no_promo:
                        continue
                    if k == "plus8" and S[s].essential and not allow_ess_rise:
                        continue                      # affordability: no price rises on essentials
                    x[s, c, t, k] = V(f"x_{s}_{c}_{t}_{k}")
    lines = list(d.line_hours)
    prod = {(s, l, t): V(f"prod_{s}_{l}_{t}") for s in S if S[s].source == "local" for l in lines for t in WEEKS}
    setup = {(s, l, t): pulp.LpVariable(f"setup_{s}_{l}_{t}", cat="Binary") for (s, l, t) in prod}
    order = {(s, r, t): V(f"order_{s}_{r}_{t}") for s in S if S[s].source == "import" for r in d.routes for t in WEEKS}
    inv = {(s, t): V(f"inv_{s}_{t}") for s in S for t in WEEKS}
    locs = [s for s in S if S[s].source == "local"]
    porder = {(s, r, t): V(f"porder_{s}_{r}_{t}") for s in locs for r in d.pack_routes for t in WEEKS}
    pinv = {(s, t): V(f"pinv_{s}_{t}") for s in locs for t in WEEKS}
    wo = {(s, t): V(f"wo_{s}_{t}") for s in S for t in WEEKS}
    ot = {t: V(f"ot_{t}") for t in WEEKS}
    served = {(s, c, t): pulp.lpSum((1 / TIERS[k][1]) * v for (ss, cc, tt, k), v in x.items()
                                    if ss == s and cc == c and tt == t)
              for s in S for c in C for t in WEEKS if d.demand[s, c, t] > 0}

    # --- objective: contribution to the business ----------------------------------------
    rev = pulp.lpSum(S[s].price * C[c][1] * (1 + TIERS[k][0]) * v for (s, c, t, k), v in x.items())
    cogs_local = pulp.lpSum(S[s].cost * v for (s, l, t), v in prod.items())
    cogs_imp = pulp.lpSum((S[s].cost + d.routes[r][1]) * v for (s, r, t), v in order.items())
    pack_freight = pulp.lpSum(d.pack_routes[r][1] * v for (s, r, t), v in porder.items())
    serve = pulp.lpSum(C[c][2] * v for (s, c, t, k), v in x.items())
    setups = d.setup_cost * pulp.lpSum(setup.values())
    hold = pulp.lpSum(d.hold_rate * S[s].cost * v for (s, t), v in inv.items())
    lost = pulp.lpSum(d.lost_penalty * S[s].price * (d.demand[s, c, t] - served[s, c, t]) for (s, c, t) in served)
    waste = pulp.lpSum((S[s].cost + d.writeoff_extra) * v for (s, t), v in wo.items())
    overtime = d.ot_cost * pulp.lpSum(ot.values())
    # stock left at the end is valued at cost so the model does not empty the warehouse
    end_val = pulp.lpSum(0.95 * S[s].cost * inv[s, H] for s in S)
    end_val += pulp.lpSum(0.3 * pinv[s, H] for s in locs)
    m += rev + end_val - cogs_local - cogs_imp - pack_freight - serve - setups - hold - lost - waste - overtime

    cons = {}  # named shared-resource constraints, for the weak-point scanner

    for s in S:
        for t in WEEKS:
            arr = 0
            if S[s].source == "import":
                arr = d.pipeline.get((s, t), 0) + pulp.lpSum(order[s, r, t - d.routes[r][0]]
                                                             for r in d.routes if t - d.routes[r][0] >= 1)
            made = pulp.lpSum(prod[s, l, t] for l in lines) if S[s].source == "local" else 0
            prev = d.init_inv[s] if t == 1 else inv[s, t - 1]
            sold = pulp.lpSum(v for (ss, c, tt, k), v in x.items() if ss == s and tt == t)
            m += inv[s, t] == prev + arr + made - sold - wo[s, t], f"balance_{s}_{t}"
            # shelf-life proxy: never hold more than life_weeks of upcoming demand
            fut = sum(d.demand[s, c, tau] for c in C for tau in range(t + 1, min(t + S[s].life_weeks, H) + 1))
            if t + S[s].life_weeks <= H:
                m += inv[s, t] <= fut, f"life_{s}_{t}"
    for (s, c, t), e in served.items():
        m += e <= d.demand[s, c, t], f"demand_{s}_{c}_{t}"
    # packaging for local water: imported preforms/caps are consumed by production
    for s in locs:
        for t in WEEKS:
            arr = d.pack_pipeline.get((s, t), 0) + pulp.lpSum(porder[s, r, t - d.pack_routes[r][0]]
                                                             for r in d.pack_routes if t - d.pack_routes[r][0] >= 1)
            prev = d.pack_init[s] if t == 1 else pinv[s, t - 1]
            m += pinv[s, t] == prev + arr - pulp.lpSum(prod[s, l, t] for l in lines), f"pack_{s}_{t}"
    for r in d.pack_routes:
        for t in WEEKS:
            cap = d.pack_cap_override.get((r, t), d.pack_routes[r][2])
            m += pulp.lpSum(porder[s, r, t] for s in locs) <= cap, f"packroute_{r}_{t}"
    # production lines (Water Treatment & Bottling)
    for l in lines:
        for t in WEEKS:
            cons[f"line_{l}_{t}"] = pulp.lpSum((1.0 / d.line_rate[s]) * prod[s, l, t] for s in S if S[s].source == "local") <= d.line_hours[l]
            m += cons[f"line_{l}_{t}"], f"line_{l}_{t}"
    for (s, l, t), v in prod.items():
        m += v <= d.line_rate[s] * d.line_hours[l] * setup[s, l, t], f"setup_{s}_{l}_{t}"
        m += v >= d.min_run * setup[s, l, t], f"minrun_{s}_{l}_{t}"
    # import routes (Supply Chain)
    for r in d.routes:
        for t in WEEKS:
            cap = d.route_cap_override.get((r, t), d.routes[r][2])
            cons[f"route_{r}_{t}"] = pulp.lpSum(order[s, r, t] for s in S if S[s].source == "import") <= cap
            m += cons[f"route_{r}_{t}"], f"route_{r}_{t}"
    for t in WEEKS:
        cons[f"cool_{t}"] = pulp.lpSum(inv[s, t] for s in S if S[s].cool) <= d.cool_cap
        m += cons[f"cool_{t}"], f"cool_{t}"
        cons[f"space_{t}"] = pulp.lpSum(inv[s, t] for s in S) <= d.total_cap
        m += cons[f"space_{t}"], f"space_{t}"
        shipped = pulp.lpSum(v for (s, c, tt, k), v in x.items() if tt == t)
        cons[f"fleet_{t}"] = shipped <= d.fleet_cap[t]
        m += cons[f"fleet_{t}"], f"fleet_{t}"
        cons[f"labour_{t}"] = shipped <= d.pick_rate * (d.reg_hours + ot[t])
        m += cons[f"labour_{t}"], f"labour_{t}"
        m += ot[t] <= d.ot_max * d.reg_hours, f"otmax_{t}"
        cons[f"cash_{t}"] = pulp.lpSum(S[s].cost * inv[s, t] for s in S) <= d.wc_cap
        m += cons[f"cash_{t}"], f"cash_{t}"
    cons["promo"] = pulp.lpSum(S[s].price * C[c][1] * (-TIERS[k][0]) * v
                               for (s, c, t, k), v in x.items() if k.startswith("promo")) <= d.promo_budget
    m += cons["promo"], "promo_budget"

    # people-first rules for essentials during a shock: fair share for every channel
    if people_first:
        for s in S:
            if not S[s].essential:
                continue
            for t in WEEKS:
                tot_d = sum(d.demand[s, c, t] for c in C)
                f = V(f"fill_{s}_{t}")
                dl = {c: pulp.lpSum(v for (ss, cc, tt, k), v in x.items() if ss == s and cc == c and tt == t)
                      for c in C if (s, c, t) in served}
                m += pulp.lpSum(dl.values()) == f * tot_d, f"fillavg_{s}_{t}"
                for c, e in dl.items():
                    # every channel gets at least 90% of the average fill rate for this essential
                    m += e >= 0.9 * d.demand[s, c, t] * f, f"fair_{s}_{c}_{t}"

    t0 = time.perf_counter()
    status = m.solve(pulp.HiGHS(msg=False, timeLimit=time_limit, gapRel=gap))
    secs = time.perf_counter() - t0
    val = lambda e: pulp.value(e) or 0.0

    # --- KPIs per department ---------------------------------------------------------------
    deliv = {}
    for (s_, c, t, k), v in x.items():
        deliv[s_, c, t] = deliv.get((s_, c, t), 0) + (v.value() or 0)
    got = {k: min(deliv.get(k, 0), d.demand[k]) for k in served}        # cases delivered, capped at forecast
    ess = [k for k in served if S[k[0]].essential]
    fill = sum(got.values()) / sum(d.demand[k] for k in served)
    ess_fill = sum(got[k] for k in ess) / sum(d.demand[k] for k in ess)
    ch_fill_ess = {c: sum(got[k] for k in ess if k[1] == c) / max(1, sum(d.demand[k] for k in ess if k[1] == c)) for c in C}
    imp_ess = [k for k in ess if S[k[0]].source == "import"]
    imp_ch = {c: sum(got[k] for k in imp_ess if k[1] == c) / max(1, sum(d.demand[k] for k in imp_ess if k[1] == c)) for c in C}
    deliv_aff = {}
    for (s_, c, t, k), v in x.items():
        if k != "plus8":
            deliv_aff[s_, c, t] = deliv_aff.get((s_, c, t), 0) + (v.value() or 0)
    aff = {k: min(deliv_aff.get(k, 0), d.demand[k]) for k in served}   # delivered at list price or below
    aff_fill = sum(aff[k] for k in ess) / sum(d.demand[k] for k in ess)
    aff_gro = sum(aff[k] for k in ess if k[1] == "GRO") / max(1, sum(d.demand[k] for k in ess if k[1] == "GRO"))
    plus8_ess = sum(v.value() or 0 for (s_, c, t, k), v in x.items() if k == "plus8" and S[s_].essential)
    out = {
        "status": pulp.LpStatus[status], "solve_seconds": round(secs, 2),
        "n_vars": len(m.variables()), "n_cons": len(m.constraints),
        "contribution_qar": round(val(m.objective)),
        "fill_rate_pct": round(100 * fill, 1), "essential_fill_pct": round(100 * ess_fill, 1),
        "essential_fill_by_channel_pct": {c: round(100 * v, 1) for c, v in ch_fill_ess.items()},
        "imported_essentials_fill_by_channel_pct": {c: round(100 * v, 1) for c, v in imp_ch.items()},
        "essential_cases_at_plus8_price": round(plus8_ess),
        "essentials_at_normal_price_fill_pct": round(100 * aff_fill, 1),
        "groceries_essentials_at_normal_price_fill_pct": round(100 * aff_gro, 1),
        "air_freight_cases": round(sum(v.value() or 0 for (s, r, t), v in order.items() if r == "air")),
        "packaging_overland_or_air": round(sum(v.value() or 0 for (s, r, t), v in porder.items() if r != "sea")),
        "overland_cases": round(sum(v.value() or 0 for (s, r, t), v in order.items() if r == "land")),
        "line_setups": round(sum(v.value() or 0 for v in setup.values())),
        "overtime_hours": round(sum(v.value() or 0 for v in ot.values())),
        "written_off_cases": round(sum(v.value() or 0 for v in wo.values())),
    }
    out["promo_spend_qar"] = round(sum(S[s].price * C[c][1] * (-TIERS[k][0]) * (v.value() or 0)
                                       for (s, c, t, k), v in x.items() if k.startswith("promo")))
    return out


# ---------------------------------------------------------------------------
RESOURCES = {
    # name: (department, function that relaxes the data by +10%)
    "Bottling line hours": ("Water Treatment & Bottling", lambda d: d.line_hours.update({l: h * 1.1 for l, h in d.line_hours.items()})),
    "Cool storage space": ("Supply Chain", lambda d: setattr(d, "cool_cap", d.cool_cap * 1.1)),
    "Delivery fleet": ("Sales / Supply Chain", lambda d: d.fleet_cap.update({t: v * 1.1 for t, v in d.fleet_cap.items()})),
    "Warehouse labour hours": ("HR", lambda d: setattr(d, "reg_hours", d.reg_hours * 1.1)),
    "Working-capital ceiling": ("Finance", lambda d: setattr(d, "wc_cap", d.wc_cap * 1.1)),
    "Promo budget": ("A&P", lambda d: setattr(d, "promo_budget", d.promo_budget * 1.1)),
    "Overland import capacity": ("Supply Chain", lambda d: d.routes.update({"land": (d.routes["land"][0], d.routes["land"][1], d.routes["land"][2] * 1.1)})),
    "Packaging stock (preforms, caps)": ("Supply Chain / Bottling", lambda d: d.pack_init.update({s: v * 1.1 for s, v in d.pack_init.items()})),
}


def shock_hormuz(d: Data):
    """Strait closed for 4 weeks: no sea orders in weeks 1-4 (imports AND imported packaging
    for local water), sea shipments due in weeks 2-3 are stuck, and sea freight doubles."""
    for t in range(1, 5):
        d.route_cap_override["sea", t] = 0.0
        d.pack_cap_override["sea", t] = 0.0
    for s in d.skus:
        for t in (2, 3):
            d.pipeline.pop((s, t), None)
            d.pack_pipeline.pop((s, t), None)
    d.routes["sea"] = (d.routes["sea"][0], d.routes["sea"][1] * 2, d.routes["sea"][2])


def shock_heatwave(d: Data):
    d.cool_cap *= 0.7
    for s in d.skus.values():
        if s.cool:
            s.life_weeks = max(2, s.life_weeks - 2)


def shock_line(d: Data):
    d.line_hours["L1"] = 0.0          # line 1 down for the whole horizon (worst case)


def shock_demand(d: Data):
    for k in list(d.demand):
        if d.skus[k[0]].essential and k[2] in (5, 6):
            d.demand[k] = round(d.demand[k] * 1.3)


def shock_fleet(d: Data):
    for t in WEEKS:
        d.fleet_cap[t] *= 0.7


SHOCKS = {
    "Hormuz closed 4 weeks": shock_hormuz,
    "Heatwave: cool space -30%": shock_heatwave,
    "Bottling line 1 down": shock_line,
    "Ramadan demand +30% on essentials": shock_demand,
    "Fleet -30%": shock_fleet,
}


def weak_point_scan(base: Data, base_res: dict) -> dict:
    bottlenecks = []
    for name, (dept, relax) in RESOURCES.items():
        d = copy.deepcopy(base)
        relax(d)
        r = solve(d)
        bottlenecks.append({"resource": name, "department": dept,
                            "gain_from_plus10pct_qar": r["contribution_qar"] - base_res["contribution_qar"],
                            "fill_change_pts": round(r["fill_rate_pct"] - base_res["fill_rate_pct"], 1)})
    bottlenecks.sort(key=lambda b: -b["gain_from_plus10pct_qar"])
    stress = []
    for name, fn in SHOCKS.items():
        d = copy.deepcopy(base)
        fn(d)
        r = solve(d)
        stress.append({"shock": name, "contribution_loss_qar": base_res["contribution_qar"] - r["contribution_qar"],
                       "fill_pct": r["fill_rate_pct"], "essential_fill_pct": r["essential_fill_pct"],
                       "groceries_essential_fill_pct": r["essential_fill_by_channel_pct"]["GRO"],
                       "essentials_at_normal_price_fill_pct": r["essentials_at_normal_price_fill_pct"],
                       "groceries_essentials_at_normal_price_fill_pct": r["groceries_essentials_at_normal_price_fill_pct"]})
    stress.sort(key=lambda s: -s["contribution_loss_qar"])
    return {"bottlenecks": bottlenecks, "stress_tests": stress}


def supply_shock_study(base: Data) -> dict:
    """Hormuz closure handled three ways."""
    out = {}
    d = copy.deepcopy(base); shock_hormuz(d)
    for r in ("land", "air"):
        for t in WEEKS:
            d.route_cap_override[r, t] = 0.0
            d.pack_cap_override[r, t] = 0.0
    out["no_rerouting"] = solve(d, mode="people_first")
    d = copy.deepcopy(base); shock_hormuz(d)
    out["engine_profit_only"] = solve(d, mode="profit_only")
    d = copy.deepcopy(base); shock_hormuz(d)
    out["engine_people_first"] = solve(d, mode="people_first")
    return out


def strip(r: dict) -> dict:
    return {k: v for k, v in r.items() if not k.startswith("_")}


if __name__ == "__main__":
    base = make_data()
    res = solve(base)
    scan = weak_point_scan(base, res)
    shock = supply_shock_study(base)
    out = {"base_plan": strip(res), "weak_point_scan": scan,
           "supply_shock": {k: strip(v) for k, v in shock.items()}}
    print(json.dumps(out, indent=2))
    json.dump(out, open("engine_results.json", "w"), indent=2)
