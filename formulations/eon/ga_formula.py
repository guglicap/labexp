import random
import pygad

from pynet2plan.eon.solution import EonSolution
from formulations.eon._formula_planner_core import (
    FEATURE_SPECS,
    NUM_FORMULA_GENES,
    plan_score,
    prepare_instance,
    simulate_plan,
)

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


def _optimize_chromosome(rng, seed, pop_size, n_gen, fitness_func):
    initial_pop = [
        [1.0, -0.5, -0.2, 0.0],
        [1.0, -0.5, -0.2, 0.5],
        [1.0, -0.5, -0.2, 1.0],
    ][:pop_size]

    while len(initial_pop) < pop_size:
        genes = [rng.uniform(-1.0, 1.0) for _ in range(NUM_FORMULA_GENES)]
        genes.append(rng.random())
        initial_pop.append(genes)

    gene_space = [{"low": -1.0, "high": 1.0} for _ in range(NUM_FORMULA_GENES)] + [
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
        mutation_type="random",
        mutation_probability=0.25,
        mutation_by_replacement=True,
        random_seed=seed,
        parallel_processing=None,
        suppress_warnings=True,
    )
    ga.run()
    return ga.best_solution()


def _attach_winning_genes(sol, best_chrom, best_fitness):
    winning_genes = {
        label: float(best_chrom[idx])
        for idx, (_, label) in enumerate(FEATURE_SPECS)
    }
    winning_genes["cost_vs_slots_weight (w)"] = float(best_chrom[NUM_FORMULA_GENES])
    sol.winning_genes = winning_genes

    print(f"\n--- Winning genes (fitness={best_fitness:.4f}) ---")
    for label, val in winning_genes.items():
        print(f"{label}: {val:.4f}")


def solve(G, demands, seed=1, k=3, pop_size=40, n_gen=60):
    if not demands:
        return EonSolution()

    budgets_list, T, paths, options_by_demand, norm_vectors = prepare_instance(
        G, demands, k
    )
    rng = random.Random(seed)

    def fitness_func(ga_instance, solution, solution_idx):
        sol, total_cost = simulate_plan(
            G,
            demands,
            budgets_list,
            paths,
            options_by_demand,
            norm_vectors,
            solution,
        )
        return plan_score(sol, demands, T) - 1e-4 * total_cost

    best_chrom, best_fitness, _ = _optimize_chromosome(
        rng, seed, pop_size, n_gen, fitness_func
    )
    sol, _ = simulate_plan(
        G,
        demands,
        budgets_list,
        paths,
        options_by_demand,
        norm_vectors,
        best_chrom,
    )
    _attach_winning_genes(sol, best_chrom, best_fitness)
    return sol
