from pynet2plan.eon.solution import EonSolution
from formulations.eon._formula_planner_core import (
    FEATURE_SPECS,
    NUM_FORMULA_GENES,
    prepare_instance,
    simulate_plan,
)

NAME = "static formula planner"
PROTECTION = False
REGENERATION = True
MULTI_PERIOD = True

PARAMETER_HELP = {
    "k": "Number of candidate paths of every demand (the k shortest in km).",
    "w_worth": "Weight for normalized worth in [-1, 1].",
    "w_length": "Weight for normalized length in [-1, 1].",
    "w_avg_centrality": "Weight for normalized avg path node degree in [-1, 1].",
    "w_cost_vs_slots": "Trade-off in [0, 1] between min cost (0) and min slots (1).",
}


def solve(
    G,
    demands,
    k=3,
    w_worth=1.0,
    w_length=-0.5,
    w_avg_centrality=-0.2,
    w_cost_vs_slots=0.5,
):
    if not demands:
        return EonSolution()

    chrom = [
        float(w_worth),
        float(w_length),
        float(w_avg_centrality),
        float(w_cost_vs_slots),
    ]
    budgets_list, _, paths, options_by_demand, norm_vectors = prepare_instance(
        G, demands, k
    )
    sol, _ = simulate_plan(
        G,
        demands,
        budgets_list,
        paths,
        options_by_demand,
        norm_vectors,
        chrom,
    )

    used_genes = {
        label: chrom[idx]
        for idx, (_, label) in enumerate(FEATURE_SPECS)
    }
    used_genes["cost_vs_slots_weight (w)"] = chrom[NUM_FORMULA_GENES]
    sol.winning_genes = used_genes
    return sol
