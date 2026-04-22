"""Run many parallel optimal-play simulations until one game beats a target total.

Each worker repeatedly rolls six i.i.d. uniform Pokémon, plays them with the
DP policy from ``solver.py``, and stops the whole run when *any* worker gets a
final sum strictly greater than ``--target`` (default 800).

  python hunt_high_score.py --target 800 --workers 8

Uses subprocess-style isolation via ``spawn`` so each process has its own
solver cache and RNG stream.
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import queue
import random
import sys
import time
from typing import Any

from data import STAT_LABELS, load_pokemon
from solver import ALL_STATS_MASK, Solver, stat_index


def _play_one_optimal(
    pokedex: list, solver: Solver, rng: random.Random
) -> tuple[int, list[tuple[int, str, str, int]]]:
    """Return (total, [(id, name, stat_key, value), ...])."""
    mask = ALL_STATS_MASK
    total = 0
    trace: list[tuple[int, str, str, int]] = []
    for _ in range(6):
        mon = rng.choice(pokedex)
        pick, _, _ = solver.recommend(mon, mask)
        v = mon.stat(pick)
        total += v
        trace.append((mon.id, mon.name, pick, v))
        mask ^= 1 << stat_index(pick)
    return total, trace


def _worker(
    wid: int,
    target: int,
    seed: int,
    out: mp.Queue,
    stop: mp.Event,
) -> None:
    rng = random.Random(seed)
    pokedex = load_pokemon()
    solver = Solver(pokedex)
    solver.value(ALL_STATS_MASK)

    local = 0
    while not stop.is_set():
        score, trace = _play_one_optimal(pokedex, solver, rng)
        local += 1

        if score > target:
            out.put(
                {
                    "worker": wid,
                    "score": score,
                    "games": local,
                    "trace": trace,
                }
            )
            stop.set()
            return


def main() -> None:
    parser = argparse.ArgumentParser(description="Parallel hunt for score > target (optimal policy).")
    parser.add_argument("--target", type=int, default=800, help="Stop when any run scores above this (strict >).")
    parser.add_argument(
        "--workers",
        type=int,
        default=max(1, mp.cpu_count() or 4),
        help="Parallel processes (default: CPU count).",
    )
    parser.add_argument("--seed", type=int, default=0, help="Base seed; each worker gets seed+wid*1_000_003.")
    args = parser.parse_args()

    if args.target < 0:
        print("target must be non-negative", file=sys.stderr)
        sys.exit(2)

    ctx = mp.get_context("spawn")
    out: mp.Queue = ctx.Queue()
    stop: mp.Event = ctx.Event()

    procs = [
        ctx.Process(
            target=_worker,
            args=(wid, args.target, args.seed + wid * 1_000_003, out, stop),
        )
        for wid in range(args.workers)
    ]

    t0 = time.perf_counter()
    for p in procs:
        p.start()

    result: dict[str, Any] = out.get()
    stop.set()

    while True:
        try:
            out.get_nowait()
        except queue.Empty:
            break

    for p in procs:
        p.join(timeout=5)

    elapsed = time.perf_counter() - t0

    print(f"\nHit score {result['score']} > {args.target} after {result['games']} games in worker {result['worker']}.")
    print(f"Wall time {elapsed:.2f}s.\n")
    print("Rounds (optimal policy, uniform random Pokémon):")
    for i, (pid, name, k, v) in enumerate(result["trace"], 1):
        print(f"  {i}. #{pid} {name}: {STAT_LABELS[k]} = {v}")
    print(f"  TOTAL: {result['score']}")


if __name__ == "__main__":
    main()
