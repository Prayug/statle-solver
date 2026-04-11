"""Read game state directly from the statle.fun DOM.

We track **which stats are already used** two ways and merge them:

1. **Progress row** — numbers vs ``-`` before ``TOTAL:`` (same as before).
2. **Stat tiles** — the six clickable controls: ``disabled``, ``aria-*``,
   ``pointer-events``, opacity, and common "dimmed" classes.

Those agree most of the time; when the row is ambiguous, button state still
updates the mask.  ``-1`` in a slot means "locked on the page but value not
read yet" (still clears that stat from the solver mask).

**Substring trap:** a plain ``ATK:\\s*`` pattern matches the ``ATK`` inside
``SP.ATK``, which mis-assigns e.g. 154 to Attack.  We strip Sp. Atk / Sp. Def
segments first, then parse HP / ATK / DEF / Speed.
"""

EXTRACT_FULL_STATE_JS = r"""
() => {
  const LOCKED_SENTINEL = -1;

  const norm = (s) =>
    (s || '')
      .replace(/\u00a0/g, ' ')
      .replace(/[\u2010-\u2015\u2212\ufe58\ufe63\uff0d]/g, '-')
      .replace(/\s+/g, ' ')
      .trim();

  const parseTotal = (t) => {
    const tm = norm(t).match(/TOTAL:\s*(\d+)/i);
    return tm ? parseInt(tm[1], 10) : null;
  };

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

  const scanStatControls = (card) => {
    const used = [false, false, false, false, false, false];
    const seen = [false, false, false, false, false, false];
    const nodes = [
      ...card.querySelectorAll('button, [role="button"], a[href], div[role="button"]'),
    ];
    const scored = [];
    for (const el of nodes) {
      const txt = norm(el.innerText || '');
      if (txt.length < 2 || txt.length > 80) continue;
      const idx = labelToStatIndex(txt);
      if (idx < 0) continue;
      const r = el.getBoundingClientRect();
      if (r.width < 8 || r.height < 8) continue;
      scored.push({ idx, el, area: r.width * r.height, y: r.top, x: r.left });
    }
    scored.sort((a, b) => a.area - b.area);
    const picked = new Map();
    for (const row of scored) {
      if (picked.has(row.idx)) continue;
      picked.set(row.idx, row);
    }
    let hits = 0;
    for (const [, row] of picked) {
      seen[row.idx] = true;
      used[row.idx] = controlLooksUsed(row.el);
      hits++;
    }
    return { used, seen, nHits: hits };
  };

  const takeLastMatch = (re, text) => {
    let m;
    let last = null;
    re.lastIndex = 0;
    while ((m = re.exec(text)) !== null) last = m;
    return last;
  };

  const parseSlotVariants = (patterns, text) => {
    let best = null;
    let bestIndex = -1;
    for (const raw of patterns) {
      const label = raw.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      const re = new RegExp(label + '\\s*:\\s*(-|\\d+)', 'gi');
      let m;
      while ((m = re.exec(text)) !== null) {
        if (m.index >= bestIndex) {
          bestIndex = m.index;
          best = m;
        }
      }
    }
    if (!best) return null;
    if (best[1] === '-') return null;
    return parseInt(best[1], 10);
  };

  /**
   * Parse the six progress-row values without letting ATK match inside SP.ATK
   * or DEF inside SP.DEF (classic mis-map: 154 → Attack instead of Sp. Atk).
   */
  const parseProgressSlots = (scan) => {
    const slots = [null, null, null, null, null, null];
    let work = scan;

    const stripSpAtk = () => {
      const pats = [
        /SP\.\s*ATK\s*:\s*(-|\d+)/gi,
        /SP\s+ATK\s*:\s*(-|\d+)/gi,
        /Sp\.\s*Atk\s*:\s*(-|\d+)/gi,
      ];
      let bestM = null;
      for (const p of pats) {
        const m = takeLastMatch(p, scan);
        if (m && (!bestM || m.index >= bestM.index)) bestM = m;
      }
      if (bestM) slots[3] = bestM[1] === '-' ? null : parseInt(bestM[1], 10);
      work = work.replace(/SP\.\s*ATK\s*:\s*(-|\d+)/gi, ' ¶¶SPA¶¶ ');
      work = work.replace(/SP\s+ATK\s*:\s*(-|\d+)/gi, ' ¶¶SPA¶¶ ');
      work = work.replace(/Sp\.\s*Atk\s*:\s*(-|\d+)/gi, ' ¶¶SPA¶¶ ');
    };

    const stripSpDef = () => {
      const pats = [
        /SP\.\s*DEF\s*:\s*(-|\d+)/gi,
        /SP\s+DEF\s*:\s*(-|\d+)/gi,
        /Sp\.\s*Def\s*:\s*(-|\d+)/gi,
      ];
      let bestM = null;
      for (const p of pats) {
        const m = takeLastMatch(p, scan);
        if (m && (!bestM || m.index >= bestM.index)) bestM = m;
      }
      if (bestM) slots[4] = bestM[1] === '-' ? null : parseInt(bestM[1], 10);
      work = work.replace(/SP\.\s*DEF\s*:\s*(-|\d+)/gi, ' ¶¶SPDEF¶¶ ');
      work = work.replace(/SP\s+DEF\s*:\s*(-|\d+)/gi, ' ¶¶SPDEF¶¶ ');
      work = work.replace(/Sp\.\s*Def\s*:\s*(-|\d+)/gi, ' ¶¶SPDEF¶¶ ');
    };

    stripSpAtk();
    stripSpDef();

    slots[0] = parseSlotVariants(['HP'], work);
    slots[1] = parseSlotVariants(['ATK', 'ATTACK'], work);
    slots[2] = parseSlotVariants(['DEF', 'DEFENSE'], work);
    slots[5] = parseSlotVariants(['SPD', 'SPE', 'SPEED'], work);
    return slots;
  };

  const pickScan = (panelRaw) => {
    const nt = norm(panelRaw);
    const totalIdx = nt.search(/TOTAL\s*:/i);
    if (totalIdx < 0) return { scan: nt, total: null };

    const total = parseTotal(nt.slice(totalIdx));
    const beforeNorm = nt.slice(0, totalIdx);
    const tailWindow = beforeNorm.slice(Math.max(0, beforeNorm.length - 2400));

    const rawLines = (panelRaw || '')
      .split(/\r?\n/)
      .map((x) => norm(x))
      .filter(Boolean);
    let lineBlock = tailWindow;
    const idxTotalLine = rawLines.findIndex((ln) => /TOTAL\s*:/i.test(ln));
    if (idxTotalLine >= 0) {
      const from = Math.max(0, idxTotalLine - 8);
      const beforeTotalLines = rawLines.slice(from, idxTotalLine);
      const totalLine = rawLines[idxTotalLine];
      const head = totalLine.replace(/\s*TOTAL\s*:\s*\d+\s*$/i, '').trim();
      const parts = [...beforeTotalLines];
      if (head && /:\s*(-|\d+)/i.test(head)) parts.push(head);
      lineBlock = norm(parts.join(' '));
    }

    const dashHints = (s) => (/:\s*-\s/i.test(s) ? 1 : 0);
    const numHints = (s) => (s.match(/:\s*\d+/gi) || []).length;
    const scorePickLikeness = (s) => {
      const d = dashHints(s);
      const n = numHints(s);
      return d * 20 + (n <= 6 ? n : 0);
    };

    const variants = [
      { scan: lineBlock, w: 3 + scorePickLikeness(lineBlock) },
      { scan: tailWindow, w: 2 + scorePickLikeness(tailWindow) },
      { scan: beforeNorm.slice(Math.max(0, beforeNorm.length - 900)), w: 1 },
    ];
    variants.sort((a, b) => b.w - a.w);
    return { scan: variants[0].scan, total };
  };

  const mergeTextAndButtons = (textSlots, btnUsed, btnSeen, textPicks) => {
    const merged = [null, null, null, null, null, null];
    const usedCount = btnUsed.filter(Boolean).length;
    const seenCount = btnSeen.filter(Boolean).length;
    let trustButtons =
      seenCount >= 4 &&
      !(
        usedCount >= 6 &&
        textPicks === 0 &&
        btnUsed.every(Boolean)
      );

    for (let i = 0; i < 6; i++) {
      if (textSlots[i] !== null && textSlots[i] !== undefined) merged[i] = textSlots[i];
      else if (trustButtons && btnSeen[i] && btnUsed[i]) merged[i] = LOCKED_SENTINEL;
      else merged[i] = null;
    }
    return { slots: merged, trust_buttons: trustButtons };
  };

  const imgs = [...document.querySelectorAll('img')];
  const candidates = [];
  for (const img of imgs) {
    const src = img.currentSrc || img.src || '';
    const key = '/pokemon/';
    const j = src.indexOf(key);
    if (j === -1) continue;
    const rest = src.slice(j + key.length);
    const mId = rest.match(/^(\d+)/);
    if (!mId) continue;
    const pid = parseInt(mId[1], 10);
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
    candidates.push({ img, pid, src, area, panelRaw, card });
  }

  candidates.sort((a, b) => b.area - a.area);

  let pokemonId = null;
  let imgSrc = '';
  let slots = [null, null, null, null, null, null];
  let total = null;
  let picksLocked = 0;
  let debug_scan_source = '';
  let trustButtons = false;
  let buttonHits = 0;

  for (const c of candidates) {
    const { scan: scan0, total: tot0 } = pickScan(c.panelRaw);
    if (tot0 === null) continue;

    const trySlots = parseProgressSlots(scan0);
    const textPicks = trySlots.filter((v) => v !== null).length;
    if (textPicks > 6) continue;

    const { used: btnUsed, seen: btnSeen, nHits } = scanStatControls(c.card);
    const merged = mergeTextAndButtons(trySlots, btnUsed, btnSeen, textPicks);
    const mergedSlots = merged.slots;
    picksLocked = mergedSlots.filter((v) => v !== null).length;
    if (picksLocked > 6) continue;

    pokemonId = c.pid;
    imgSrc = c.src;
    total = tot0;
    slots = mergedSlots;
    trustButtons = merged.trustButtons;
    buttonHits = nHits;
    debug_scan_source = scan0.slice(0, 120);
    break;
  }

  return {
    pokemon_id: pokemonId,
    img_src: imgSrc,
    slots,
    total,
    picks_locked: picksLocked,
    trust_buttons: trustButtons,
    button_hits: buttonHits,
    debug_scan: debug_scan_source,
  };
}
"""

EXTRACT_POKEMON_ID_JS = """
() => {
  const imgs = document.querySelectorAll('img');
  for (const img of imgs) {
    const src = img.currentSrc || img.src || '';
    const key = '/pokemon/';
    const j = src.indexOf(key);
    if (j === -1) continue;
    const rest = src.slice(j + key.length);
    const m = rest.match(/^(\\d+)/);
    if (m) return parseInt(m[1], 10);
  }
  return null;
}
"""

STATLE_URL = "https://statle.fun"
