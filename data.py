"""Fetch and cache Pokémon base stats from PokeAPI's source CSVs.

We pull the raw CSVs that PokeAPI itself loads from (single small HTTP call
each, no rate limits), parse them, and cache the result locally so subsequent
runs are instant and offline-friendly.
"""

from __future__ import annotations

import csv
import io
import json
import os
from dataclasses import dataclass

import requests

POKEAPI_RAW = "https://raw.githubusercontent.com/PokeAPI/pokeapi/master/data/v2/csv"
POKEMON_URL = f"{POKEAPI_RAW}/pokemon.csv"
STATS_URL = f"{POKEAPI_RAW}/pokemon_stats.csv"

CACHE_PATH = os.path.join(os.path.dirname(__file__), "pokemon_stats.json")

# PokeAPI stat ids -> our canonical short names (in canonical order).
STAT_ID_TO_KEY = {1: "hp", 2: "atk", 3: "def", 4: "spa", 5: "spd", 6: "spe"}
STAT_KEYS = ["hp", "atk", "def", "spa", "spd", "spe"]
STAT_LABELS = {
    "hp": "HP",
    "atk": "Attack",
    "def": "Defense",
    "spa": "Sp. Atk",
    "spd": "Sp. Def",
    "spe": "Speed",
}


@dataclass(frozen=True)
class Pokemon:
    id: int
    name: str
    stats: tuple[int, int, int, int, int, int]  # in STAT_KEYS order

    def stat(self, key: str) -> int:
        return self.stats[STAT_KEYS.index(key)]

    @property
    def bst(self) -> int:
        return sum(self.stats)


def _fetch_csv(url: str) -> list[dict]:
    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    return list(csv.DictReader(io.StringIO(resp.text)))


def _build_from_remote() -> list[Pokemon]:
    pokemon_rows = _fetch_csv(POKEMON_URL)
    stats_rows = _fetch_csv(STATS_URL)

    # Keep ALL Pokémon variants – default species (ids 1..1025) AND alternate
    # forms (ids 10001+): Mega, Alolan, Galarian, Hisuian, Paldean, Gigantamax,
    # Origin/Therian/etc. Each has its own row with its own base stats in the
    # PokeAPI source CSVs.
    keep_ids: dict[int, str] = {}
    for row in pokemon_rows:
        pid = int(row["id"])
        keep_ids[pid] = row["identifier"]

    by_id: dict[int, dict[str, int]] = {pid: {} for pid in keep_ids}
    for row in stats_rows:
        pid = int(row["pokemon_id"])
        if pid not in by_id:
            continue
        sid = int(row["stat_id"])
        if sid not in STAT_ID_TO_KEY:
            continue  # 7=accuracy, 8=evasion (not base stats)
        by_id[pid][STAT_ID_TO_KEY[sid]] = int(row["base_stat"])

    out: list[Pokemon] = []
    for pid, name in sorted(keep_ids.items()):
        s = by_id.get(pid, {})
        if len(s) != 6:
            continue
        out.append(
            Pokemon(
                id=pid,
                name=name,
                stats=tuple(s[k] for k in STAT_KEYS),  # type: ignore[arg-type]
            )
        )
    return out


def load_pokemon(force_refresh: bool = False) -> list[Pokemon]:
    """Return every default-form Pokémon with its 6 base stats."""
    if not force_refresh and os.path.exists(CACHE_PATH):
        with open(CACHE_PATH) as f:
            raw = json.load(f)
        return [Pokemon(p["id"], p["name"], tuple(p["stats"])) for p in raw]

    print("Fetching Pokémon stats from PokeAPI source CSVs...")
    pokemon = _build_from_remote()
    with open(CACHE_PATH, "w") as f:
        json.dump(
            [{"id": p.id, "name": p.name, "stats": list(p.stats)} for p in pokemon],
            f,
        )
    print(f"Cached {len(pokemon)} Pokémon to {CACHE_PATH}")
    return pokemon


if __name__ == "__main__":
    mons = load_pokemon(force_refresh=True)
    print(f"Loaded {len(mons)} Pokémon.")
    print("Examples:")
    for p in mons[:3] + mons[-3:]:
        labels = ", ".join(f"{STAT_LABELS[k]}={p.stat(k)}" for k in STAT_KEYS)
        print(f"  #{p.id:>4} {p.name:<20} {labels}  BST={p.bst}")
