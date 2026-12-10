"""
My GA planner                                               [TO WRITE: groups of three]
================================================================================================

Two-regime Genetic Algorithm (PyGAD) for multi-year EON planning:
- Small instances (N <= 50, e.g. Spain-7): direct 2N+2 encoding (per-demand priority and path
  + dynamic cost/spectrum weights) for fine-grained packing (optimum 15 000).
- Large instances (N > 50, e.g. Europe-18): compact 6-gene feature-based hyper-heuristic
  (worth, length, avg_centrality + alpha_cost, beta_slots, skip_quantile).
"""

import math
import random
import pygad

from pynet2plan.eon.helpers import (
    Spectrum,
    budgets,
    k_shortest_paths,
    lightpath_cost,
    num_slots,
    path_length,
    transponder_table,
)
from pynet2plan.eon.solution import EonSolution

NAME = "my GA planner"
PROTECTION = False
REGENERATION = True
MULTI_PERIOD = True

PARAMETER_HELP = {
    "seed": "Seed of the random numbers: the same seed must give the same plan.",
    "k": "Number of candidate paths of every demand (the k shortest in km).",
    "pop_size": "Number of individuals in the PyGAD population.",
    "n_gen": "Fixed number of generations to run.",
}

FEATURE_SPECS = [
    ("worth", "normalized worth"),
    ("length", "normalized length"),
    ("avg_centrality", "normalized avg path node degree"),
]
NUM_FORMULA_GENES = len(FEATURE_SPECS)


def plan_score(sol, demands, T):
    """Score of a plan in Gb/s·years."""
    served = {lp.demand_id for lp in sol.lightpaths}
    return sum(d.traffic * (T - d.year + 1) for d in demands if d.id in served)


def _segment_path(G, path, reach_km):
    """Cut path into segments <= reach_km, placing 3R regenerators where needed."""
    segments, seg_start, acc_km = [], 0, 0.0
    for idx in range(len(path) - 1):
        link_km = G.edges[path[idx], path[idx + 1]]["length"]
        if link_km > reach_km:
            return None
        if acc_km + link_km > reach_km:
            segments.append(path[seg_start : idx + 1])
            seg_start, acc_km = idx, link_km
        else:
            acc_km += link_km
    segments.append(path[seg_start:])
    return segments


def _normalize_feature_map(raw_map):
    max_val = max(raw_map.values(), default=0.0)
    if max_val <= 0.0:
        return {key: 0.0 for key in raw_map}
    return {key: val / max_val for key, val in raw_map.items()}


def _path_avg_node_degree(G, path):
    if not path:
        return 0.0
    total_deg = sum(G.in_degree(node) + G.out_degree(node) for node in path)
    return float(total_deg) / len(path)


def solve(G, demands, seed=1, k=3, pop_size=40, n_gen=75):
    if not demands:
        return EonSolution()

    # ------------------------------------------------------------------------------------------
    # 1. Inputs & precomputation
    # ------------------------------------------------------------------------------------------
    table = transponder_table(G)
    S = num_slots(G)
    B = budgets(G)
    T = len(B)
    N = len(demands)
    all_links = list(G.edges)
    idx_of = {d.id: i for i, d in enumerate(demands)}

    of_year = {y: [d for d in demands if d.year == y] for y in range(1, T + 1)}
    worth = {d.id: d.traffic * (T - d.year + 1) for d in demands}
    paths = {d.id: k_shortest_paths(G, d.origin, d.destination, k) for d in demands}

    # Precalcolo opzioni (transponder, percorsi validi) e link unici per congestione O(1)
    options_by_demand = {}
    all_unique_paths = {}
    for d in demands:
        demand_opts = []
        unique_p = {}
        for tp in table:
            if tp.slots > S:
                continue
            n_lp = math.ceil(d.traffic / tp.rate)
            valid_paths = []
            for p_idx, path in enumerate(paths[d.id]):
                segments = _segment_path(G, path, tp.reach)
                if segments is None:
                    continue
                lp_cost = lightpath_cost(tp, len(segments) - 1)
                lp_slots = tp.slots * (len(path) - 1)
                regens = [seg[0] for seg in segments[1:]]
                valid_paths.append((p_idx, path, segments, regens, lp_cost, lp_slots))
                if p_idx not in unique_p:
                    unique_p[p_idx] = [(path[j], path[j + 1]) for j in range(len(path) - 1)]
            if valid_paths:
                min_total_cost = min(vp[4] for vp in valid_paths) * n_lp
                min_total_slots = min(vp[5] for vp in valid_paths) * n_lp
                demand_opts.append((tp, n_lp, min_total_cost, min_total_slots, valid_paths))
        options_by_demand[d.id] = demand_opts
        all_unique_paths[d.id] = list(unique_p.values())

    # Scelta del regime: codifica diretta (2N+2) su reti piccole, formula (6 geni) su reti grandi
    direct = (N <= 50)

    norm_vectors = None
    if not direct:
        raw_by_pair = {}
        for d in demands:
            for p_idx, path in enumerate(paths[d.id]):
                raw_by_pair[(d.id, p_idx)] = {
                    "worth": float(worth[d.id]),
                    "length": float(path_length(G, path)),
                    "avg_centrality": _path_avg_node_degree(G, path),
                }
        keys = [key for key, _ in FEATURE_SPECS]
        norm_maps = {
            key: _normalize_feature_map({pair: raw_by_pair[pair][key] for pair in raw_by_pair})
            for key in keys
        }
        norm_vectors = {pair: [norm_maps[key][pair] for key in keys] for pair in raw_by_pair}

    def rank_year_demands(year_list, weights):
        pair_scores = {
            (d.id, p_i): sum(weights[j] * norm_vectors[(d.id, p_i)][j] for j in range(NUM_FORMULA_GENES))
            for d in year_list
            for p_i in range(len(paths[d.id]))
        }
        path_ranking = {}
        scored_demands = []
        for d in year_list:
            p_indices = list(range(len(paths[d.id])))
            if not p_indices:
                path_ranking[d.id] = []
                scored_demands.append((float("-inf"), d))
                continue
            ranked = sorted(p_indices, key=lambda p_i: (pair_scores[(d.id, p_i)], -p_i), reverse=True)
            path_ranking[d.id] = ranked
            scored_demands.append((pair_scores[(d.id, ranked[0])], d))
        ordered = [d for _, d in sorted(scored_demands, key=lambda item: (item[0], -item[1].id), reverse=True)]
        return ordered, path_ranking

    # ------------------------------------------------------------------------------------------
    # 2. Shared decoder: builds a guaranteed-valid EonSolution from a chromosome
    # ------------------------------------------------------------------------------------------
    def build_plan(chrom):
        spectrum = Spectrum(G)
        sol = EonSolution()
        money = 0.0
        total_cost = 0.0
        used_slots = {e: 0 for e in all_links}

        if direct:
            alpha_cost = float(chrom[2 * N])
            beta_slots = float(chrom[2 * N + 1])
        else:
            weights = [float(x) for x in chrom[:NUM_FORMULA_GENES]]
            alpha_cost = float(chrom[NUM_FORMULA_GENES])
            beta_slots = float(chrom[NUM_FORMULA_GENES + 1])
            skip_quantile = float(chrom[NUM_FORMULA_GENES + 2])

        for y in range(1, T + 1):
            money += B[y - 1]
            budget_ref = (sum(B) if direct else sum(B[:y])) or 1.0

            if direct:
                ordered_demands = sorted(of_year[y], key=lambda d: chrom[idx_of[d.id]], reverse=True)
                path_ranking = None
                keep_limit = len(ordered_demands)
            else:
                ordered_demands, path_ranking = rank_year_demands(of_year[y], weights)
                n_year = len(ordered_demands)
                keep_limit = n_year - int(skip_quantile * n_year) if y < T else n_year

            for pos_d, d in enumerate(ordered_demands):
                i = idx_of[d.id]
                if direct:
                    if y < T and chrom[i] < 0.15:
                        sol.block(d, "skipped")
                        continue
                    n_paths = len(paths[d.id])
                    if n_paths == 0:
                        sol.block(d, "no path")
                        continue
                    p0 = min(n_paths - 1, int(chrom[N + i] * n_paths))
                    ranked_p = [p0] + [p for p in range(n_paths) if p != p0]
                else:
                    if y < T and pos_d >= keep_limit:
                        sol.block(d, "skipped")
                        continue
                    ranked_p = path_ranking[d.id]
                    if not ranked_p:
                        sol.block(d, "no path")
                        continue

                if not options_by_demand[d.id]:
                    sol.block(d, "no spectrum or budget")
                    continue

                # Peso dinamico w_dyn tra costo (budget residuo) e slot (congestione locale)
                money_left_ratio = max(0.0, min(1.0, money / budget_ref))
                budget_pressure = 1.0 - money_left_ratio

                u_paths = all_unique_paths[d.id]
                if u_paths and S > 0:
                    congestion = sum(
                        max((used_slots[e] / S for e in p_links), default=0.0)
                        for p_links in u_paths
                    ) / len(u_paths)
                else:
                    congestion = 0.0

                max_min_c = max(o[2] for o in options_by_demand[d.id])
                cost_pull = alpha_cost * max(budget_pressure, 0.25 if money <= max_min_c else 0.0)
                slot_pull = beta_slots * congestion
                denom = cost_pull + slot_pull
                w_dyn = (slot_pull / denom) if denom > 1e-9 else 0.5

                rank_pos = {p_i: pos for pos, p_i in enumerate(ranked_p)}
                ordered_opts = sorted(
                    options_by_demand[d.id],
                    key=lambda o: (1.0 - w_dyn) * o[2] + w_dyn * o[3],
                )

                served = False
                for tp, n_lp, min_total_cost, _, valid_paths in ordered_opts:
                    if round(money - min_total_cost, 9) < 0:
                        continue

                    ordered_paths = sorted(
                        valid_paths,
                        key=lambda vp: (rank_pos.get(vp[0], len(ranked_p)), vp[0]),
                    )

                    trial = spectrum.copy() if n_lp > 1 else spectrum
                    placed = []
                    demand_cost = 0.0

                    for _ in range(n_lp):
                        found = False
                        for _, path, segments, regens, lp_cost, _ in ordered_paths:
                            if round(money - (demand_cost + lp_cost), 9) < 0:
                                continue
                            starts = [trial.first_fit(seg, tp.slots) for seg in segments]
                            if None in starts:
                                continue
                            if n_lp > 1:
                                for seg, s in zip(segments, starts):
                                    trial.occupy(seg, s, tp.slots)
                            placed.append((path, segments, regens, starts))
                            demand_cost += lp_cost
                            found = True
                            break
                        if not found:
                            break

                    if len(placed) == n_lp:
                        if n_lp > 1:
                            spectrum = trial
                        else:
                            _, segments, _, starts = placed[0]
                            for seg, s in zip(segments, starts):
                                spectrum.occupy(seg, s, tp.slots)

                        for _, segments, _, _ in placed:
                            for seg in segments:
                                for j in range(len(seg) - 1):
                                    used_slots[(seg[j], seg[j + 1])] += tp.slots

                        money -= demand_cost
                        total_cost += demand_cost
                        for path, _, regens, starts in placed:
                            sol.add_lightpath(d, path, tp, starts, regenerators=regens, year=d.year)
                        served = True
                        break

                if not served:
                    sol.block(d, "no spectrum or budget")

        return sol, total_cost

    # ------------------------------------------------------------------------------------------
    # 3. Initial population & PyGAD optimization
    # ------------------------------------------------------------------------------------------
    rng = random.Random(seed)

    if direct:
        chrom_len = 2 * N + 2
        by_worth = sorted(range(N), key=lambda i: worth[demands[i].id], reverse=True)
        prio_base = [0.0] * N
        for rank, i in enumerate(by_worth):
            prio_base[i] = 1.0 - 0.7 * (rank / N)
        shortest_paths = [0.0] * N

        initial_pop = [
            prio_base + shortest_paths + [0.8, 0.2],
            prio_base + shortest_paths + [0.2, 0.8],
            prio_base + shortest_paths + [0.5, 0.5],
        ][:pop_size]
        while len(initial_pop) < pop_size:
            initial_pop.append([rng.random() for _ in range(chrom_len)])

        gene_space = {"low": 0.0, "high": 1.0}
        mut_prob = 0.05
    else:
        initial_pop = [
            [1.0, -0.5, -0.2, 0.8, 0.2, 0.0],
            [1.0, -0.5, -0.2, 0.2, 0.8, 0.0],
            [1.0, -0.3, -0.1, 0.5, 0.5, 0.10],
            [1.0, -0.8, -0.4, 0.3, 0.7, 0.05],
            [1.0,  0.0,  0.0, 0.5, 0.5, 0.0],
        ][:pop_size]
        while len(initial_pop) < pop_size:
            genes = [rng.uniform(-1.0, 1.0) for _ in range(NUM_FORMULA_GENES)]
            genes.extend([rng.random(), rng.random(), rng.uniform(0.0, 0.35)])
            initial_pop.append(genes)

        gene_space = (
            [{"low": -1.0, "high": 1.0} for _ in range(NUM_FORMULA_GENES)]
            + [
                {"low": 0.0, "high": 1.0},
                {"low": 0.0, "high": 1.0},
                {"low": 0.0, "high": 0.35},
            ]
        )
        mut_prob = 0.15

    def fitness_func(ga_instance, solution, solution_idx):
        sol, total_cost = build_plan(solution)
        return plan_score(sol, demands, T) - 1e-4 * total_cost

    ga = pygad.GA(
        num_generations=n_gen,
        num_parents_mating=max(2, pop_size // 2),
        fitness_func=fitness_func,
        initial_population=initial_pop,
        gene_space=gene_space,
        parent_selection_type="tournament",
        K_tournament=3,
        keep_elitism=max(2, pop_size // 5),
        crossover_type="uniform",
        mutation_type="random",
        mutation_probability=mut_prob,
        mutation_by_replacement=True,
        random_seed=seed,
        parallel_processing=None,
        suppress_warnings=True,
    )
    ga.run()

    best_chrom, _, _ = ga.best_solution()
    sol, _ = build_plan(best_chrom)
    return sol