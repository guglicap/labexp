import math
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

FEATURE_SPECS = [
    ("worth", "normalized worth"),
    ("length", "normalized length"),
    ("avg_centrality", "normalized avg path node degree"),
]
NUM_FORMULA_GENES = len(FEATURE_SPECS)


def plan_score(sol, demands, T):
    served = {lp.demand_id for lp in sol.lightpaths}
    return sum(d.traffic * (T - d.year + 1) for d in demands if d.id in served)


def segment_path(G, path, reach_km):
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


def normalize_feature_map(raw_map):
    max_val = max(raw_map.values(), default=0.0)
    if max_val <= 0.0:
        return {key: 0.0 for key in raw_map}
    return {key: val / max_val for key, val in raw_map.items()}


def path_avg_node_degree(G, path):
    if not path:
        return 0.0
    total_deg = sum(G.in_degree(node) + G.out_degree(node) for node in path)
    return float(total_deg) / len(path)


def build_transponder_options(G, demands, paths, table, slots_per_link):
    options_by_demand = {}

    for d in demands:
        demand_opts = []
        for tp in table:
            if tp.slots > slots_per_link:
                continue
            n_lp = math.ceil(d.traffic / tp.rate)
            valid_paths = []

            for p_idx, path in enumerate(paths[d.id]):
                segments = segment_path(G, path, tp.reach)
                if segments is None:
                    continue
                n_3r = len(segments) - 1
                lp_cost = lightpath_cost(tp, n_3r)
                lp_slots = tp.slots * (len(path) - 1)
                regens = [seg[0] for seg in segments[1:]]
                valid_paths.append(
                    (p_idx, path, segments, regens, lp_cost, lp_slots)
                )

            if valid_paths:
                min_total_cost = min(vp[4] for vp in valid_paths) * n_lp
                min_total_slots = min(vp[5] for vp in valid_paths) * n_lp
                demand_opts.append(
                    (tp, n_lp, min_total_cost, min_total_slots, valid_paths)
                )

        options_by_demand[d.id] = demand_opts

    return options_by_demand


def build_pair_norm_vectors(G, demands, paths, worth):
    raw_by_pair = {}
    for d in demands:
        for p_idx, path in enumerate(paths[d.id]):
            raw_by_pair[(d.id, p_idx)] = {
                "worth": float(worth[d.id]),
                "length": float(path_length(G, path)),
                "avg_centrality": path_avg_node_degree(G, path),
            }

    keys = [key for key, _ in FEATURE_SPECS]
    norm_maps = {
        key: normalize_feature_map(
            {pair: raw_by_pair[pair][key] for pair in raw_by_pair}
        )
        for key in keys
    }
    return {
        pair: [norm_maps[key][pair] for key in keys]
        for pair in raw_by_pair
    }


def prepare_instance(G, demands, k):
    table = transponder_table(G)
    slots_per_link = num_slots(G)
    budgets_list = budgets(G)
    T = len(budgets_list)

    worth = {d.id: d.traffic * (T - d.year + 1) for d in demands}
    paths = {
        d.id: k_shortest_paths(G, d.origin, d.destination, k) for d in demands
    }
    options_by_demand = build_transponder_options(
        G, demands, paths, table, slots_per_link
    )
    norm_vectors = build_pair_norm_vectors(G, demands, paths, worth)
    return budgets_list, T, paths, options_by_demand, norm_vectors


def rank_demands_globally(demands, paths, norm_vectors, weights):
    pair_scores = {
        pair: sum(weights[j] * vec[j] for j in range(NUM_FORMULA_GENES))
        for pair, vec in norm_vectors.items()
    }
    path_ranking = {}
    scored_demands = []

    for d in demands:
        p_indices = list(range(len(paths[d.id])))
        if not p_indices:
            path_ranking[d.id] = []
            scored_demands.append((float("-inf"), d))
            continue
        ranked = sorted(
            p_indices, key=lambda p_i: (pair_scores[(d.id, p_i)], -p_i), reverse=True
        )
        path_ranking[d.id] = ranked
        scored_demands.append((pair_scores[(d.id, ranked[0])], d))

    ordered_demands = [
        d
        for _, d in sorted(
            scored_demands, key=lambda item: (item[0], -item[1].id), reverse=True
        )
    ]
    return ordered_demands, path_ranking, scored_demands


def _can_afford_from_year(cum_remaining, start_year, cost):
    return all(
        round(cum_remaining[idx] - cost, 9) >= 0
        for idx in range(start_year - 1, len(cum_remaining))
    )


def _commit_spend_from_year(cum_remaining, start_year, cost):
    for idx in range(start_year - 1, len(cum_remaining)):
        cum_remaining[idx] -= cost


def _try_provision_option(
    tp, n_lp, min_total_cost, ordered_paths, spectrum, cum_remaining, start_year
):
    if not _can_afford_from_year(cum_remaining, start_year, min_total_cost):
        return False, [], 0.0, spectrum

    trial_spectrum = spectrum.copy() if n_lp > 1 else spectrum
    placed = []
    demand_cost = 0.0

    for _ in range(n_lp):
        found = False
        for _, path, segments, regens, lp_cost, _ in ordered_paths:
            if not _can_afford_from_year(
                cum_remaining, start_year, demand_cost + lp_cost
            ):
                continue
            starts = [trial_spectrum.first_fit(seg, tp.slots) for seg in segments]
            if None in starts:
                continue
            if n_lp > 1:
                for seg, s in zip(segments, starts):
                    trial_spectrum.occupy(seg, s, tp.slots)
            placed.append((path, segments, regens, starts))
            demand_cost += lp_cost
            found = True
            break
        if not found:
            return False, [], 0.0, spectrum

    if n_lp == 1:
        _, segments, _, starts = placed[0]
        for seg, s in zip(segments, starts):
            spectrum.occupy(seg, s, tp.slots)
        return True, placed, demand_cost, spectrum

    return True, placed, demand_cost, trial_spectrum


def simulate_plan(
    G, demands, budgets_list, paths, options_by_demand, norm_vectors, chrom
):
    spectrum = Spectrum(G)
    sol = EonSolution()
    total_cost = 0.0

    cum_remaining = []
    running = 0.0
    for b in budgets_list:
        running += b
        cum_remaining.append(float(running))

    weights = [float(x) for x in chrom[:NUM_FORMULA_GENES]]
    slot_weight = float(chrom[NUM_FORMULA_GENES])

    ordered_demands, path_ranking, scored_demands = rank_demands_globally(
        demands, paths, norm_vectors, weights
    )
    sol.demand_scores = {
        d.id: (None if s == float("-inf") else round(float(s), 6))
        for s, d in scored_demands
    }
    sol.info["demand_scores"] = sol.demand_scores

    for d in ordered_demands:
        ranked_p = path_ranking[d.id]
        if not ranked_p:
            sol.block(d, "no path")
            continue

        rank_pos = {p_i: pos for pos, p_i in enumerate(ranked_p)}
        ordered_opts = sorted(
            options_by_demand[d.id],
            key=lambda o: (1.0 - slot_weight) * o[2] + slot_weight * o[3],
        )

        served = False
        for tp, n_lp, min_total_cost, _, valid_paths in ordered_opts:
            ordered_paths = sorted(
                valid_paths,
                key=lambda vp: (rank_pos.get(vp[0], len(ranked_p)), vp[0]),
            )
            ok, placed, demand_cost, next_spectrum = _try_provision_option(
                tp,
                n_lp,
                min_total_cost,
                ordered_paths,
                spectrum,
                cum_remaining,
                d.year,
            )
            if ok:
                spectrum = next_spectrum
                _commit_spend_from_year(cum_remaining, d.year, demand_cost)
                total_cost += demand_cost
                for path, _, regens, starts in placed:
                    sol.add_lightpath(
                        d, path, tp, starts, regenerators=regens, year=d.year
                    )
                served = True
                break

        if not served:
            sol.block(d, "no spectrum or budget")

    return sol, total_cost
