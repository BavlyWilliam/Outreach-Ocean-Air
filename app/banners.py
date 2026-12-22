"""The partner's name on the email banners (owner request 2026-12-20).

Every banner is approved as it is (assets.set_status). When an email goes out, or a
Gmail draft is made, the app writes the partner's name on a copy of each approved banner:
"Para Viagens Sol" (es, pt), "Per ..." (it), "For ..." (en, ar). It stands right beside the
Ocean Air logo, after a thin gold line, in the banner's own headline typeface, gold and
white (2026-12-22; before that it was a navy pill in the top-right corner). The approved
file itself never changes.

Where the name goes is "partner_area" in assets/email/manifest.json: the free space from
the logo's right edge to where the photo or other text starts, as high as the logo. A
banner without it goes out plain, so a new banner needs one.

The copies are kept in data/banners/ (not committed) and made again only when the
banner file or the name changes. Names in a script the font does not cover (Arabic,
Cyrillic, Chinese ...) get the plain banner: a wrong glyph is worse than no label.
Anything that goes wrong here also falls back to the plain banner, so a label can
never stop an email.

Switch it off with BANNER_COMPANY_NAME=false in .env.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from functools import lru_cache
from pathlib import Path

from .config import PROJECT_ROOT

FONT = PROJECT_ROOT / "assets" / "fonts" / "SourceSerif4-Variable.ttf"   # the headlines' typeface; OFL.txt
MANIFEST = PROJECT_ROOT / "assets" / "email" / "manifest.json"
CACHE_DIR = PROJECT_ROOT / "data" / "banners"
WORD = {"es": "Para", "pt": "Para", "it": "Per", "en": "For", "ar": "For"}
VERSION = "2"            # bump to remake every labelled copy after a design change
MAX_NAME = 40
GOLD, WHITE = (255, 201, 77), (255, 255, 255)
LARGEST, SMALLEST = 27, 20       # letter size on the 1200 px banner; shown at half that in the email
_EXTRA = set("–—‘’‚“”„…·•€™")

log = logging.getLogger(__name__)


def label_text(name: str) -> str:
    """The name as shown: trimmed, at most MAX_NAME characters (then '…')."""
    name = " ".join((name or "").split())
    return name if len(name) <= MAX_NAME else name[:MAX_NAME - 1].rstrip() + "…"


def font_covers(text: str) -> bool:
    """True when the bundled font (Latin) has every character of `text`."""
    return all(32 <= ord(c) <= 0xFF or c in _EXTRA for c in text)


@lru_cache(maxsize=4)
def _areas(manifest: Path, _changed: int) -> dict[str, tuple[int, int, int, int]]:
    data = json.loads(manifest.read_text(encoding="utf-8"))
    return {Path(a["file"]).name: tuple(a["partner_area"]) for a in data["assets"] if a.get("partner_area")}


def partner_area(image: Path) -> tuple[int, int, int, int] | None:
    """Where the name goes on this banner (left, top, right, bottom at 1200 px), or None."""
    return _areas(MANIFEST, MANIFEST.stat().st_mtime_ns).get(image.name)


def labelled(image: Path, company: str, language: str | None, *, cache_dir: Path | None = None) -> Path:
    """A copy of `image` with "Para/Per/For <company>" beside the logo, or `image` itself when
    there is no name, the font cannot write it, the banner has no place for it, or anything fails."""
    name = label_text(company)
    if not name or not font_covers(name) or not FONT.exists():
        return image
    word = WORD.get(language or "", "For")
    try:
        area = partner_area(image)
        if area is None:
            return image
        stamp = f"{VERSION}|{image.name}|{image.stat().st_mtime_ns}|{area}|{word}|{name}"
        cache_dir = cache_dir or CACHE_DIR
        out = cache_dir / f"{image.stem}-{hashlib.sha256(stamp.encode()).hexdigest()[:16]}.jpg"
        if not out.exists():
            cache_dir.mkdir(parents=True, exist_ok=True)
            _draw(image, out, word, name, area)
        return out
    except Exception:  # noqa: BLE001 - the plain banner is always a safe answer
        log.exception("Could not label banner %s", image)
        return image


def _font(size: float):
    from PIL import ImageFont

    font = ImageFont.truetype(str(FONT), size)
    font.set_variation_by_axes([500, min(60, max(8, size))])     # weight, optical size
    return font


def _fit(word: str, name: str, room: float, scale: float):
    """(font, lines): one line as large as fits, else two lines, else two lines cut with '…'."""
    text = f"{word} {name}"
    for size in range(LARGEST, SMALLEST - 1, -1):
        font = _font(size * scale)
        if font.getlength(text) <= room:
            return font, [text]
    words = text.split(" ")
    first = words[:1]
    while len(first) < len(words) and font.getlength(" ".join(words[:len(first) + 1])) <= room:
        first = words[:len(first) + 1]
    if first == words[:1]:                       # one very long word: cut it on the first line
        first, rest = [text], ""
    else:
        rest = " ".join(words[len(first):])
    lines = [" ".join(first), rest] if rest else [" ".join(first)]
    for n, line in enumerate(lines):
        while font.getlength(line) > room:
            line = line.rstrip("…")[:-1].rstrip() + "…"
        lines[n] = line
    return font, lines


def _draw(image: Path, out: Path, word: str, name: str, area: tuple[int, int, int, int]) -> None:
    from PIL import Image, ImageDraw, ImageFilter, ImageStat

    with Image.open(image) as src:
        base = src.convert("RGB")
    scale = base.width / 1200                      # the banners are designed at 1200 px
    left, top, right, bottom = (v * scale for v in area)
    line_x, text_x = left + 22 * scale, left + 42 * scale
    font, lines = _fit(word, name, right - text_x, scale)
    size, middle = font.size, (top + bottom) / 2
    step = size * 1.18
    # Lowercase letters look centred on the logo when the middle of their capitals is.
    capital = -font.getbbox("H", anchor="ls")[1]
    first_base = middle + capital / 2 - step * (len(lines) - 1) / 2

    def write(draw, ink_word, ink_name) -> None:
        for n, line in enumerate(lines):
            y = first_base + n * step
            head = f"{word} " if n == 0 and line.startswith(f"{word} ") else ""
            if head:
                draw.text((text_x, y), head, font=font, fill=ink_word, anchor="ls")
            draw.text((text_x + font.getlength(head), y), line[len(head):], font=font, fill=ink_name, anchor="ls")

    # A soft shade behind the letters, a darker tone of what is there, keeps them readable over a photo.
    around = base.crop((round(left), round(top), round(right), round(bottom)))
    tone = tuple(round(v * 0.4) for v in ImageStat.Stat(around).mean)
    mask = Image.new("L", base.size, 0)
    write(ImageDraw.Draw(mask), 255, 255)
    shade = mask.filter(ImageFilter.GaussianBlur(7 * scale)).point(lambda v: min(150, round(v * 1.5)))
    base.paste(Image.new("RGB", base.size, tone), mask=shade)
    draw = ImageDraw.Draw(base)
    draw.line((line_x, top, line_x, bottom), fill=GOLD, width=max(1, round(1.6 * scale)))
    write(draw, GOLD, WHITE)
    tmp = out.with_suffix(".tmp")
    base.save(tmp, "JPEG", quality=92)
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
