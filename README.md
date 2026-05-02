# statle-solver

Side project for [statle.fun](https://statle.fun): six random Pokémon, pick each stat (HP / Atk / Def / SpA / SpD / Spe) at most once — goal is max sum.

`data.py` pulls PokeAPI’s public CSVs into `pokemon_stats.json`. `solver.py` is a 6-bit mask DP for the optimal move when you can type the mon name in the terminal.

```bash
pip install -r requirements.txt
python data.py   # refresh cache if you want
python play.py
```

## Interactive rounds

`play.py` — type a species name or id each round; it prints the best stat and a per-option score table.

## simulate.py

Monte Carlo: same random games under greedy / fixed order / optimal. Good sanity check that the DP beats baselines.

## Vision / sprites

`sprites.py` downloads official art; `vision.py` crops screenshots and matches hashes. Messy but works when you refuse browser automation.

## auto.py

Clipboard flow: snip the mon, Enter, get pick — six rounds tracked in the terminal.

## live.py

Tk floater: `--screen` + mss watches a region, or default **browser** mode with Playwright reading `/storage/pokemon/{id}/` from the DOM (much more reliable).

## hunt_high_score.py

Offline multiprocessing: keep rolling optimal-policy games until someone clears a score target (e.g. 800).

## play_statle_live.py

Experimental: several headed Chromes trying to click through the real statle UI (reroll toggles, optional prune). Fragile but fun.
