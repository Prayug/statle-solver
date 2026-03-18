"""Benchmark the optimal policy against simple baselines.

Plays N independent 6-round games (i.i.d. uniform Pokémon draws) under
several policies and reports mean / std / percentiles of the final score.

Baselines:

  * greedy            – always take the highest still-available stat.
  * fixed-best-order  – commit to a single stat order chosen up front.
                        We try the order that the DP suggests is best:
                        sort stats by ascending mean (rare-high stats first)
                        so we burn picks early on stats with low ceilings.
  * optimal           – the bitmask DP π* from solver.py.
"""

from __future__ import annotations

import argparse
import random
import statistics

from data import STAT_KEYS, STAT_LABELS, Pokemon, load_pokemon
from solver import (
    ALL_STATS_MASK,
    Solver,
    fixed_order_pick,
    greedy_pick,
    stat_index,
)


def play_one(policy, pokedex: list[Pokemon], rng: random.Random) -> int:
    mask = ALL_STATS_MASK
    total = 0
    for _ in range(6):
        mon = rng.choice(pokedex)
        if hasattr(policy, "recommend"):
            pick, _, _ = policy.recommend(mon, mask)
        else:
            pick = policy(mon, mask)
        total += mon.stat(pick)
        mask ^= 1 << stat_index(pick)
    return total


def summarize(scores: list[int], label: str) -> None:
    mean = statistics.mean(scores)
    std = statistics.pstdev(scores)
    sorted_s = sorted(scores)
    p10 = sorted_s[len(scores) // 10]
    p50 = sorted_s[len(scores) // 2]
    p90 = sorted_s[(len(scores) * 9) // 10]
    print(
        f"  {label:<22} mean={mean:7.2f}  σ={std:6.2f}  "
        f"p10={p10:>4}  p50={p50:>4}  p90={p90:>4}  max={max(scores)}"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("-n", "--games", type=int, default=20000)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    pokedex = load_pokemon()
    solver = Solver(pokedex)
    solver.value(ALL_STATS_MASK)  # warm cache

    # Smart-ish fixed order: assign stats whose Pokédex-wide mean is *lowest*
    # in the early rounds (so we don't waste them) and save the highest-mean
    # stats for later. With only fixed order, we can't react to Blissey.
    means = {k: sum(p.stat(k) for p in pokedex) / len(pokedex) for k in STAT_KEYS}
    smart_order = sorted(STAT_KEYS, key=lambda k: means[k])  # low-mean first
    print(f"Theoretical V(all) = {solver.value(ALL_STATS_MASK):.2f}")
    print(f"Smart fixed order: {' → '.join(STAT_LABELS[k] for k in smart_order)}\n")

    rng = random.Random(args.seed)
    # Deterministic-ish: pre-roll all draws so every policy sees the same games.
    games = [[rng.choice(pokedex) for _ in range(6)] for _ in range(args.games)]

    def run(policy_fn, *, is_solver: bool = False) -> list[int]:
        out = []
        for game in games:
            mask = ALL_STATS_MASK
            total = 0
            for mon in game:
                if is_solver:
                    pick, _, _ = solver.recommend(mon, mask)
                else:
                    pick = policy_fn(mon, mask)
                total += mon.stat(pick)
                mask ^= 1 << stat_index(pick)
            out.append(total)
        return out

    print(f"Running {args.games} games per policy...\n")
    summarize(run(greedy_pick), "greedy")
    summarize(run(fixed_order_pick(smart_order)), "fixed (smart order)")
    summarize(run(fixed_order_pick(STAT_KEYS)), "fixed (HP→Atk→…→Spe)")
    summarize(run(None, is_solver=True), "OPTIMAL (DP)")


if __name__ == "__main__":
    main()
