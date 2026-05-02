"""Fully AFK https://statle.fun automation: optimal picks, reroll, optional reset.

**Randomize / reroll** uses the real DOM node: `pointerdown` → wait → `pointerup`,
or **toggle** mode (default): two ``.click()`` calls spaced apart for UIs where
one click starts cycling and a **second** click stops (no manual mouse needed).

**Pruning** (optional only): comparing DP *expected* final score to a trophy
target like 800 is wrong — that expectation stays ~450–550 almost always, so it
reset every run.  Use **running-total** prune instead: e.g. after 4 locked stats,
if ``TOTAL`` on the page is still below 300, reset.  Disabled by default.

  python play_statle_live.py --target 800 --workers 2
  python play_statle_live.py --randomize-mode toggle --random-gap-ms-min 200 --random-gap-ms-max 900
  python play_statle_live.py --prune-after-locks 4 --prune-if-total-under 320
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import queue
import random
import sys
import time
from typing import Any

from data import load_pokemon
from solver import ALL_STATS_MASK, Solver, stat_index
from statle_dom import EXTRACT_FULL_STATE_JS, STATLE_URL

CLICK_STAT_INDEX_JS = r"""
(idx) => {
  const norm = (s) =>
    (s || '')
      .replace(/\u00a0/g, ' ')
      .replace(/[\u2010-\u2015\u2212\ufe58\ufe63\uff0d]/g, '-')
      .replace(/\s+/g, ' ')
      .trim();

  const cardForImg = (img) => {
    let el = img;
    let best = null;
    for (let i = 0; i < 14 && el; i++, el = el.parentElement) {
      const text = norm(el.innerText || '');
      if (/TOTAL\s*:/i.test(text) && /HP\s*:/i.test(text)) best = el;
    }
    return best || img.closest('[class*="rounded-3xl"]') || img.parentElement;
  };

  const labelToStatIndex = (rawText) => {
    const t = norm(rawText).toUpperCase();
    const head = t.slice(0, 48);
    if (/^SP\.?\s*DEF\b/.test(head) || head.startsWith('SP DEF')) return 4;
    if (/^SP\.?\s*ATK\b/.test(head) || head.startsWith('SP ATK') || /^SPA\b/.test(head))
      return 3;
    if (/^HP\b/.test(head)) return 0;
    if (/^ATK\b/.test(head) || /^ATTACK\b/.test(head)) return 1;
    if (/^DEF\b/.test(head) || /^DEFENSE\b/.test(head)) return 2;
    if (/^SPD\b/.test(head) || /^SPE\b/.test(head) || /^SPEED\b/.test(head)) return 5;
    return -1;
  };

  const controlLooksUsed = (el) => {
    try {
      if (el.disabled) return true;
      if (el.getAttribute('aria-disabled') === 'true') return true;
      if (el.getAttribute('aria-pressed') === 'true') return true;
      if (el.getAttribute('aria-selected') === 'true') return true;
      const st = window.getComputedStyle(el);
      if (st.pointerEvents === 'none') return true;
      const op = parseFloat(st.opacity);
      if (!Number.isNaN(op) && op < 0.82) return true;
      const cls = String(el.className || '').toLowerCase();
      if (
        cls.includes('disabled') ||
        cls.includes('cursor-not-allowed') ||
        cls.includes('pointer-events-none')
      )
        return true;
      return false;
    } catch (e) {
      return false;
    }
  };

  const imgs = [...document.querySelectorAll('img')];
  const candidates = [];
  for (const img of imgs) {
    const src = img.currentSrc || img.src || '';
    const j = src.indexOf('/pokemon/');
    if (j === -1) continue;
    const rest = src.slice(j + '/pokemon/'.length);
    const mId = rest.match(/^(\d+)/);
    if (!mId) continue;
    const r = img.getBoundingClientRect();
    const area = Math.max(0, r.width) * Math.max(0, r.height);
    const vis =
      r.bottom > 0 &&
      r.right > 0 &&
      r.top < (window.innerHeight || 0) &&
      r.left < (window.innerWidth || 0);
    if (!vis || area < 40 * 40) continue;
    const card = cardForImg(img);
    const panelRaw = (card && (card.innerText || '')) || '';
    if (!panelRaw || !/TOTAL\s*:/i.test(panelRaw)) continue;
    candidates.push({ area, card });
  }
  candidates.sort((a, b) => b.area - a.area);
  if (!candidates.length) return { ok: false, reason: 'no card' };

  const card = candidates[0].card;
  const nodes = [...card.querySelectorAll('button, [role="button"]')];
  const hits = [];
  for (const el of nodes) {
    const t = norm(el.innerText || '');
    if (t.length < 2 || t.length > 80) continue;
    const i = labelToStatIndex(t);
    if (i !== idx) continue;
    const r = el.getBoundingClientRect();
    hits.push({ el, area: r.width * r.height });
  }
  hits.sort((a, b) => a.area - b.area);
  if (!hits.length) return { ok: false, reason: 'no button' };
  const el = hits[0].el;
  if (controlLooksUsed(el)) return { ok: false, reason: 'used' };
  el.click();
  return { ok: true };
}
"""

CLICK_MENU_HINT_JS = r"""
() => {
  const want = [
    'endless', 'play', 'start', 'again', 'new game', 'continue', 'next run',
    'retry',
  ];
  const nodes = [...document.querySelectorAll('button, [role="button"], a')];
  for (const el of nodes) {
    const t = (el.innerText || '').toLowerCase().replace(/\s+/g, ' ').trim();
    if (t.length > 80) continue;
    for (const w of want) {
      if (t.includes(w)) {
        el.click();
        return t.slice(0, 60);
      }
    }
  }
  return '';
}
"""

# Shared finder: smallest matching interactive element (prefer real control).
_REROLL_FIND_BODY = r"""
  const kw = [
    'random', 'reroll', 'shuffle', 'rerandom', 'spin', 'cycle', 'mix',
    'new mon', 'swap',
  ];
  const nodes = [
    ...document.querySelectorAll(
      'button, [role="button"], [class*="cursor-pointer"], a[href]'
    ),
  ];
  let best = null;
  let bestArea = Infinity;
  for (const el of nodes) {
    const blob = [
      (el.innerText || ''),
      (el.getAttribute('aria-label') || ''),
      (el.getAttribute('title') || ''),
      (el.getAttribute('data-tooltip') || ''),
    ]
      .join(' ')
      .toLowerCase();
    if (blob.length > 160) continue;
    let hit = false;
    for (const k of kw) {
      if (blob.includes(k)) {
        hit = true;
        break;
      }
    }
    if (!hit) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 6 || r.height < 6) continue;
    const a = r.width * r.height;
    if (a < bestArea) {
      bestArea = a;
      best = el;
    }
  }
  return best;
"""

RANDOMIZE_POINTER_DOWN_JS = (
    r"""
() => {
  const findEl = () => {"""
    + _REROLL_FIND_BODY
    + r"""};
  const el = findEl();
  if (!el) return false;
  window.__statleRerollEl = el;
  try {
    el.focus({ preventScroll: true });
  } catch (e) {}
  const r = el.getBoundingClientRect();
  const cx = r.left + r.width / 2;
  const cy = r.top + r.height / 2;
  el.dispatchEvent(
    new PointerEvent('pointerdown', {
      bubbles: true,
      cancelable: true,
      pointerId: 1,
      pointerType: 'mouse',
      isPrimary: true,
      clientX: cx,
      clientY: cy,
      pressure: 0.5,
      buttons: 1,
    })
  );
  el.dispatchEvent(
    new MouseEvent('mousedown', {
      bubbles: true,
      cancelable: true,
      clientX: cx,
      clientY: cy,
      button: 0,
      buttons: 1,
    })
  );
  return true;
}
"""
)

RANDOMIZE_POINTER_UP_JS = r"""
() => {
  const el = window.__statleRerollEl;
  if (!el) return false;
  let cx = 0;
  let cy = 0;
  try {
    const r = el.getBoundingClientRect();
    cx = r.left + r.width / 2;
    cy = r.top + r.height / 2;
  } catch (e) {}
  el.dispatchEvent(
    new PointerEvent('pointerup', {
      bubbles: true,
      cancelable: true,
      pointerId: 1,
      pointerType: 'mouse',
      isPrimary: true,
      clientX: cx,
      clientY: cy,
      pressure: 0,
      buttons: 0,
    })
  );
  el.dispatchEvent(
    new MouseEvent('mouseup', {
      bubbles: true,
      cancelable: true,
      clientX: cx,
      clientY: cy,
      button: 0,
      buttons: 0,
    })
  );
  window.__statleRerollEl = null;
  return true;
}
"""

RANDOMIZE_CLICK_REROLL_JS = (
    r"""
() => {
  const findEl = () => {"""
    + _REROLL_FIND_BODY
    + r"""};
  const el = findEl();
  if (!el) return false;
  try {
    el.focus({ preventScroll: true });
  } catch (e) {}
  el.click();
  return true;
}
"""
)

RESET_PAGE_JS = r"""
() => {
  const all = document.querySelectorAll('button, [role="button"], a');
  for (const b of all) {
    const parts = [
      (b.innerText || ''),
      (b.getAttribute('aria-label') || ''),
      (b.getAttribute('title') || ''),
    ]
      .join(' ')
      .toLowerCase();
    if (parts.includes('reset') || parts.includes('restart')) {
      b.click();
      return 'button';
    }
  }
  return '';
}
"""


def _slots_to_mask(slots: list) -> int:
    m = ALL_STATS_MASK
    for i, v in enumerate(slots):
        if v is not None:
            m &= ~(1 << i)
    return m


def _picks_locked(slots: list) -> int:
    return sum(1 for v in slots if v is not None)


def _randomize_reroll(
    page: Any,
    *,
    mode: str,
    hold_min_ms: int,
    hold_max_ms: int,
    gap_min_ms: int,
    gap_max_ms: int,
) -> bool:
    """Return True if we invoked a reroll (caller should clear stability)."""
    mode = (mode or "toggle").lower()
    if mode == "toggle":
        ok = page.evaluate(RANDOMIZE_CLICK_REROLL_JS)
        if not ok:
            return False
        page.wait_for_timeout(random.randint(gap_min_ms, gap_max_ms))
        page.evaluate(RANDOMIZE_CLICK_REROLL_JS)
        return True

    if mode == "hold":
        ok = page.evaluate(RANDOMIZE_POINTER_DOWN_JS)
        if not ok:
            return False
        page.wait_for_timeout(random.randint(hold_min_ms, hold_max_ms))
        page.evaluate(RANDOMIZE_POINTER_UP_JS)
        return True

    return False


def _full_reset(page: Any) -> None:
    try:
        page.keyboard.press("r")
    except Exception:
        pass
    page.wait_for_timeout(120)
    page.evaluate(RESET_PAGE_JS)
    page.wait_for_timeout(200)
    try:
        page.evaluate("() => { window.__statleRerollEl = null; }")
    except Exception:
        pass


def _run_browser_worker(
    worker_id: int,
    target: int,
    headless: bool,
    randomize: bool,
    randomize_mode: str,
    rh_min: int,
    rh_max: int,
    rg_min: int,
    rg_max: int,
    prune_after_locks: int,
    prune_if_total_under: int,
    out: mp.Queue,
    stop: mp.Event,
) -> None:
    from playwright.sync_api import sync_playwright

    pokedex = load_pokemon()
    pid_to_mon = {p.id: p for p in pokedex}
    solver = Solver(pokedex)
    solver.value(ALL_STATS_MASK)

    prune_running = prune_after_locks > 0 and prune_if_total_under > 0

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=headless)
            ctx = browser.new_context(viewport={"width": 1280, "height": 900})
            page = ctx.new_page()
            page.goto(STATLE_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(2500)
            for _ in range(12):
                page.evaluate(CLICK_MENU_HINT_JS)
                page.wait_for_timeout(400)

            deadline = time.monotonic() + 7200.0
            games = 0
            stable_snap: tuple[Any, ...] | None = None
            stable_count = 0
            prev_picks = -1

            while not stop.is_set() and time.monotonic() < deadline:
                state: dict[str, Any] = page.evaluate(EXTRACT_FULL_STATE_JS)
                slots = state.get("slots") or []
                if len(slots) != 6:
                    page.evaluate(CLICK_MENU_HINT_JS)
                    page.wait_for_timeout(250)
                    stable_snap, stable_count = None, 0
                    prev_picks = -1
                    continue

                picks = _picks_locked(slots)
                mask = _slots_to_mask(slots)
                total = state.get("total")
                pid = state.get("pokemon_id")
                page_total = int(total) if total is not None else 0

                if picks == 6:
                    stable_snap, stable_count = None, 0
                    if prev_picks != 6:
                        games += 1
                    prev_picks = 6
                    if total is not None and int(total) > target:
                        out.put(
                            {
                                "worker": worker_id,
                                "score": int(total),
                                "games": games,
                                "headless": headless,
                            }
                        )
                        stop.set()
                        return
                    _full_reset(page)
                    page.wait_for_timeout(500)
                    continue

                prev_picks = picks

                if pid is None:
                    page.evaluate(CLICK_MENU_HINT_JS)
                    page.wait_for_timeout(250)
                    stable_snap, stable_count = None, 0
                    continue

                if mask == 0 and picks < 6:
                    page.wait_for_timeout(200)
                    stable_snap, stable_count = None, 0
                    continue

                mon = pid_to_mon.get(int(pid))
                if mon is None:
                    page.wait_for_timeout(200)
                    continue

                snap = (int(pid), int(mask), int(picks))
                if snap == stable_snap:
                    stable_count += 1
                else:
                    stable_snap = snap
                    stable_count = 1

                if stable_count < 4:
                    page.wait_for_timeout(80)
                    continue

                if prune_running and picks >= prune_after_locks:
                    if page_total < prune_if_total_under:
                        _full_reset(page)
                        stable_snap, stable_count = None, 0
                        prev_picks = -1
                        page.wait_for_timeout(450)
                        continue

                if randomize:
                    if _randomize_reroll(
                        page,
                        mode=randomize_mode,
                        hold_min_ms=rh_min,
                        hold_max_ms=rh_max,
                        gap_min_ms=rg_min,
                        gap_max_ms=rg_max,
                    ):
                        stable_snap, stable_count = None, 0
                        page.wait_for_timeout(380)
                        continue

                _pick, _best_val, _breakdown = solver.recommend(mon, mask)

                si = stat_index(_pick)
                click = page.evaluate(CLICK_STAT_INDEX_JS, si)
                stable_snap, stable_count = None, 0
                if not click.get("ok"):
                    page.wait_for_timeout(150)
                    continue

                page.wait_for_timeout(400)

            if not stop.is_set():
                out.put({"worker": worker_id, "error": "timeout (no score beat target in 2h)", "games": games})
    except Exception as e:
        if not stop.is_set():
            out.put({"worker": worker_id, "error": str(e)})


def main() -> None:
    parser = argparse.ArgumentParser(
        description="AFK statle.fun: reroll (toggle or hold), optimal picks, optional running-total prune."
    )
    parser.add_argument("--target", type=int, default=800, help="Stop when a finished run has TOTAL > this.")
    parser.add_argument("--workers", type=int, default=2, help="Parallel Chromium windows.")
    parser.add_argument("--headless", action="store_true", help="Try headless (often blocked).")
    parser.add_argument("--no-randomize", action="store_true", help="Skip reroll before each pick.")
    parser.add_argument(
        "--randomize-mode",
        choices=("toggle", "hold"),
        default="toggle",
        help="toggle=click then click after gap (default, for click-to-stop UIs). hold=pointerdown hold pointerup.",
    )
    parser.add_argument(
        "--random-hold-ms-min",
        type=int,
        default=120,
        help="With --randomize-mode hold: min press duration.",
    )
    parser.add_argument(
        "--random-hold-ms-max",
        type=int,
        default=520,
        help="With --randomize-mode hold: max press duration.",
    )
    parser.add_argument(
        "--random-gap-ms-min",
        type=int,
        default=180,
        help="With --randomize-mode toggle: min ms between start click and stop click.",
    )
    parser.add_argument(
        "--random-gap-ms-max",
        type=int,
        default=750,
        help="With --randomize-mode toggle: max ms between clicks.",
    )
    parser.add_argument(
        "--prune-after-locks",
        type=int,
        default=0,
        help="If >0 with --prune-if-total-under: reset when this many stats are locked AND running total on page is still low.",
    )
    parser.add_argument(
        "--prune-if-total-under",
        type=int,
        default=0,
        help="Reset if picks >= prune-after-locks and page TOTAL is strictly below this. 0 disables.",
    )
    args = parser.parse_args()

    if args.workers < 1:
        print("workers must be >= 1", file=sys.stderr)
        sys.exit(2)
    if args.random_hold_ms_min > args.random_hold_ms_max:
        print("random-hold-ms-min must be <= random-hold-ms-max", file=sys.stderr)
        sys.exit(2)
    if args.random_gap_ms_min > args.random_gap_ms_max:
        print("random-gap-ms-min must be <= random-gap-ms-max", file=sys.stderr)
        sys.exit(2)
    if (args.prune_after_locks > 0) ^ (args.prune_if_total_under > 0):
        print("Set both --prune-after-locks and --prune-if-total-under, or neither (off).", file=sys.stderr)
        sys.exit(2)
    if args.prune_after_locks > 5:
        print("--prune-after-locks must be <= 5", file=sys.stderr)
        sys.exit(2)

    randomize = not args.no_randomize
    prune_desc = "off"
    if args.prune_after_locks > 0:
        prune_desc = f"after {args.prune_after_locks} locks if TOTAL < {args.prune_if_total_under}"

    print(
        f"AFK mode: {args.workers} browser(s) → {STATLE_URL}\n"
        f"Target TOTAL > {args.target}. "
        f"Randomize={'on' if randomize else 'off'} "
        f"({args.randomize_mode}, "
        f"{'gap ' + str(args.random_gap_ms_min) + '-' + str(args.random_gap_ms_max) + ' ms' if args.randomize_mode == 'toggle' else 'hold ' + str(args.random_hold_ms_min) + '-' + str(args.random_hold_ms_max) + ' ms'}).\n"
        f"Running-total prune: {prune_desc}.\n"
    )

    ctx = mp.get_context("spawn")
    out: mp.Queue = ctx.Queue()
    stop: mp.Event = ctx.Event()
    procs = [
        ctx.Process(
            target=_run_browser_worker,
            args=(
                wid,
                args.target,
                args.headless,
                randomize,
                args.randomize_mode,
                args.random_hold_ms_min,
                args.random_hold_ms_max,
                args.random_gap_ms_min,
                args.random_gap_ms_max,
                args.prune_after_locks,
                args.prune_if_total_under,
                out,
                stop,
            ),
        )
        for wid in range(args.workers)
    ]
    for p in procs:
        p.start()

    try:
        result: dict[str, Any] = out.get(timeout=7300)
    except queue.Empty:
        stop.set()
        for p in procs:
            p.join(timeout=5)
        print("No worker reported a winning run before queue timeout.", file=sys.stderr)
        sys.exit(1)

    stop.set()
    for p in procs:
        p.join(timeout=8)

    while True:
        try:
            out.get_nowait()
        except queue.Empty:
            break

    if "error" in result and "score" not in result:
        print(f"Ended with error: {result}", file=sys.stderr)
        sys.exit(1)

    print(f"\nWorker {result['worker']} finished a run with TOTAL {result['score']} > {args.target}.")
    print(f"(Completed {result.get('games', '?')} full runs in that browser.)\n")


if __name__ == "__main__":
    main()
