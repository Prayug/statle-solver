"""Computer-vision frontend: turn pixels on the screen into a Pokémon.

The image preprocessing + matching pipeline lives in ``sprites.py`` and is
applied uniformly to both reference sprites (at DB-build time) and query
images (at recognition time): autocrop to the bounding box of all
foreground pixels → square-pad → resize to 256×256 → pHash + dHash. This
file just provides input adapters (file / clipboard / live screen) and
wraps the matcher with a confidence test.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from PIL import Image, ImageGrab

from sprites import SpriteEntry, identify


# ---------- input adapters ----------

def from_path(path: str) -> Image.Image:
    return Image.open(path)


def from_clipboard() -> Image.Image | None:
    """Read whatever the OS clipboard currently holds as an image."""
    clip = ImageGrab.grabclipboard()
    if clip is None:
        return None
    if isinstance(clip, list):
        # macOS often returns a list of file paths.
        for p in clip:
            if isinstance(p, str) and os.path.exists(p):
                return Image.open(p)
        return None
    return clip  # already a PIL image


def from_screen(bbox: tuple[int, int, int, int]) -> Image.Image:
    """Capture a region of the screen. ``bbox`` is (left, top, right, bottom)."""
    try:
        import mss  # local import: optional dep
    except ImportError as e:  # pragma: no cover
        raise RuntimeError(
            "mss is required for live screen capture. `pip install mss`."
        ) from e
    left, top, right, bottom = bbox
    region = {"left": left, "top": top, "width": right - left, "height": bottom - top}
    with mss.mss() as sct:
        shot = sct.grab(region)
        return Image.frombytes("RGB", shot.size, shot.rgb)


# ---------- the matcher ----------

@dataclass
class Identification:
    entry: SpriteEntry
    distance: int                          # combined pHash+dHash distance to best match
    candidates: list[tuple[SpriteEntry, int]]   # top-k for sanity

    @property
    def confident(self) -> bool:
        # Combined hash is 0..512 (two 256-bit hashes summed). Empirically:
        # < 60 = very strong, 60–110 = decent, > 140 = unreliable.
        if self.distance > 140:
            return False
        if len(self.candidates) > 1:
            margin = self.candidates[1][1] - self.distance
            return margin >= 6
        return True


def identify_image(image: Image.Image, entries: list[SpriteEntry], *, top_k: int = 5) -> Identification:
    # Single unified pipeline lives in sprites._normalise (autocrop to largest
    # foreground blob → square-pad → resize). Reference sprites are hashed
    # the same way at DB-build time, so an image hashes identically to itself.
    top = identify(image, entries, top_k=top_k)
    return Identification(entry=top[0][0], distance=top[0][1], candidates=top)


# ---------- self-test ----------

if __name__ == "__main__":
    import sys

    from sprites import build_or_load
    entries = build_or_load()

    if len(sys.argv) < 2:
        print("usage: python3 vision.py <image_path>")
        sys.exit(0)
    img = Image.open(sys.argv[1])
    ident = identify_image(img, entries)
    print(f"Best:    {ident.entry.name}  (#{ident.entry.pid})  Hamming={ident.distance}")
    print("Top-5:")
    for e, d in ident.candidates:
        print(f"  d={d:3}  {e.name}  (#{e.pid}, {e.source})")
    print(f"Confident: {ident.confident}")
