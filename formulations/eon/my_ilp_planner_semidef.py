"""
My ILP planner                                              [TO WRITE: groups of three]
================================================================================================

The same problem as my_ga_planner.py, solved with an integer linear program (ILP):
- Small instances (e.g. Spain-7): exact slot-level ILP (proven optimum 15 000).
- Large instances (e.g. Europe-18): aggregate-capacity ILP + Spectrum First-Fit + recovery.
"""

import math
import pulp

from pynet2plan.eon.helpers import (Spectrum, best_combination, budgets, k_shortest_paths, lightpath_cost,
                                    num_slots, path_length, segments_of, transponder_table)
from pynet2plan.eon.solution import EonSolution
from pynet2plan.errors import TimeLimitError
from pynet2plan.helpers import solve_ilp, value

NAME = "my ILP planner"
PROTECTION = False
REGENERATION = True
MULTI_PERIOD = True

PARAMETER_HELP = {
    "k": "Number of candidate paths of every demand (the k shortest in km).",
    "time_limit": "Seconds the solver may use (keep the whole run under 10 minutes).",
}


def solve(G, demands, k=3, time_limit=300):
    # ------------------------------------------------------------------------------------------
    # 1. The inputs (as in my_ga_planner.py)
    # ------------------------------------------------------------------------------------------
    table = transponder_table(G)       # the transponder types: tp.name, tp.rate (Gb/s), tp.slots,
                                       # tp.reach (km), tp.cost (one transponder)
    S = num_slots(G)                   # slots per link, numbered 0 .. S-1
    B = budgets(G)                     # [B1, B2, B3]: the money that arrives in every year
    T = len(B)                         # the number of years (3)
    links = list(G.edges)              # the links (u, v), one per direction; G.edges[u, v]["length"] in km
    # demands: d.id, d.origin, d.destination, d.traffic (Gb/s), d.year (served in that year or never)
    of_year = {y: [d for d in demands if d.year == y] for y in range(1, T + 1)}
    worth = {d.id: d.traffic * (T - d.year + 1) for d in demands}     # what it adds to the score if served
    paths = {d.id: k_shortest_paths(G, d.origin, d.destination, k) for d in demands}

    # ------------------------------------------------------------------------------------------
    # 2. Tools
    # ------------------------------------------------------------------------------------------
    #   prob = pulp.LpProblem("plan", pulp.LpMaximize)
    #   x = prob.add_variable("x_3_0", cat="Binary")          also lowBound=..., upBound=..., cat="Integer"
    #   prob += pulp.lpSum(worth[d.id] * x[d.id] for d in demands)      the first expression: the objective
    #   prob += pulp.lpSum(...) <= B[0], "budget_year_1"                a constraint, with a name
    #   status = solve_ilp(prob, time_limit)
    #   value(x)    the value of a variable (or of an expression) in the solution

    # ------------------------------------------------------------------------------------------
    # 3. Your model
    # ------------------------------------------------------------------------------------------
    if not demands:
        return EonSolution()

    # Taglia un percorso in segmenti <= reach_km (identico a my_ga_planner.py)
    def cut_path(path, reach_km):
        segs, start, acc = [], 0, 0.0
        for i in range(len(path) - 1):
            link = G.edges[path[i], path[i + 1]]["length"]
            if link > reach_km:
                return None
            if acc + link > reach_km:
                segs.append(path[start:i + 1])
                start, acc = i, link
            else:
                acc += link
        segs.append(path[start:])
        return segs

    # Modello esatto slot-per-slot su reti piccole (es. Spain-7), aggregato su reti grandi (es. Europe-18)
    exact = (len(demands) * S <= 2500)

    prob = pulp.LpProblem("plan", pulp.LpMaximize)

    # Variabili di decisione:
    #   x[d.id]                    (Binaria) : 1 se la domanda d e' servita
    #   u[d.id, tp_idx]            (Binaria) : 1 se la domanda d usa il transponder tp_idx
    #   n[d.id, p_idx, tp_idx]     (Intera)  : quanti lightpath di d usano percorso p_idx e transponder tp_idx
    #   z[d, p, tp, seg, s]        (Binaria, solo se exact): 1 se quel segmento parte dallo slot s
    x = {d.id: prob.add_variable(f"x_{d.id}", cat="Binary") for d in demands}
    u, n, z, info = {}, {}, {}, {}
    occ = {(e, s): [] for e in links for s in range(S)} if exact else None
    link_slots = {e: [] for e in links} if not exact else None

    for d in demands:
        u_vars_d = []
        for tp_idx, tp in enumerate(table):
            if tp.slots > S:
                continue
            req_n = math.ceil(d.traffic / tp.rate)
            n_vars_tp = []

            for p_idx, path in enumerate(paths[d.id]):
                segs = cut_path(path, tp.reach)
                if segs is None:
                    continue
                cost = lightpath_cost(tp, len(segs) - 1)
                key = (d.id, p_idx, tp_idx)

                n_var = prob.add_variable(f"n_{d.id}_{p_idx}_{tp_idx}", lowBound=0, upBound=req_n, cat="Integer")
                n[key] = n_var
                info[key] = (path, tp, segs, cost)
                n_vars_tp.append(n_var)

                if exact:
                    for g_idx, seg in enumerate(segs):
                        seg_vars = []
                        for s in range(S - tp.slots + 1):
                            z_var = prob.add_variable(f"z_{d.id}_{p_idx}_{tp_idx}_{g_idx}_{s}", cat="Binary")
                            z[d.id, p_idx, tp_idx, g_idx, s] = z_var
                            seg_vars.append(z_var)
                            for i in range(len(seg) - 1):
                                e = (seg[i], seg[i + 1])
                                for slot_u in range(s, s + tp.slots):
                                    occ[e, slot_u].append(z_var)
                        prob += pulp.lpSum(seg_vars) == n_var, f"cnt_{d.id}_{p_idx}_{tp_idx}_{g_idx}"
                else:
                    for i in range(len(path) - 1):
                        link_slots[path[i], path[i + 1]].append(tp.slots * n_var)

            if n_vars_tp:
                u_var = prob.add_variable(f"u_{d.id}_{tp_idx}", cat="Binary")
                u[d.id, tp_idx] = u_var
                u_vars_d.append(u_var)
                prob += pulp.lpSum(n_vars_tp) == req_n * u_var, f"req_{d.id}_{tp_idx}"

        prob += pulp.lpSum(u_vars_d) == x[d.id], f"one_tp_{d.id}"

    # Funzione obiettivo: massimizza lo score (con piccolo spareggio su costi / slot)
    obj_score = pulp.lpSum(worth[d.id] * x[d.id] for d in demands)
    obj_cost = pulp.lpSum(info[key][3] * n_var for key, n_var in n.items())
    obj_slots = pulp.lpSum(info[key][1].slots * (len(info[key][0]) - 1) * n_var for key, n_var in n.items())
    if exact:
        prob += obj_score - 1e-4 * obj_cost
    else:
        prob += obj_score - 1e-4 * obj_slots - 1e-5 * obj_cost

    # Vincolo budget cumulativo: la spesa fino all'anno y non puo' superare B1 + ... + By
    for y in range(1, T + 1):
        cum_b = sum(B[:y])
        ids_up_to_y = {d.id for d in demands if d.year <= y}
        cost_terms = [info[key][3] * n_var for key, n_var in n.items() if key[0] in ids_up_to_y]
        if cost_terms:
            prob += pulp.lpSum(cost_terms) <= cum_b, f"budget_y{y}"

    # Vincolo spettro: non-overlap per singolo slot (exact) oppure capacita' aggregata <= S (reti grandi)
    if exact:
        for e_idx, e in enumerate(links):
            for s in range(S):
                if occ[e, s]:
                    prob += pulp.lpSum(occ[e, s]) <= 1, f"spec_{e_idx}_{s}"
    else:
        for e_idx, e in enumerate(links):
            if link_slots[e]:
                prob += pulp.lpSum(link_slots[e]) <= S, f"cap_{e_idx}"

    # Risoluzione (su reti grandi fermiamo il solver a 120s per avere tempi rapidi)
    solver_limit = time_limit if exact else min(time_limit, 120)
    try:
        solve_ilp(prob, solver_limit)
    except TimeLimitError:
        from formulations.eon.multiyear_greedy import solve as baseline
        return baseline(G, demands, k=k, choose="cost")

    # Costruzione dell'EonSolution dai valori delle variabili
    sol = EonSolution()

    if exact:
        for d in demands:
            if (value(x[d.id]) or 0.0) < 0.5:
                sol.block(d, "not selected by ILP")
                continue
            for key, n_var in n.items():
                if key[0] != d.id:
                    continue
                count = int(round(value(n_var) or 0.0))
                if count <= 0:
                    continue
                _, p_idx, tp_idx = key
                path, tp, segs, _ = info[key]
                seg_starts = [
                    [s for s in range(S - tp.slots + 1) if (value(z[d.id, p_idx, tp_idx, g_idx, s]) or 0.0) > 0.5]
                    for g_idx in range(len(segs))
                ]
                regens = [seg[0] for seg in segs[1:]]
                for m in range(count):
                    starts = [seg_starts[g_idx][m] for g_idx in range(len(segs))]
                    sol.add_lightpath(d, path, tp, starts, regenerators=regens, year=d.year)
    else:
        # Passo 1: assegna gli slot con Spectrum.first_fit alle domande scelte dall'ILP
        spectrum = Spectrum(G)
        spent = [0.0] * (T + 1)
        selected = [d for d in demands if (value(x[d.id]) or 0.0) > 0.5]
        selected.sort(key=lambda d: (-worth[d.id], d.year))
        served_ids = set()

        for d in selected:
            trial = spectrum.copy()
            placed, cost_d, ok = [], 0.0, True
            for key, n_var in n.items():
                if key[0] != d.id:
                    continue
                count = int(round(value(n_var) or 0.0))
                if count <= 0:
                    continue
                path, tp, segs, lp_cost = info[key]
                regens = [seg[0] for seg in segs[1:]]
                for _ in range(count):
                    starts = [trial.first_fit(seg, tp.slots) for seg in segs]
                    if None in starts:
                        ok = False
                        break
                    for seg, s in zip(segs, starts):
                        trial.occupy(seg, s, tp.slots)
                    placed.append((path, tp, starts, regens))
                    cost_d += lp_cost
                if not ok:
                    break

            if ok and placed:
                spectrum = trial
                spent[d.year] += cost_d
                served_ids.add(d.id)
                for path, tp, starts, regens in placed:
                    sol.add_lightpath(d, path, tp, starts, regenerators=regens, year=d.year)

        # Passo 2: ripescaggio delle domande rimaste fuori con il budget e lo spettro avanzati
        unserved = sorted((d for d in demands if d.id not in served_ids), key=lambda d: (-worth[d.id], d.year))
        for d in unserved:
            # Massimo spendibile in d.year senza sforare il budget cumulativo di nessun anno successivo
            slack = min(sum(B[:y]) - sum(spent[1:y + 1]) for y in range(d.year, T + 1))
            if slack <= 1e-9:
                continue

            for tp in sorted(table, key=lambda t: math.ceil(d.traffic / t.rate) * t.cost):
                if tp.slots > S:
                    continue
                req_n = math.ceil(d.traffic / tp.rate)
                trial = spectrum.copy()
                placed, cost_d = [], 0.0
                for _ in range(req_n):
                    found = False
                    for path in paths[d.id]:
                        segs = cut_path(path, tp.reach)
                        if segs is None:
                            continue
                        lp_cost = lightpath_cost(tp, len(segs) - 1)
                        if cost_d + lp_cost > slack + 1e-9:
                            continue
                        starts = [trial.first_fit(seg, tp.slots) for seg in segs]
                        if None in starts:
                            continue
                        for seg, s in zip(segs, starts):
                            trial.occupy(seg, s, tp.slots)
                        placed.append((path, segs, starts))
                        cost_d += lp_cost
                        found = True
                        break
                    if not found:
                        break

                if len(placed) == req_n:
                    spectrum = trial
                    spent[d.year] += cost_d
                    served_ids.add(d.id)
                    for path, segs, starts in placed:
                        sol.add_lightpath(d, path, tp, starts, regenerators=[seg[0] for seg in segs[1:]], year=d.year)
                    break

        for d in demands:
            if d.id not in served_ids:
                sol.block(d, "not selected or no spectrum")

    return sol
