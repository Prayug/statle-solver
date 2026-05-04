# statle-solver

Tools for [statle.fun](https://statle.fun): six random Pokémon, assign each base stat at most once, maximize the sum. I use PokeAPI’s CSV-derived stats and a tiny **bitmask DP** so picks are optimal **in expectation** over the dex, not greedy on the current mon.

What’s in the box:

1. **Know the Pokémon** — best: read the numeric id from `/storage/pokemon/{id}/` on the page via Playwright (same ids as here). Fallback: screenshot + sprite hashes (**works**, fiddly).
2. **Play optimally** — 64 masks, precomputable `V(mask)`; runtime is argmax of `stat + V(mask without that stat)`.
3. **See the math** — recommendations include `value + E[future]` for each free stat.

## Algorithm (short)

Mask `M` = stats still unused. With one mon left to show and optimal play:

Define `V(M)` as the expected optimal total when only stats in mask `M` are still free (`V(∅)=0`). Recursion: see a random mon, pick `i ∈ M` maximizing `P.stat[i] + V(M with i cleared)`.

Greedy is close on average; the DP wins tied / borderline cases (e.g. which of Shuckle’s defenses to burn first).

## Browser hook (`live.py`)

Image URLs look like `https://statle.fun/storage/pokemon/10043/default.png` — those digits are the id we match to `pokemon_stats.json`.

- `python live.py` — launches Chromium.
- `python live.py --cdp http://127.0.0.1:9222` — attach to your Chrome (remote debugging).

## Vision (legacy `--screen`)

Artwork is official style on black. Pipeline: autocrop → square pad → 256px → pHash + dHash vs cached sprites. Distances ~10–30 vs ~150+ for wrong species when it’s working.

## Numbers (from `simulate.py`, full dex)

| Policy              | Mean total |
|---------------------|-----------:|
| Random-ish order    | ~451       |
| Greedy              | ~567       |
| **Optimal (DP)**    | **~571**   |

## Scripts

| File | Role |
|------|------|
| `data.py` | Fetch/cache CSV stats |
| `solver.py` | DP |
| `play.py` | Type names, get picks |
| `simulate.py` | Benchmark policies |
| `sprites.py` / `vision.py` | Image ID |
| `auto.py` | Clipboard rounds |
| `statle_dom.py` | DOM evaluate snippet |
| `live.py` | Floating assistant |
| `hunt_high_score.py` | Offline score hunt |
| `play_statle_live.py` | Real-site automation |

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 -m playwright install chromium   # for live.py browser mode

python3 live.py
python3 play.py
python3 simulate.py
python3 hunt_high_score.py --target 800 --workers 8
python3 play_statle_live.py --target 800 --workers 2   # experimental
```

Screen-only: `python3 live.py --screen --setup` once, then `python3 live.py --screen`. macOS will ask for screen recording permission.

## Caveats

- Assumes i.i.d. uniform mons like the default dex; gen filters would need a trimmed dataset.
- Six distinct stats per 6 rounds, same as the public rules text.

MIT licensed — see `LICENSE`.
