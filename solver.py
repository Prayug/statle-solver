"""Optimal solver for the statle.fun stat-picking game.

GAME
----
Six random Pokémon are revealed one at a time. For each one you must commit
to a single base stat (HP / Atk / Def / SpA / SpD / Spe) and you may use
each stat exactly once across the six rounds. The score is the sum of the
six base stat values you locked in. You can't see future Pokémon when
choosing.

ALGORITHM
---------
This is a finite-horizon online assignment problem with a tiny state space,
so we can solve it *exactly* by bitmask DP.

Let M be a bitmask over the 6 stats indicating which stats are still
unassigned. There are exactly popcount(M) Pokémon left to come, all i.i.d.
uniform over the Pokédex (a perfectly fine approximation – the game samples
from ~1000 Pokémon, so without-replacement effects are negligible over
6 draws).

Define the value function
    V(M) = E_P [ max_{i ∈ M} ( P.stat[i] + V(M XOR bit_i) ) ]
    V(0) = 0
i.e. the expected total score under the optimal policy when M stats remain.
The expectation is over the next random Pokémon.

The optimal policy at runtime is then
    π(P, M) = argmax_{i ∈ M} ( P.stat[i] + V(M XOR bit_i) ).

In words: don't be greedy. When Blissey shows up with HP=255, taking HP is
obvious – but when a "merely above-average" Pokémon shows up, the right
question is "is its best stat unusually high *for that stat*, given what
I'd otherwise expect to see in future rounds?" The DP captures exactly that
by comparing each candidate stat against the expected continuation value
of the residual problem.

Complexity: 64 subsets × |Pokédex| × 6 ≈ 4·10^5 ops. Instant.
"""

from __future__ import annotations

from data import STAT_KEYS, STAT_LABELS, Pokemon, load_pokemon

ALL_STATS_MASK = 0b111111  # all 6 stats available


class Solver:
    """Bitmask-DP solver. Construct once per Pokédex, then query freely."""

    def __init__(self, pokedex: list[Pokemon]) -> None:
        self.pokedex = pokedex
        self._stats: tuple[tuple[int, ...], ...] = tuple(p.stats for p in pokedex)
        self._n = len(self._stats)
        self._cache: dict[int, float] = {}

    def value(self, mask: int) -> float:
        """Expected total score under the optimal policy, given `mask` stats remain."""
        cached = self._cache.get(mask)
        if cached is not None:
            return cached
        if mask == 0:
            self._cache[0] = 0.0
            return 0.0
        cont = [0.0] * 6
        bits: list[int] = []
        for i in range(6):
            if mask & (1 << i):
                cont[i] = self.value(mask ^ (1 << i))
                bits.append(i)

        total = 0.0
        for stats in self._stats:
            best = -1.0
            for i in bits:
                v = stats[i] + cont[i]
                if v > best:
                    best = v
            total += best
        result = total / self._n
        self._cache[mask] = result
        return result

    def recommend(self, pokemon: Pokemon, mask: int) -> tuple[str, float, dict[str, float]]:
        """Pick the optimal stat for `pokemon` given remaining-stats `mask`.

        Returns (stat_key, expected_total_from_here, full_breakdown).
        Breakdown maps each *available* stat to (current_value + V(mask\\{i})).
        """
        if mask == 0:
            raise ValueError("No stats remaining.")
        breakdown: dict[str, float] = {}
        best_key, best_val = None, -1.0
        for i in range(6):
            if not (mask & (1 << i)):
                continue
            score = pokemon.stats[i] + self.value(mask ^ (1 << i))
            breakdown[STAT_KEYS[i]] = score
            if score > best_val:
                best_val = score
                best_key = STAT_KEYS[i]
        assert best_key is not None
        return best_key, best_val, breakdown


def stat_index(key: str) -> int:
    return STAT_KEYS.index(key)


def mask_of(remaining_keys: list[str]) -> int:
    m = 0
    for k in remaining_keys:
        m |= 1 << stat_index(k)
    return m


def keys_of(mask: int) -> list[str]:
    return [STAT_KEYS[i] for i in range(6) if mask & (1 << i)]


# ---------- baseline policies for comparison ----------

def greedy_pick(pokemon: Pokemon, mask: int) -> str:
    """Always take the highest available stat on this Pokémon."""
    best_key, best_val = None, -1
    for i in range(6):
        if not (mask & (1 << i)):
            continue
        if pokemon.stats[i] > best_val:
            best_val = pokemon.stats[i]
            best_key = STAT_KEYS[i]
    assert best_key is not None
    return best_key


def fixed_order_pick(order: list[str]):
    """Policy that locks stats in a predetermined order regardless of who shows up.

    `order[k]` is the stat used in round k (0-indexed)."""
    order_keys = list(order)

    def pick(_pokemon: Pokemon, mask: int) -> str:  # noqa: ARG001
        # Take the first stat in `order` that's still available.
        for k in order_keys:
            if mask & (1 << stat_index(k)):
                return k
        raise RuntimeError("No remaining stat in fixed order.")

    return pick


# ---------- demo / sanity check ----------

def main() -> None:
    pokedex = load_pokemon()
    solver = Solver(pokedex)
    full = solver.value(ALL_STATS_MASK)
    print(f"Pokédex size: {len(pokedex)}")
    print(f"Expected total under OPTIMAL policy: {full:.2f}")

    # Show single-stat pickaverages (what greedy hopes for, in expectation)
    avgs = {k: sum(p.stat(k) for p in pokedex) / len(pokedex) for k in STAT_KEYS}
    print("\nMean base stats across the Pokédex:")
    for k in STAT_KEYS:
        print(f"  {STAT_LABELS[k]:<8} {avgs[k]:6.2f}")

    print("\nValue function V(M) for selected masks:")
    for keys in (
        STAT_KEYS,                       # all 6 remaining (full game value)
        ["hp", "atk", "def"],            # 3 left
        ["spa"],                         # 1 left
    ):
        m = mask_of(keys)
        print(f"  V({'+'.join(keys):<20}) = {solver.value(m):7.2f}")


if __name__ == "__main__":
    main()
