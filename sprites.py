"""Download official artwork for every Pokémon (incl. alt forms) and compute
perceptual hashes for fast visual identification.

statle.fun shows the official artwork of each Pokémon on a black background.
We mirror that by:
  1. Pulling the PNG from PokeAPI's `sprites` GitHub repo
     (`/sprites/pokemon/other/official-artwork/<id>.png`).
  2. Compositing onto a solid black background so the perceptual hash isn't
     fooled by transparency.
  3. Computing a 16×16 pHash → a 256-bit fingerprint.

Identification at runtime hashes the screenshot the same way and finds the
nearest neighbour by Hamming distance.
"""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from io import BytesIO

import imagehash
import requests
from PIL import Image

from data import Pokemon, load_pokemon

# Avoid circular import; vision imports sprites, not the other way around.
# So we re-implement minimal preprocessing here for fingerprinting.

SPRITES_DIR = os.path.join(os.path.dirname(__file__), "sprites_cache")
HASH_DB_PATH = os.path.join(os.path.dirname(__file__), "sprite_hashes.json")

OFFICIAL_ARTWORK_URL = (
    "https://raw.githubusercontent.com/PokeAPI/sprites/master/"
    "sprites/pokemon/other/official-artwork/{pid}.png"
)
HOME_URL = (
    "https://raw.githubusercontent.com/PokeAPI/sprites/master/"
    "sprites/pokemon/other/home/{pid}.png"
)
DEFAULT_URL = (
    "https://raw.githubusercontent.com/PokeAPI/sprites/master/"
    "sprites/pokemon/{pid}.png"
)

PHASH_SIZE = 16  # → 256-bit hash
NORM_CANVAS = 256  # normalised square edge length before hashing
BG_THRESH = 25  # foreground threshold for autocrop


def _composite_black(img: Image.Image) -> Image.Image:
    """Return RGB image with the original alpha-composited onto solid black."""
    img = img.convert("RGBA")
    bg = Image.new("RGBA", img.size, (0, 0, 0, 255))
    bg.alpha_composite(img)
    return bg.convert("RGB")


def _autocrop(img: Image.Image) -> Image.Image:
    """Trim a tight bounding box around all foreground pixels.

    Fully vectorised in numpy – sub-millisecond on a 256² image. We assume
    the captured screen region only contains the Pokémon (which is what
    ``live.py``'s setup gives us); for clipboard / full-screen inputs the
    'click to stop' overlay disappears once the animation freezes, so the
    only foreground left is the Pokémon itself.
    """
    import numpy as np
    rgb = _composite_black(img)
    arr = np.asarray(rgb, dtype=np.uint8)
    mask = arr.max(axis=2) > BG_THRESH
    if not mask.any():
        return rgb
    rows = np.where(mask.any(axis=1))[0]
    cols = np.where(mask.any(axis=0))[0]
    y0, y1 = int(rows[0]), int(rows[-1])
    x0, x1 = int(cols[0]), int(cols[-1])
    return rgb.crop((x0, y0, x1 + 1, y1 + 1))


def _normalise(img: Image.Image) -> Image.Image:
    """Autocrop, square-pad with black, resize to a fixed canvas.

    This is the critical step that makes pHash actually work across the
    statle.fun render and PokeAPI's official artwork: both end up with the
    same aspect ratio and the same fraction of the canvas occupied by the
    Pokémon.
    """
    cropped = _autocrop(img)
    w, h = cropped.size
    side = max(w, h)
    canvas = Image.new("RGB", (side, side), (0, 0, 0))
    canvas.paste(cropped, ((side - w) // 2, (side - h) // 2))
    return canvas.resize((NORM_CANVAS, NORM_CANVAS), Image.LANCZOS)


def fingerprint(img: Image.Image) -> tuple[imagehash.ImageHash, imagehash.ImageHash]:
    """Compute a (pHash, dHash) pair on the *normalised* image.

    Combining both halves the chance of mis-identification on hard cases
    (e.g. visually-similar legendaries) – they capture different signals:
    pHash on global frequency content, dHash on local gradients.
    """
    norm = _normalise(img)
    return (
        imagehash.phash(norm, hash_size=PHASH_SIZE),
        imagehash.dhash(norm, hash_size=PHASH_SIZE),
    )


def _download(url: str) -> bytes | None:
    try:
        r = requests.get(url, timeout=15)
        if r.status_code == 200 and r.content:
            return r.content
    except requests.RequestException:
        pass
    return None


def _fetch_one(pid: int) -> tuple[int, bytes | None, str | None]:
    """Try official-artwork → home → default sprite, return whatever we get."""
    for tag, url in (
        ("official", OFFICIAL_ARTWORK_URL.format(pid=pid)),
        ("home", HOME_URL.format(pid=pid)),
        ("default", DEFAULT_URL.format(pid=pid)),
    ):
        data = _download(url)
        if data is not None:
            return pid, data, tag
    return pid, None, None


@dataclass
class SpriteEntry:
    pid: int
    name: str
    source: str          # "official" | "home" | "default"
    phash_hex: str       # perceptual hash as hex
    dhash_hex: str       # difference hash as hex
    path: str            # local PNG path

    @property
    def phash(self) -> imagehash.ImageHash:
        return imagehash.hex_to_hash(self.phash_hex)

    @property
    def dhash(self) -> imagehash.ImageHash:
        return imagehash.hex_to_hash(self.dhash_hex)


def _load_hash_db() -> dict[int, dict] | None:
    if not os.path.exists(HASH_DB_PATH):
        return None
    with open(HASH_DB_PATH) as f:
        raw = json.load(f)
    return {int(k): v for k, v in raw.items()}


def _save_hash_db(db: dict[int, dict]) -> None:
    with open(HASH_DB_PATH, "w") as f:
        json.dump({str(k): v for k, v in db.items()}, f)


def build_or_load(force: bool = False, max_workers: int = 16) -> list[SpriteEntry]:
    """Ensure every Pokémon has a cached sprite + hash. Idempotent."""
    os.makedirs(SPRITES_DIR, exist_ok=True)
    pokedex = load_pokemon()
    by_pid = {p.id: p for p in pokedex}

    db: dict[int, dict] = {} if force else (_load_hash_db() or {})

    missing = [p.id for p in pokedex if p.id not in db]
    if missing:
        print(f"Downloading {len(missing)} sprites with {max_workers} workers...")
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(_fetch_one, pid): pid for pid in missing}
            done = 0
            for fut in as_completed(futures):
                pid, data, source = fut.result()
                done += 1
                if done % 100 == 0 or done == len(missing):
                    print(f"  {done}/{len(missing)}")
                if data is None:
                    # Persist a tombstone so we don't re-attempt this every run.
                    db[pid] = {"name": by_pid[pid].name, "missing": True}
                    continue
                path = os.path.join(SPRITES_DIR, f"{pid}.png")
                with open(path, "wb") as f:
                    f.write(data)
                try:
                    img = Image.open(BytesIO(data))
                    ph, dh = fingerprint(img)
                except Exception:
                    continue
                db[pid] = {
                    "name": by_pid[pid].name,
                    "source": source,
                    "phash": str(ph),
                    "dhash": str(dh),
                    "path": path,
                }
        _save_hash_db(db)

    # Backfill dhash for any old entries that don't have one (cache migration).
    needs_backfill = [
        pid
        for pid, info in db.items()
        if "dhash" not in info and not info.get("missing")
    ]
    if needs_backfill:
        print(f"Migrating {len(needs_backfill)} legacy hash entries...")
        for pid in needs_backfill:
            path = db[pid].get("path")
            if not path or not os.path.exists(path):
                continue
            try:
                ph, dh = fingerprint(Image.open(path))
            except Exception:
                continue
            db[pid]["phash"] = str(ph)
            db[pid]["dhash"] = str(dh)
        _save_hash_db(db)

    entries: list[SpriteEntry] = []
    for pid, info in db.items():
        if pid not in by_pid:
            continue
        if info.get("missing"):
            continue
        if "dhash" not in info:
            continue
        entries.append(
            SpriteEntry(
                pid=pid,
                name=info["name"],
                source=info["source"],
                phash_hex=info["phash"],
                dhash_hex=info["dhash"],
                path=info["path"],
            )
        )
    return entries


def _hash_to_bytes(h: imagehash.ImageHash) -> bytes:
    """Pack a hash_size=16 ImageHash (256 bits) to 32 raw bytes."""
    s = str(h)
    if len(s) != 64:
        # Pad/truncate just in case.
        s = s.zfill(64)[:64]
    return bytes.fromhex(s)


_PACKED_CACHE: dict[int, tuple] = {}


def _packed_refs(entries: list[SpriteEntry]):
    """Pre-pack the hashes of the reference set into numpy uint8 arrays so
    Hamming distance for the whole catalogue is a single vectorised op.

    Returns (refs_p_bits, refs_d_bits) of shape (N, 256) uint8 (0 / 1)."""
    import numpy as np
    key = id(entries)
    if key in _PACKED_CACHE:
        return _PACKED_CACHE[key]
    n = len(entries)
    p_bytes = np.zeros((n, 32), dtype=np.uint8)
    d_bytes = np.zeros((n, 32), dtype=np.uint8)
    for i, e in enumerate(entries):
        p_bytes[i] = np.frombuffer(_hash_to_bytes(e.phash), dtype=np.uint8)
        d_bytes[i] = np.frombuffer(_hash_to_bytes(e.dhash), dtype=np.uint8)
    p_bits = np.unpackbits(p_bytes, axis=1)  # (N, 256)
    d_bits = np.unpackbits(d_bytes, axis=1)  # (N, 256)
    _PACKED_CACHE[key] = (p_bits, d_bits)
    return _PACKED_CACHE[key]


def identify(
    image: Image.Image,
    entries: list[SpriteEntry],
    *,
    top_k: int = 5,
) -> list[tuple[SpriteEntry, int]]:
    """Return top-k closest sprite entries by combined pHash+dHash distance.

    Vectorised: ~1 ms over the full 1342-Pokémon catalogue, vs ~50 ms when
    looping in pure Python.
    """
    import numpy as np
    refs_p, refs_d = _packed_refs(entries)
    tph, tdh = fingerprint(image)
    q_p = np.unpackbits(np.frombuffer(_hash_to_bytes(tph), dtype=np.uint8))  # (256,)
    q_d = np.unpackbits(np.frombuffer(_hash_to_bytes(tdh), dtype=np.uint8))
    dist_p = (refs_p ^ q_p).sum(axis=1)
    dist_d = (refs_d ^ q_d).sum(axis=1)
    dist = dist_p + dist_d
    # Partial top-k via argpartition (O(N) instead of O(N log N) full sort).
    if top_k < len(entries):
        idx = np.argpartition(dist, top_k)[:top_k]
        idx = idx[np.argsort(dist[idx])]
    else:
        idx = np.argsort(dist)
    return [(entries[i], int(dist[i])) for i in idx]


if __name__ == "__main__":
    entries = build_or_load()
    print(f"Indexed {len(entries)} sprites.")
    sources: dict[str, int] = {}
    for e in entries:
        sources[e.source] = sources.get(e.source, 0) + 1
    print("Sources:", sources)
