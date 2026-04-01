"""Auto-play assistant for statle.fun.

Workflow:
  1. Open statle.fun in your browser.
  2. Run this script.
  3. Each round:
       a. Press ``Cmd+Shift+Ctrl+4`` on macOS (or ``Win+Shift+S`` on Windows)
          and snip the Pokémon (or the whole window – the autocrop handles
          either). The screenshot lands on the clipboard.
       b. Hit Enter in the terminal.
       c. The script identifies the Pokémon, shows the optimal stat to pick
          along with full reasoning, and remembers which stats are gone.
  4. After 6 rounds it prints the final total and the per-round breakdown.

Type ``r`` to re-capture the current round (in case the wrong Pokémon was
identified), ``s <name>`` to override the identification, or ``q`` to quit.
"""

from __future__ import annotations

import sys

from PIL import Image

from data import STAT_KEYS, STAT_LABELS, Pokemon, load_pokemon
from solver import ALL_STATS_MASK, Solver, keys_of, stat_index
from sprites import build_or_load
from vision import Identification, from_clipboard, identify_image


def find_by_name(query: str, pokedex: list[Pokemon]) -> Pokemon | None:
    q = query.strip().lower().replace(" ", "-").replace(".", "")
    for p in pokedex:
        if p.name == q:
            return p
    # substring fallback
    matches = [p for p in pokedex if q in p.name]
    if len(matches) == 1:
        return matches[0]
    if matches:
        print("  multiple matches:", ", ".join(p.name for p in matches[:8]))
    return None


def show_identification(ident: Identification) -> None:
    e = ident.entry
    flag = "✓" if ident.confident else "?"
    print(f"  [{flag}] identified: {e.name}  (#{e.pid})  combined-distance={ident.distance}")
    if not ident.confident:
        print("     low confidence – top candidates:")
        for cand, dist in ident.candidates[:5]:
            print(f"       d={dist:>4}  {cand.name}  (#{cand.pid})")


def show_recommendation(pokemon: Pokemon, mask: int, solver: Solver) -> str:
    pick, exp, breakdown = solver.recommend(pokemon, mask)
    print(f"  base stats: " + ", ".join(
        f"{STAT_LABELS[k]}={pokemon.stat(k)}" for k in STAT_KEYS
    ))
    print("  decision (current value + E[future] = score):")
    items = sorted(breakdown.items(), key=lambda kv: -kv[1])
    for k, score in items:
        cur = pokemon.stat(k)
        future = score - cur
        marker = "→" if k == pick else " "
        print(
            f"     {marker} {STAT_LABELS[k]:<8} now={cur:>3}  + E[future]={future:6.2f}  = {score:7.2f}"
        )
    return pick


def capture() -> Image.Image | None:
    img = from_clipboard()
    if img is None:
        print("  ! clipboard has no image – take a screenshot first")
        print("    (macOS: Ctrl+Cmd+Shift+4, then drag a region)")
    return img


def main() -> None:
    print("Loading Pokédex + solver...")
    pokedex = load_pokemon()
    solver = Solver(pokedex)
    solver.value(ALL_STATS_MASK)
    pid_to_pokemon = {p.id: p for p in pokedex}
    print("Loading sprite database...")
    entries = build_or_load()
    print(
        f"Ready. {len(pokedex)} Pokémon, {len(entries)} sprites, "
        f"E[optimal] = {solver.value(ALL_STATS_MASK):.2f}\n"
    )

    mask = ALL_STATS_MASK
    total = 0
    history: list[tuple[str, str, int]] = []  # (name, stat_key, value)

    round_num = 1
    while round_num <= 6 and mask != 0:
        remaining = keys_of(mask)
        print(f"── Round {round_num}/6 ── stats remaining: " +
              ", ".join(STAT_LABELS[k] for k in remaining))
        print("Snip the Pokémon to your clipboard, then press Enter (q quit, s NAME override):")
        try:
            cmd = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if cmd.lower() in {"q", "quit", "exit"}:
            return

        # Manual override: `s blissey`
        if cmd.lower().startswith("s "):
            mon = find_by_name(cmd[2:], pokedex)
            if mon is None:
                print(f"  ?  no Pokémon matches '{cmd[2:]}'")
                continue
            print(f"  manual override → {mon.name}")
        else:
            img = capture()
            if img is None:
                continue
            ident = identify_image(img, entries)
            show_identification(ident)
            if ident.entry.pid not in pid_to_pokemon:
                print("  !! identified Pokémon not in stats DB; skipping")
                continue
            mon = pid_to_pokemon[ident.entry.pid]
            if not ident.confident:
                ans = input("  accept? [y]/n/<name>: ").strip().lower()
                if ans in {"n", "no"}:
                    continue
                if ans and ans not in {"y", "yes", ""}:
                    override = find_by_name(ans, pokedex)
                    if override is None:
                        print("  ?  unknown name, retry round")
                        continue
                    mon = override
                    print(f"  using {mon.name}")

        pick = show_recommendation(mon, mask, solver)
        gained = mon.stat(pick)
        total += gained
        mask ^= 1 << stat_index(pick)
        history.append((mon.name, pick, gained))
        print(f"  → lock in {STAT_LABELS[pick]} = {gained}.  running total: {total}\n")
        round_num += 1

    print("=" * 56)
    print(f"FINAL TOTAL: {total}")
    for name, k, v in history:
        print(f"  {STAT_LABELS[k]:<8} {v:>3}  ←  {name}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
