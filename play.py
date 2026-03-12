"""Interactive Statle assistant.

Run six rounds. Each round, type the Pokémon name (e.g. ``blissey`` or
``mr-mime``) and the solver tells you which stat to lock in, *plus* shows
its full reasoning – the expected total score for each candidate stat,
i.e. ``current_value + V(mask without that stat)``.

Quit anytime with ``q``.
"""

from __future__ import annotations

import sys
from difflib import get_close_matches

from data import STAT_KEYS, STAT_LABELS, Pokemon, load_pokemon
from solver import ALL_STATS_MASK, Solver, keys_of, stat_index


def find_pokemon(query: str, pokedex: list[Pokemon]) -> Pokemon | None:
    q = query.strip().lower().replace(" ", "-").replace(".", "")
    by_name = {p.name: p for p in pokedex}
    if q in by_name:
        return by_name[q]
    # Try numeric ID.
    if q.isdigit():
        pid = int(q)
        for p in pokedex:
            if p.id == pid:
                return p
    # Fuzzy fallback.
    matches = get_close_matches(q, by_name.keys(), n=3, cutoff=0.6)
    if len(matches) == 1:
        return by_name[matches[0]]
    if matches:
        print(f"  ?  did you mean: {', '.join(matches)}")
    return None


def render_breakdown(pokemon: Pokemon, mask: int, breakdown: dict[str, float], pick: str) -> str:
    lines = []
    # Sort by score descending so the optimal pick is on top.
    for k, score in sorted(breakdown.items(), key=lambda kv: -kv[1]):
        cur = pokemon.stat(k)
        future = score - cur
        marker = "→" if k == pick else " "
        lines.append(
            f"   {marker} {STAT_LABELS[k]:<8} now={cur:>3}  + E[future]={future:6.2f}  = {score:7.2f}"
        )
    return "\n".join(lines)


def play(pokedex: list[Pokemon], solver: Solver) -> None:
    print(f"Loaded {len(pokedex)} Pokémon. Expected optimal total = {solver.value(ALL_STATS_MASK):.2f}\n")
    mask = ALL_STATS_MASK
    total = 0
    chosen: list[tuple[str, str, int]] = []  # (pokemon name, stat, value)

    for round_num in range(1, 7):
        if mask == 0:
            break
        remaining = keys_of(mask)
        print(f"── Round {round_num}/6 ── stats remaining: {', '.join(STAT_LABELS[k] for k in remaining)}")
        while True:
            try:
                raw = input("Pokémon> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return
            if raw.lower() in {"q", "quit", "exit"}:
                return
            if not raw:
                continue
            mon = find_pokemon(raw, pokedex)
            if mon is None:
                print(f"  ?  no Pokémon found for '{raw}'. Try a name like 'blissey' or an ID like '113'.")
                continue
            break

        pick, expected_total_from_here, breakdown = solver.recommend(mon, mask)
        gained = mon.stat(pick)
        total += gained
        mask ^= 1 << stat_index(pick)
        chosen.append((mon.name, pick, gained))

        print(f"  #{mon.id} {mon.name}  (BST {mon.bst}) – pick {STAT_LABELS[pick]} = {gained}")
        print(render_breakdown(mon, mask | (1 << stat_index(pick)), breakdown, pick))
        print(f"  running total: {total}    (E[final] from here = {expected_total_from_here + (total - gained):.2f})\n")

    print("=" * 50)
    print(f"FINAL TOTAL: {total}")
    for name, k, v in chosen:
        print(f"  {STAT_LABELS[k]:<8} {v:>3}  from {name}")


def main() -> None:
    pokedex = load_pokemon()
    solver = Solver(pokedex)
    # Warm the cache (~instant) so first query has no latency.
    solver.value(ALL_STATS_MASK)
    try:
        play(pokedex, solver)
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
