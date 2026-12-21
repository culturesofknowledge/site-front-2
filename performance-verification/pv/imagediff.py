"""Pixel diff of two full-page screenshots (server A vs server B).

A and B pages have different heights (different data / content length), so both
images are pasted onto a shared white canvas sized to the larger of each
dimension before diffing. Diffing is Pillow's C-level ImageChops (a pixel
"differs" when its greyscale value moves by more than `threshold` of the full
range) — pure-Python pixelmatch held the GIL and serialised every worker. The result:
  * pct  — share of canvas pixels that differ
  * diff image (base64 JPEG) — red where they differ, faded original elsewhere
"""
from __future__ import annotations

import base64
import io

try:
    from PIL import Image, ImageChops

    _OK = True
except Exception:  # pragma: no cover
    _OK = False


def _load(b64: str) -> "Image.Image | None":
    if not b64:
        return None
    try:
        return Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
    except Exception:
        return None


def _canvas(img: "Image.Image", w: int, h: int) -> "Image.Image":
    c = Image.new("RGB", (w, h), (255, 255, 255))
    c.paste(img, (0, 0))
    return c


def diff(b64_a: str, b64_b: str, *, max_width: int = 1000, quality: int = 62,
         threshold: float = 0.12) -> dict:
    """Returns {ok, pct, diff_b64, w, h}."""
    if not _OK:
        return {"ok": False, "pct": None, "diff_b64": "", "w": 0, "h": 0}
    ia, ib = _load(b64_a), _load(b64_b)
    if ia is None or ib is None:
        return {"ok": False, "pct": None, "diff_b64": "", "w": 0, "h": 0}

    w = max(ia.width, ib.width)
    h = max(ia.height, ib.height)
    # cap total work
    if w * h > 40_000_000:
        scale = (40_000_000 / (w * h)) ** 0.5
        w, h = int(w * scale), int(h * scale)
        ia = ia.resize((max(1, int(ia.width * scale)), max(1, int(ia.height * scale))))
        ib = ib.resize((max(1, int(ib.width * scale)), max(1, int(ib.height * scale))))

    ca, cb = _canvas(ia, w, h), _canvas(ib, w, h)
    cut = int(threshold * 255)
    mask = ImageChops.difference(ca.convert("L"), cb.convert("L")).point(
        lambda v: 255 if v > cut else 0)
    n = mask.histogram()[255]
    pct = round(100.0 * n / (w * h), 3)

    # faded original, red where the pixels differ
    faded = Image.blend(ca, Image.new("RGB", (w, h), (255, 255, 255)), 0.75)
    diff_rgb = Image.composite(Image.new("RGB", (w, h), (255, 0, 0)), faded, mask)
    if diff_rgb.width > max_width:
        nh = int(diff_rgb.height * max_width / diff_rgb.width)
        diff_rgb = diff_rgb.resize((max_width, nh), Image.LANCZOS)
    buf = io.BytesIO()
    diff_rgb.save(buf, format="JPEG", quality=quality, optimize=True)
    return {
        "ok": True, "pct": pct, "w": w, "h": h,
        "diff_b64": base64.b64encode(buf.getvalue()).decode("ascii"),
    }
