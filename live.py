"""Live solver for statle.fun.

**Recommended (default): browser mode** — reads the exact Pokémon **numeric id**
from the page: ``<img src="/storage/pokemon/{id}/default.png">``. Same ids as
PokeAPI / our ``pokemon_stats.json``. No fuzzy vision, no OCR.

    python live.py                          # opens Chromium to statle.fun
    python live.py --cdp http://127.0.0.1:9222   # attach to your Chrome (*)

(*) Launch Chrome first with remote debugging:
    /Applications/Google\\ Chrome.app/Contents/MacOS/Google\\ Chrome \\
        --remote-debugging-port=9222

**Legacy: screen mode** — mss capture + perceptual hashing (fragile):

    python live.py --screen --setup       # one-time region
    python live.py --screen
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from queue import Empty, Queue
from typing import Any, Optional

import numpy as np
from PIL import Image

from data import STAT_KEYS, STAT_LABELS, load_pokemon
from solver import ALL_STATS_MASK, Solver, keys_of, stat_index
from statle_dom import EXTRACT_FULL_STATE_JS, STATLE_URL

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "live_config.json")

POLL_INTERVAL_S = 0.10
STABLE_TIME_S = 0.40
MOTION_THRESHOLD = 6.0
SIG_SIZE = 32

# ───────────────────────── optional vision (screen mode only) ────────────────

def _load_sprites():
    from sprites import build_or_load
    return build_or_load()


def _identify_image(img: Image.Image, entries):
    from vision import identify_image
    return identify_image(img, entries)


# ───────────────────────── Retina-aware coordinates ──────────────────────────

def physical_screen_size() -> tuple[int, int]:
    import mss
    with mss.mss() as sct:
        mon = sct.monitors[1]
        return mon["width"], mon["height"]


def logical_screen_size() -> tuple[int, int]:
    root = tk.Tk()
    root.withdraw()
    w, h = root.winfo_screenwidth(), root.winfo_screenheight()
    root.destroy()
    return w, h


def retina_scale() -> tuple[float, float]:
    pw, ph = physical_screen_size()
    lw, lh = logical_screen_size()
    return pw / lw, ph / lh


# ───────────────────────── Region selector (screen setup) ───────────────────

class RegionSelector:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("statle.fun region selector")
        self.root.attributes("-fullscreen", True)
        self.root.attributes("-alpha", 0.30)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="black")

        self.canvas = tk.Canvas(self.root, bg="black", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)

        sw = self.root.winfo_screenwidth()
        self.canvas.create_text(
            sw // 2, 50,
            text="Drag a box around the Pokémon image  ·  Esc to cancel",
            fill="white",
            font=("Helvetica", 22, "bold"),
        )

        self._start: Optional[tuple[int, int]] = None
        self._rect_id: Optional[int] = None
        self._bbox_logical: Optional[tuple[int, int, int, int]] = None

        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.root.bind("<Escape>", lambda _e: self.root.destroy())

    def _on_press(self, e: tk.Event) -> None:
        self._start = (e.x, e.y)
        if self._rect_id is not None:
            self.canvas.delete(self._rect_id)
        self._rect_id = self.canvas.create_rectangle(
            e.x, e.y, e.x, e.y, outline="#ff3030", width=3
        )

    def _on_drag(self, e: tk.Event) -> None:
        if self._rect_id is None or self._start is None:
            return
        x0, y0 = self._start
        self.canvas.coords(self._rect_id, x0, y0, e.x, e.y)

    def _on_release(self, e: tk.Event) -> None:
        if self._start is None:
            return
        x0, y0 = self._start
        x1, y1 = e.x, e.y
        self._bbox_logical = (
            min(x0, x1),
            min(y0, y1),
            max(x0, x1),
            max(y0, y1),
        )
        self.root.destroy()

    def select(self) -> Optional[tuple[int, int, int, int]]:
        self.root.mainloop()
        if self._bbox_logical is None:
            return None
        sx, sy = retina_scale()
        l, t, r, b = self._bbox_logical
        return (int(l * sx), int(t * sy), int(r * sx), int(b * sy))


def setup_screen_region() -> None:
    print("Opening region selector. Drag a box around the Pokémon image area.")
    bbox = RegionSelector().select()
    if bbox is None:
        print("Setup cancelled.")
        return
    if (bbox[2] - bbox[0]) < 30 or (bbox[3] - bbox[1]) < 30:
        print(f"Selected region too small ({bbox}). Re-run --setup.")
        return
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
    cfg["bbox"] = list(bbox)
    cfg["mode"] = "screen"
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)
    print(f"Saved bbox → {CONFIG_PATH}")


# ──────────────────────────────── Live player ────────────────────────────────

BG = "#1a1a1a"
FG = "#e0e0e0"
ACCENT = "#ffaa33"
DIM = "#888888"
BAD = "#dd7f7f"


class LivePlayer:
    def __init__(
        self,
        pokedex: list,
        solver: Solver,
        *,
        mode: str,
        bbox: Optional[tuple[int, ...]] = None,
        sprite_entries: Optional[list] = None,
        cdp_url: Optional[str] = None,
    ) -> None:
        self.mode = mode
        self.bbox = tuple(int(x) for x in bbox) if bbox else None
        self.pokedex = pokedex
        self.sprite_entries = sprite_entries or []
        self.solver = solver
        self.pid_to_pokemon = {p.id: p for p in pokedex}
        self.cdp_url = cdp_url

        self.mask = ALL_STATS_MASK
        self.history: list[tuple[str, str, int]] = []
        self.total = 0
        self.last_committed_pid: Optional[int] = None
        self.current_recommendation: Optional[tuple] = None
        self.last_status = "Starting..."
        self.last_meta: Optional[str] = None  # e.g. vision distance or "dom id"

        # DOM sync (browser): mask & total mirror the real page
        self._prev_dom_picks = 0
        self._picks_when_recommended = -1
        self._last_slots: list[Optional[int]] = [None] * 6
        self._last_seen_page_total: Optional[int] = None
        self._last_dom_trust = False
        self._last_button_hits = 0

        self.event_queue: Queue = Queue()
        self.stop_event = threading.Event()

        # Playwright handles (browser mode, main thread only)
        self._pw: Any = None
        self._browser: Any = None
        self._page: Any = None

        # Browser state-machine
        self._b_sample_pid: Optional[int] = None
        self._b_stable_since: Optional[float] = None
        self._b_was_fired = False

        self.root = tk.Tk()
        self.root.title("Statle Live Solver")
        self.root.attributes("-topmost", True)
        self.root.configure(bg=BG)
        self.root.geometry("440x680+30+60")
        self._build_ui()

        self.worker: Optional[threading.Thread] = None

    def _build_ui(self) -> None:
        big = tkfont.Font(family="Helvetica", size=22, weight="bold")
        med = tkfont.Font(family="Helvetica", size=14)
        mono = tkfont.Font(family="Menlo", size=11)
        small = tkfont.Font(family="Helvetica", size=11)

        pad = {"padx": 14, "pady": 4}

        self.lbl_status = tk.Label(self.root, text=self.last_status, bg=BG, fg=DIM, font=small, anchor="w")
        self.lbl_status.pack(fill="x", **pad)

        self.lbl_round = tk.Label(self.root, text="Round 1 / 6", bg=BG, fg=FG, font=med, anchor="w")
        self.lbl_round.pack(fill="x", **pad)

        self.lbl_mon = tk.Label(self.root, text="—", bg=BG, fg=FG, font=med, anchor="w")
        self.lbl_mon.pack(fill="x", **pad)

        self.lbl_pick = tk.Label(self.root, text="PICK: —", bg=BG, fg=ACCENT, font=big, anchor="w")
        self.lbl_pick.pack(fill="x", **pad)

        self.stat_rows: dict[str, tk.Label] = {}
        for k in STAT_KEYS:
            row = tk.Label(self.root, text=f"  {STAT_LABELS[k]:<8} —", bg=BG, fg=DIM, font=mono, anchor="w")
            row.pack(fill="x", padx=20, pady=1)
            self.stat_rows[k] = row

        self.lbl_remaining = tk.Label(self.root, text="Remaining: HP, Atk, Def, SpA, SpD, Spe", bg=BG, fg=DIM, font=small, anchor="w")
        self.lbl_remaining.pack(fill="x", **pad)

        self.lbl_total = tk.Label(self.root, text="TOTAL: 0", bg=BG, fg=FG, font=med, anchor="w")
        self.lbl_total.pack(fill="x", **pad)

        tk.Label(self.root, text="History", bg=BG, fg=DIM, font=small, anchor="w").pack(fill="x", padx=14, pady=(6, 0))
        self.history_box = tk.Text(self.root, height=8, bg="#101010", fg=FG, font=mono, relief="flat", borderwidth=0)
        self.history_box.pack(fill="x", padx=14, pady=4)
        self.history_box.configure(state="disabled")

        tk.Label(self.root, text="Shortcuts: R reset · U undo (screen only) · Q quit — click this panel first", bg=BG, fg=DIM, font=small, anchor="w").pack(fill="x", padx=14, pady=(0, 2))

        btn_frame = tk.Frame(self.root, bg=BG)
        btn_frame.pack(fill="x", padx=14, pady=8)

        tk.Button(btn_frame, text="Reset", command=lambda: self._btn_reset(), bg="#333333", fg=FG, relief="flat").pack(side="left", padx=4)
        tk.Button(btn_frame, text="Undo last", command=lambda: self._btn_undo(), bg="#333333", fg=FG, relief="flat").pack(side="left", padx=4)
        tk.Button(btn_frame, text="Quit", command=lambda: self._btn_quit(), bg="#333333", fg=FG, relief="flat").pack(side="right", padx=4)

        self.root.bind("<KeyPress-r>", lambda e: self._btn_reset())
        self.root.bind("<KeyPress-R>", lambda e: self._btn_reset())
        self.root.bind("<KeyPress-q>", lambda e: self._btn_quit())
        self.root.bind("<KeyPress-Q>", lambda e: self._btn_quit())

        self.root.protocol("WM_DELETE_WINDOW", self._btn_quit)

    def _update_ui_full(self) -> None:
        self.lbl_status.config(text=self.last_status, fg=DIM)
        remaining_n = bin(self.mask).count("1")
        picks_done = 6 - remaining_n
        stage_line = f"Stage: {picks_done}/6 picks on page  ·  {remaining_n} stat(s) still free"
        if self.mode != "browser":
            stage_line = f"Stage: {picks_done}/6  ·  {remaining_n} stat(s) left (screen mode)"
        self.lbl_round.config(text=stage_line)
        if self.mode == "browser":
            self.lbl_total.config(text=f"TOTAL (from page): {self.total}")
        else:
            self.lbl_total.config(text=f"TOTAL (local): {self.total}")
        self.lbl_remaining.config(
            text="Remaining: " + ", ".join(STAT_LABELS[k] for k in keys_of(self.mask)) if self.mask else "Round complete on page — waiting for next game."
        )

        rec = self.current_recommendation
        if rec:
            mon, pick, exp, breakdown = rec
            label = f"#{mon.id}  {mon.name}"
            meta_bits = []
            if self.last_meta:
                meta_bits.append(self.last_meta)
            if self.mode == "browser" and self._last_button_hits:
                meta_bits.append(
                    f"page: {'row+tiles' if self._last_dom_trust else 'row'} ({self._last_button_hits})"
                )
            if meta_bits:
                label += "   (" + " · ".join(meta_bits) + ")"
            self.lbl_mon.config(text=label)
            self.lbl_pick.config(text=f"PICK: {STAT_LABELS[pick]}  →  {mon.stat(pick)}")
            for k in STAT_KEYS:
                if k not in breakdown:
                    self.stat_rows[k].config(
                        text=f"  {STAT_LABELS[k]:<8} (already used)",
                        fg=DIM, bg=BG,
                    )
                    continue
                cur = mon.stat(k)
                fut = breakdown[k] - cur
                marker = "→" if k == pick else " "
                txt = f"{marker} {STAT_LABELS[k]:<8} now={cur:>3}  + E[fut]={fut:6.1f}  = {breakdown[k]:6.1f}"
                self.stat_rows[k].config(text=txt, fg=ACCENT if k == pick else FG, bg=BG)
        else:
            self.lbl_mon.config(text="—")
            self.lbl_pick.config(text="PICK: —")
            for k in STAT_KEYS:
                self.stat_rows[k].config(text=f"  {STAT_LABELS[k]:<8} —", fg=DIM)

        self.history_box.configure(state="normal")
        self.history_box.delete("1.0", "end")
        if self.mode == "browser":
            src = "row + stat tiles" if self._last_dom_trust else "progress row only"
            self.history_box.insert(
                "end",
                f"— Locked on statle.fun ({src}, {self._last_button_hits} controls) —\n",
            )
            for i, k in enumerate(STAT_KEYS):
                v = self._last_slots[i] if i < len(self._last_slots) else None
                label = STAT_LABELS[k]
                if v is None:
                    disp = "—"
                elif v == -1:
                    disp = "(picked)"
                else:
                    disp = str(v)
                self.history_box.insert("end", f"  {label:<8}  {disp}\n")
        else:
            for i, (name, k, v) in enumerate(self.history, 1):
                self.history_box.insert("end", f"{i}. {STAT_LABELS[k]:<8} {v:>3}  ←  {name}\n")
        self.history_box.configure(state="disabled")

    def _btn_reset(self) -> None:
        self.root.after(0, self._do_reset)

    def _btn_undo(self) -> None:
        self.root.after(0, self._do_undo)

    def _btn_quit(self) -> None:
        self.root.after(0, self._do_quit)

    def _do_reset(self) -> None:
        if self.mode == "browser" and self._page:
            try:
                self._page.evaluate(
                    """
                    () => {
                      const all = document.querySelectorAll('button, [role="button"]');
                      for (const b of all) {
                        const parts = [
                          (b.innerText || ''),
                          (b.getAttribute('aria-label') || ''),
                          (b.getAttribute('title') || ''),
                        ].join(' ').toLowerCase();
                        if (parts.includes('reset') || parts.includes('restart')) {
                          b.click();
                          return true;
                        }
                      }
                      return false;
                    }
                    """
                )
            except Exception:
                pass
        self._clear_solver_ui_flags()

    def _do_undo(self) -> None:
        if self.mode != "screen":
            self.last_status = "Browser mode: change picks on statle.fun — this panel syncs from the page."
            self._update_ui_full()
            return
        self.undo_screen()

    def _do_quit(self) -> None:
        self.stop_event.set()
        if self._pw is not None:
            try:
                self._browser.close()
                self._pw.stop()
            except Exception:
                pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _clear_solver_ui_flags(self) -> None:
        """Clear local recommendation/stability flags; mask/total come from DOM on next tick."""
        self._b_was_fired = False
        self._b_sample_pid = None
        self._b_stable_since = None
        self._picks_when_recommended = -1
        self.current_recommendation = None
        self.last_committed_pid = None
        self._last_seen_page_total = None
        self.history.clear()
        self._update_ui_full()

    def reset(self) -> None:
        self._btn_reset()

    def _sync_from_dom(self, state: dict) -> None:
        slots: list = state.get("slots") or []
        if len(slots) != 6:
            return

        self._last_dom_trust = bool(state.get("trust_buttons"))
        self._last_button_hits = int(state.get("button_hits") or 0)

        total = state.get("total")
        if total is not None:
            prev_t = self._last_seen_page_total
            if (
                self._picks_when_recommended >= 0
                and prev_t is not None
                and int(total) > int(prev_t)
            ):
                self._b_was_fired = False
                self._b_sample_pid = None
                self._b_stable_since = None
            if prev_t is not None and total is not None and int(total) < int(prev_t):
                self._b_was_fired = False
                self._b_sample_pid = None
                self._b_stable_since = None
                self._picks_when_recommended = -1
            self._last_seen_page_total = int(total)

        picks = sum(1 for v in slots if v is not None)

        new_mask = ALL_STATS_MASK
        for i, v in enumerate(slots):
            if v is not None:
                new_mask &= ~(1 << i)

        if self.current_recommendation is not None:
            _, _, _, breakdown = self.current_recommendation
            if set(keys_of(new_mask)) != set(breakdown.keys()):
                self.current_recommendation = None
                self._b_was_fired = False

        if picks < self._prev_dom_picks:
            self._b_was_fired = False
            self._b_sample_pid = None
            self._b_stable_since = None
            self.current_recommendation = None

        if (
            self._picks_when_recommended >= 0
            and picks > self._picks_when_recommended
        ):
            self._b_was_fired = False
            self._b_sample_pid = None
            self._b_stable_since = None

        if picks == 0:
            self._picks_when_recommended = -1

        self._prev_dom_picks = picks
        self.mask = new_mask
        self.total = int(total) if total is not None else self.total
        norm_slots: list[Optional[int]] = []
        for x in slots:
            if x is None:
                norm_slots.append(None)
            else:
                norm_slots.append(int(x))
        self._last_slots = norm_slots

    def undo_screen(self) -> None:
        if not self.history:
            return
        name, k, v = self.history.pop()
        self.total -= v
        self.mask |= 1 << stat_index(k)
        self.last_committed_pid = None
        self._b_was_fired = False
        self.last_status = f"Undid {STAT_LABELS[k]}={v} ({name})."
        self._update_ui_full()

    def undo(self) -> None:
        self._btn_undo()

    def quit(self) -> None:
        self._btn_quit()

    # ─────────── browser (Playwright on Tk main thread) ───────────

    def _connect_playwright(self) -> None:
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        if self.cdp_url:
            self._browser = self._pw.chromium.connect_over_cdp(self.cdp_url)
            self._page = self._find_statle_page()
            self.last_status = (
                "Connected via CDP — switch to statle.fun tab if needed"
                if self._page
                else f"Connected — open {STATLE_URL} in that Chrome window"
            )
        else:
            self._browser = self._pw.chromium.launch(headless=False)
            ctx = self._browser.new_context()
            self._page = ctx.new_page()
            self._page.goto(STATLE_URL, wait_until="domcontentloaded")
            self.last_status = f"Opened {STATLE_URL} — play Endless mode here"

    def _find_statle_page(self) -> Any:
        assert self._browser is not None
        for ctx in self._browser.contexts:
            for page in ctx.pages:
                try:
                    if "statle.fun" in (page.url or ""):
                        return page
                except Exception:
                    continue
        return None

    def _browser_tick(self) -> None:
        if self.stop_event.is_set():
            return
        try:
            if self.cdp_url and (self._page is None or "statle.fun" not in (self._page.url or "")):
                self._page = self._find_statle_page()

            if self._page is None:
                self.last_status = f"Open {STATLE_URL} in Chrome (CDP mode)"
                self.lbl_status.config(text=self.last_status)
                self.root.after(300, self._browser_tick)
                return

            state = self._page.evaluate(EXTRACT_FULL_STATE_JS)
            self._sync_from_dom(state)
            pid = state.get("pokemon_id")
        except Exception as e:
            self.last_status = f"browser: {e}"
            self.lbl_status.config(text=self.last_status, fg=BAD)
            self.root.after(500, self._browser_tick)
            return

        self._update_ui_full()

        now = time.time()
        if pid is None:
            self._b_sample_pid = None
            self._b_stable_since = None
            self.lbl_status.config(text="no Pokémon img yet — start Endless on statle.fun", fg=DIM)
        elif self.mask == 0:
            self._b_sample_pid = None
            self._b_stable_since = None
            self.lbl_status.config(text="6/6 done on page — waiting for next run…", fg=DIM)
        elif self._b_sample_pid is None or pid != self._b_sample_pid:
            self._b_sample_pid = pid
            self._b_stable_since = now
            self._b_was_fired = False
            self.lbl_status.config(text=f"cycling  (id={pid})", fg=DIM)
        else:
            if self._b_stable_since is not None and (now - self._b_stable_since) >= STABLE_TIME_S:
                if not self._b_was_fired:
                    self._publish_recommendation_browser(pid, source="dom id")
            else:
                self.lbl_status.config(text=f"stabilising… id={pid}", fg=DIM)

        self.root.after(int(POLL_INTERVAL_S * 1000), self._browser_tick)

    # ─────────── screen capture thread ───────────

    def _poll_loop_screen(self) -> None:
        import mss
        prev_sig: np.ndarray | None = None
        stable_since: float | None = None
        was_stable = False
        last_motion = 0.0

        with mss.mss() as sct:
            while not self.stop_event.is_set():
                assert self.bbox is not None
                left, top, right, bottom = self.bbox
                region = {"left": left, "top": top, "width": right - left, "height": bottom - top}
                try:
                    shot = sct.grab(region)
                except Exception as e:
                    self.event_queue.put(("error", str(e)))
                    time.sleep(0.5)
                    continue
                img = Image.frombytes("RGB", shot.size, shot.rgb)
                sig = np.asarray(img.convert("L").resize((SIG_SIZE, SIG_SIZE), Image.BILINEAR), dtype=np.float32)
                now = time.time()
                if prev_sig is not None:
                    motion = float(np.abs(sig - prev_sig).mean())
                    if motion > MOTION_THRESHOLD:
                        stable_since = None
                        was_stable = False
                        if now - last_motion > 0.4:
                            self.event_queue.put(("status", f"animating  ({motion:.1f})"))
                            last_motion = now
                    else:
                        if stable_since is None:
                            stable_since = now
                            self.event_queue.put(("status", "stabilising…"))
                        elif (now - stable_since) >= STABLE_TIME_S and not was_stable:
                            was_stable = True
                            self.event_queue.put(("identify", img))
                prev_sig = sig
                time.sleep(POLL_INTERVAL_S)

    def _drain_events(self) -> None:
        try:
            while True:
                self._handle_event(self.event_queue.get_nowait())
        except Empty:
            pass
        if not self.stop_event.is_set():
            self.root.after(80, self._drain_events)

    def _handle_event(self, ev: tuple) -> None:
        kind = ev[0]
        if kind == "status":
            self.last_status = ev[1]
            self.lbl_status.config(text=self.last_status, fg=DIM)
            return
        if kind == "error":
            self.last_status = "ERROR " + ev[1]
            self.lbl_status.config(text=self.last_status, fg=BAD)
            return
        if kind == "identify":
            self._on_stable_image(ev[1])

    def _on_stable_image(self, img: Image.Image) -> None:
        t0 = time.time()
        ident = _identify_image(img, self.sprite_entries)
        ms = (time.time() - t0) * 1000
        if not ident.confident:
            self.last_meta = f"vision d={ident.distance}"
            self.last_status = f"low-confidence: {ident.entry.name} ({ms:.0f} ms)"
            self._update_ui_full()
            return
        if ident.entry.pid not in self.pid_to_pokemon:
            self.last_status = f"{ident.entry.name} not in local dex"
            self._update_ui_full()
            return
        self._commit_round_screen(ident.entry.pid, source=f"vision ({ms:.0f} ms, d={ident.distance})")

    def _publish_recommendation_browser(self, pid: int, *, source: str) -> None:
        """Show optimal pick only — mask/total stay driven by statle.fun DOM."""
        if self.mask == 0:
            self.current_recommendation = None
            return
        if pid not in self.pid_to_pokemon:
            self.last_meta = source
            self.last_status = f"id {pid} not in local dex — run data.py?"
            self._update_ui_full()
            return

        mon = self.pid_to_pokemon[pid]
        pick, exp, breakdown = self.solver.recommend(mon, self.mask)
        self.current_recommendation = (mon, pick, exp, breakdown)
        self.last_meta = source
        self._picks_when_recommended = sum(
            1 for v in (self._last_slots or []) if v is not None
        )
        self._b_was_fired = True
        self.last_committed_pid = pid
        self.last_status = f"Recommend· stage {self._prev_dom_picks + 1}/6  —  {mon.name}"
        self._update_ui_full()

    def _commit_round_screen(self, pid: int, *, source: str) -> None:
        if pid not in self.pid_to_pokemon:
            self.last_meta = source
            self.last_status = f"id {pid} not in local dex — update data.py cache?"
            self._update_ui_full()
            return

        if self.mask == 0:
            self.mask = ALL_STATS_MASK
            self.history.clear()
            self.total = 0

        mon = self.pid_to_pokemon[pid]
        pick, exp, breakdown = self.solver.recommend(mon, self.mask)
        self.current_recommendation = (mon, pick, exp, breakdown)
        self.last_meta = source

        gained = mon.stat(pick)
        self.total += gained
        self.mask ^= 1 << stat_index(pick)
        self.history.append((mon.name, pick, gained))
        self.last_committed_pid = pid

        self.last_status = f"round {len(self.history)}: {mon.name}"
        self._update_ui_full()

    def run(self) -> None:
        if self.mode == "browser":
            self._connect_playwright()
            self.lbl_status.config(text=self.last_status)
            self._update_ui_full()
            self.root.after(200, self._browser_tick)
        else:
            self.worker = threading.Thread(target=self._poll_loop_screen, daemon=True)
            self.worker.start()
            self.root.after(80, self._drain_events)
            self._update_ui_full()

        self.root.after(300, lambda: self.root.focus_force())

        self.root.mainloop()
        self.stop_event.set()


def main() -> None:
    parser = argparse.ArgumentParser(description="statle.fun live solver")
    parser.add_argument(
        "--screen",
        action="store_true",
        help="Use screen capture + vision (legacy). Default is browser DOM id.",
    )
    parser.add_argument("--setup", action="store_true", help="With --screen: save Pokémon image region.")
    parser.add_argument(
        "--cdp",
        type=str,
        default="",
        help="Playwright CDP URL, e.g. http://127.0.0.1:9222 (attach to existing Chrome).",
    )
    args = parser.parse_args()

    mode = "screen" if args.screen else "browser"
    cdp_url = args.cdp.strip() or None

    if args.setup:
        if mode != "screen":
            print("--setup only applies to --screen mode.")
            sys.exit(1)
        setup_screen_region()
        return

    bbox = None
    if mode == "screen":
        if not os.path.exists(CONFIG_PATH):
            print("No live_config.json — run:  python live.py --screen --setup")
            sys.exit(1)
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
        bbox = cfg.get("bbox")
        if not bbox:
            print("Config missing bbox — run:  python live.py --screen --setup")
            sys.exit(1)

    print("Loading Pokédex + solver...")
    pokedex = load_pokemon()
    solver = Solver(pokedex)
    solver.value(ALL_STATS_MASK)

    sprite_entries = []
    if mode == "screen":
        print("Loading vision index (sprites)...")
        sprite_entries = _load_sprites()

    if mode == "browser":
        print(
            f"Browser mode — id from /storage/pokemon/{{id}}/ URL. "
            f"E[optimal]={solver.value(ALL_STATS_MASK):.2f}"
        )
        if cdp_url:
            print(f"CDP: {cdp_url}")
    else:
        print(f"Screen mode — watching {bbox}. E[optimal]={solver.value(ALL_STATS_MASK):.2f}")

    player = LivePlayer(
        pokedex,
        solver,
        mode=mode,
        bbox=bbox,
        sprite_entries=sprite_entries or None,
        cdp_url=cdp_url,
    )
    player.run()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
