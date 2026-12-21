"""The partner's name on the email banners (owner request 2026-12-20).

Every banner is approved as it is (assets.set_status). When an email goes out, or a
Gmail draft is made, the app adds a small label to a copy of each approved banner:
"Para Viagens Sol" (es, pt), "Per ..." (it), "For ..." (en, ar), in a navy pill in the
top-right corner, in Ocean Air's gold and white. The approved file itself never changes.

The copies are kept in data/banners/ (not committed) and made again only when the
banner file or the name changes. Names in a script the font does not cover (Arabic,
Cyrillic, Chinese ...) get the plain banner: a wrong glyph is worse than no label.
Anything that goes wrong here also falls back to the plain banner, so a label can
never stop an email.

Switch it off with BANNER_COMPANY_NAME=false in .env.
"""
from __future__ import annotations

import hashlib
import logging
import sqlite3
from pathlib import Path

from .config import PROJECT_ROOT

FONT = PROJECT_ROOT / "assets" / "fonts" / "Inter-SemiBold.ttf"     # SIL Open Font License, see OFL.txt
CACHE_DIR = PROJECT_ROOT / "data" / "banners"
WORD = {"es": "Para", "pt": "Para", "it": "Per", "en": "For", "ar": "For"}
VERSION = "1"            # bump to remake every labelled copy after a design change
MAX_NAME = 40
NAVY, GOLD, WHITE = (7, 23, 36, 225), (255, 201, 77, 255), (255, 255, 255, 255)
_EXTRA = set("–—‘’‚“”„…·•€™")

log = logging.getLogger(__name__)


def label_text(name: str) -> str:
    """The name as shown: trimmed, at most MAX_NAME characters (then '…')."""
    name = " ".join((name or "").split())
    return name if len(name) <= MAX_NAME else name[:MAX_NAME - 1].rstrip() + "…"


def font_covers(text: str) -> bool:
    """True when the bundled font (Latin) has every character of `text`."""
    return all(32 <= ord(c) <= 0xFF or c in _EXTRA for c in text)


def labelled(image: Path, company: str, language: str | None, *, cache_dir: Path | None = None) -> Path:
    """A copy of `image` with "Para/Per/For <company>" on it, or `image` itself when
    there is no name, the font cannot write it, or anything fails."""
    name = label_text(company)
    if not name or not font_covers(name) or not FONT.exists():
        return image
    word = WORD.get(language or "", "For")
    try:
        stamp = f"{VERSION}|{image.name}|{image.stat().st_mtime_ns}|{word}|{name}"
        cache_dir = cache_dir or CACHE_DIR
        out = cache_dir / f"{image.stem}-{hashlib.sha256(stamp.encode()).hexdigest()[:16]}.jpg"
        if not out.exists():
            cache_dir.mkdir(parents=True, exist_ok=True)
            _draw(image, out, word, name)
        return out
    except Exception:  # noqa: BLE001 - the plain banner is always a safe answer
        log.exception("Could not label banner %s", image)
        return image


def _draw(image: Path, out: Path, word: str, name: str) -> None:
    from PIL import Image, ImageDraw, ImageFont

    with Image.open(image) as src:
        base = src.convert("RGBA")
    scale = base.width / 1200                      # the banners are designed at 1200 px
    font = ImageFont.truetype(str(FONT), max(10, round(20 * scale)))
    first = f"{word} "
    pad, height = round(20 * scale), round(46 * scale)
    width = int(font.getlength(first) + font.getlength(name) + 2 * pad)
    right, top = base.width - round(40 * scale), round(40 * scale)
    left = max(round(16 * scale), right - width)
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.rounded_rectangle((left, top, right, top + height), radius=height // 2, fill=NAVY, outline=GOLD,
                           width=max(1, round(1.5 * scale)))
    middle = top + height / 2
    draw.text((left + pad, middle), first, font=font, fill=GOLD, anchor="lm")
    draw.text((left + pad + font.getlength(first), middle), name, font=font, fill=WHITE, anchor="lm")
    tmp = out.with_suffix(".tmp")
    Image.alpha_composite(base, layer).convert("RGB").save(tmp, "JPEG", quality=90)
    tmp.replace(out)


def for_message(conn: sqlite3.Connection, message, asset, *, enabled: bool = True) -> Path:
    """The file to show or send for `asset` in `message`: labelled with the message's
    company name in the message's language when `enabled`."""
    from .mail import asset_path

    path = asset_path(asset["file_path"])
    if not enabled:
        return path
    row = conn.execute("SELECT name FROM companies WHERE id=?", (message["company_id"],)).fetchone()
    return labelled(path, row["name"] if row else "", message["language_code"])


__all__ = ["labelled", "for_message", "label_text", "font_covers", "WORD"]
