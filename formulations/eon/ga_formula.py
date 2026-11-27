import math
import random
import statistics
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

NUM_FORMULA_GENES = 8
MAX_DROP_FRACTION = 0.5


def plan_score(sol, demands, T):
    """The score of a plan in Gb/s·years, as the tool computes it: every demand with at least
    one lightpath counts d.traffic in the years d.year .. T."""
    served = {lp.demand_id for lp in sol.lightpaths}
    return sum(d.traffic * (T - d.year + 1) for d in demands if d.id in served)


def _norm_dict(raw_map):
    max_val = max(raw_map.values(), default=0.0)
    if max_val <= 0.0:
        return {k: 0.0 for k in raw_map}
    return {k: v / max_val for k, v in raw_map.items()}


def solve(G, demands, seed=1, k=3, pop_size=40, n_gen=60):
    # ------------------------------------------------------------------------------------------
    # 1. The inputs
    # ------------------------------------------------------------------------------------------
    table = transponder_table(G)
    S = num_slots(G)
    B = budgets(G)
    T = len(B)

    of_year = {y: [d for d in demands if d.year == y] for y in range(1, T + 1)}
    worth = {d.id: d.traffic * (T - d.year + 1) for d in demands}
    paths = {d.id: k_shortest_paths(
        G, d.origin, d.destination, k) for d in demands}

    rng = random.Random(seed)

    # ------------------------------------------------------------------------------------------
    # 2. Tools (pynet2plan/eon/helpers.py)
    # ------------------------------------------------------------------------------------------
    N = len(demands)
    if N == 0:
        return EonSolution()

    def cut_path(path, reach_km):
        segs, start, acc = [], 0, 0.0
        for i in range(len(path) - 1):
            link = G.edges[path[i], path[i + 1]]["length"]
            if link > reach_km:
                return None
            if acc + link > reach_km:
                segs.append(path[start: i + 1])
                start, acc = i, link
            else:
                acc += link
        segs.append(path[start:])
        return segs

    # Precalcolo opzioni per domanda e statistiche (d, p) sui transponder validi
    options = {}
    dp_raw = {}  # (d.id, p_idx) -> dict of raw features

    for d in demands:
        opts_d = []
        dp_tp_stats = {}  # p_idx -> list of (cost_total, n_3r, slots_total)

        for tp in table:
            if tp.slots > S:
                continue
            n_lp = math.ceil(d.traffic / tp.rate)
            valid_paths = []
            for p_idx, path in enumerate(paths[d.id]):
                segs = cut_path(path, tp.reach)
                if segs is not None:
                    n_3r = len(segs) - 1
                    lp_cost = lightpath_cost(tp, n_3r)
                    lp_slots = tp.slots * (len(path) - 1)
                    regens = [seg[0] for seg in segs[1:]]
                    valid_paths.append(
                        (p_idx, path, segs, regens, lp_cost, lp_slots))
                    dp_tp_stats.setdefault(p_idx, []).append(
                        (lp_cost * n_lp, float(n_3r), float(lp_slots * n_lp))
                    )
            if valid_paths:
                min_c = min(vp[4] for vp in valid_paths) * n_lp
                min_s = min(vp[5] for vp in valid_paths) * n_lp
                opts_d.append((tp, n_lp, min_c, min_s, valid_paths))
        options[d.id] = opts_d

        for p_idx, path in enumerate(paths[d.id]):
            stats = dp_tp_stats.get(p_idx, [])
            plen = float(path_length(G, path))
            if stats:
                costs = [s[0] for s in stats]
                r3s = [s[1] for s in stats]
                slots_list = [s[2] for s in stats]
                med_cost = statistics.median(costs)
                exists_0_3r = 1.0 if any(r == 0.0 for r in r3s) else 0.0
                med_3r = statistics.median(r3s)
                med_slots = statistics.median(slots_list)
            else:
                med_cost = 0.0
                exists_0_3r = 0.0
                med_3r = 0.0
                med_slots = 0.0

            dp_raw[(d.id, p_idx)] = {
                "worth": float(worth[d.id]),
                "year": float(d.year),
                "traffic": float(d.traffic),
                "med_len": plen,
                "med_cost": med_cost,
                "exists_0_3r": exists_0_3r,
                "med_3r": med_3r,
                "med_slots": med_slots,
            }

    feature_keys = [
        "worth",
        "year",
        "traffic",
        "med_len",
        "med_cost",
        "exists_0_3r",
        "med_3r",
        "med_slots",
    ]
    norm_maps = {
        k: _norm_dict({dp_key: dp_raw[dp_key][k] for dp_key in dp_raw})
        for k in feature_keys
    }

    # Matrice feature normalizzate per ogni (d.id, p_idx)
    dp_norm_vec = {
        dp_key: [norm_maps[k][dp_key] for k in feature_keys]
        for dp_key in dp_raw
    }

    def score_dp(dp_key, weights):
        vec = dp_norm_vec[dp_key]
        return sum(weights[j] * vec[j] for j in range(NUM_FORMULA_GENES))

    # B) Trasforma un cromosoma (NUM_FORMULA_GENES pesi in [-1, 1] + w in [0, 1] + drop_gene in [0, 1])
    def build_plan(chrom):
        spectrum = Spectrum(G)
        sol = EonSolution()
        money = 0.0
        total_cost = 0.0
        weights = [float(x) for x in chrom[:NUM_FORMULA_GENES]]
        w = float(chrom[NUM_FORMULA_GENES])  # 0 = costo basso, 1 = pochi slot
        drop_frac = float(chrom[NUM_FORMULA_GENES + 1]) * MAX_DROP_FRACTION

        dp_scores = {dp_key: score_dp(dp_key, weights)
                     for dp_key in dp_norm_vec}
        demand_prio = {}
        path_ranking = {}

        for d in demands:
            p_indices = list(range(len(paths[d.id])))
            if not p_indices:
                demand_prio[d.id] = float("-inf")
                path_ranking[d.id] = []
                continue
            ranked = sorted(p_indices, key=lambda p_i: (
                dp_scores[(d.id, p_i)], -p_i), reverse=True)
            path_ranking[d.id] = ranked
            demand_prio[d.id] = dp_scores[(d.id, ranked[0])]

        for y in range(1, T + 1):
            money += B[y - 1]
            year_demands = sorted(
                of_year[y], key=lambda d: demand_prio[d.id], reverse=True)
            n_skip = int(len(year_demands) * drop_frac)
            kept_demands = year_demands[: len(
                year_demands) - n_skip] if n_skip > 0 else year_demands
            skipped_demands = year_demands[len(kept_demands):]

            for d in skipped_demands:
                sol.block(d, "skipped bottom score")

            for d in kept_demands:
                ranked_p = path_ranking[d.id]
                if not ranked_p:
                    sol.block(d, "no path")
                    continue

                p_rank_pos = {p_i: pos for pos, p_i in enumerate(ranked_p)}
                ordered_opts = sorted(
                    options[d.id], key=lambda o: (1.0 - w) * o[2] + w * o[3])
                served = False

                for tp, n_lp, min_c, _, valid_paths in ordered_opts:
                    if round(money - min_c, 9) < 0:
                        continue

                    ordered_paths = sorted(
                        valid_paths,
                        key=lambda vp: (p_rank_pos.get(
                            vp[0], len(ranked_p)), vp[0]),
                    )

                    trial = spectrum.copy() if n_lp > 1 else spectrum
                    placed = []
                    cost_d = 0.0

                    for _ in range(n_lp):
                        found = False
                        for _, path, segs, regens, lp_cost, _ in ordered_paths:
                            if round(money - (cost_d + lp_cost), 9) < 0:
                                continue
                            starts = [trial.first_fit(
                                seg, tp.slots) for seg in segs]
                            if None in starts:
                                continue
                            if n_lp > 1:
                                for seg, s in zip(segs, starts):
                                    trial.occupy(seg, s, tp.slots)
                            placed.append((path, segs, regens, starts))
                            cost_d += lp_cost
                            found = True
                            break
                        if not found:
                            break

                    if len(placed) == n_lp:
                        if n_lp > 1:
                            spectrum = trial
                        else:
                            _, segs, _, starts = placed[0]
                            for seg, s in zip(segs, starts):
                                spectrum.occupy(seg, s, tp.slots)
                        money -= cost_d
                        total_cost += cost_d
                        for path, _, regens, starts in placed:
                            sol.add_lightpath(
                                d, path, tp, starts, regenerators=regens, year=d.year)
                        served = True
                        break

                if not served:
                    sol.block(d, "no spectrum or budget")

        return sol, total_cost

    # C) Configurazione ed esecuzione di PyGAD
    chrom_len = NUM_FORMULA_GENES + 2
    initial_pop = [
        [0.0] * NUM_FORMULA_GENES + [0.0, 0.3],
        [0.0] * NUM_FORMULA_GENES + [0.5, 0.3],
        [0.0] * NUM_FORMULA_GENES + [1.0, 0.3],
    ][:pop_size]
    while len(initial_pop) < pop_size:
        ind = (
            [rng.uniform(-1.0, 1.0) for _ in range(NUM_FORMULA_GENES)]
            + [rng.random(), rng.random()]
        )
        initial_pop.append(ind)

    def fitness_func(ga_instance, solution, solution_idx):
        sol, total_cost = build_plan(solution)
        return plan_score(sol, demands, T) - 1e-4 * total_cost

    gene_space = [{"low": -1.0, "high": 1.0} for _ in range(NUM_FORMULA_GENES)] + [
        {"low": 0.0, "high": 1.0},
        {"low": 0.0, "high": 1.0},
    ]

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
        mutation_probability=0.05,
        mutation_by_replacement=True,
        random_seed=seed,
        parallel_processing=None,
        suppress_warnings=True,
    )
    ga.run()

    best_chrom, best_fitness, _ = ga.best_solution()
    sol, _ = build_plan(best_chrom)

    feature_labels = [
        "normalized worth",
        "normalized year",
        "normalized traffic",
        "median normalized length",
        "median normalized cost",
        "exists a path with 0 3R",
        "median normalized number of 3R",
        "median normalized slots",
    ]

    winning_genes = {
        label: float(best_chrom[idx]) for idx, label in enumerate(feature_labels)
    }
    winning_genes["cost_vs_slots_weight (w)"] = float(
        best_chrom[NUM_FORMULA_GENES])
    drop_frac_val = float(
        best_chrom[NUM_FORMULA_GENES + 1]) * MAX_DROP_FRACTION
    winning_genes["drop_fraction"] = drop_frac_val
    sol.winning_genes = winning_genes

    print(f"\n--- Winning genes (fitness={best_fitness:.4f}) ---")
    for label, val in winning_genes.items():
        print(f"{label}: {val:.4f}")

    return sol
