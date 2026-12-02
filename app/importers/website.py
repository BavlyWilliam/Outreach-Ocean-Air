"""Import Ocean Air's own experiences and multi-day tours from oceanairtravels.com.

Flow: sitemap.xml -> English experience/multiday URLs -> fetch each page
(robots.txt respected, 1.5 s between requests) -> plain text -> Gemini fills
ExtractedProduct -> validated -> stored as a DRAFT with its public price.
Pages already imported are updated; if an approved product's content changed
on the website it goes back to draft for review.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from .. import catalogue, llm
from ..auth import CurrentUser
from ..config import Settings
from ..web import FetchError, Fetcher, html_to_text, sitemap_urls

SITE = "https://oceanairtravels.com"
PRODUCT_URL = re.compile(rf"^{re.escape(SITE)}/en/(experiences|multiday)/[a-z0-9-]+/?$")
CATEGORIES = ["desert", "city_tour", "cultural", "water", "adventure", "dining",
              "cooking_class", "artisan", "multiday", "transfer", "other"]


class ExtractedPrice(BaseModel):
    amount: Decimal | None = Field(default=None, ge=0, description="Lowest 'From' price shown")
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    unit: Literal["per_person", "per_adult", "per_child", "per_group", "per_vehicle",
                  "per_item"] = "per_person"


class ExtractedProduct(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    destination_city: str = Field(description="City or area, e.g. Dubai, Cairo, Hurghada")
    category: Literal["desert", "city_tour", "cultural", "water", "adventure", "dining",
                      "cooking_class", "artisan", "multiday", "transfer", "other"]
    duration_text: str | None = Field(default=None, max_length=60)
    duration_days: int | None = Field(default=None, gt=0, le=60,
                                      description="Only for multi-day tours")
    summary: str = Field(default="", max_length=1200,
                         description="2-3 factual sentences from the page")
    highlights: list[str] = Field(default_factory=list, max_length=12)
    itinerary: list[catalogue.ItineraryStep] = Field(default_factory=list, max_length=40)
    included: list[str] = Field(default_factory=list, max_length=40)
    excluded: list[str] = Field(default_factory=list, max_length=40)
    languages: list[str] = Field(default_factory=list, max_length=15,
                                 description="Guide languages offered")
    cancellation: str | None = Field(default=None, max_length=300)
    public_price: ExtractedPrice = Field(default_factory=ExtractedPrice)


TASK = ("This is a product page from Ocean Air's own website. Extract the tour or "
        "experience it describes. For the public price use the 'From' price the page "
        "shows to the public, with its currency code (e.g. AED). Do not include ratings "
        "or review counts.")


@dataclass
class ImportReport:
    created: int = 0
    updated: int = 0
    reopened: int = 0
    unchanged: int = 0
    failed: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        lines = [f"created {self.created}, updated {self.updated}, "
                 f"back to draft {self.reopened}, unchanged {self.unchanged}, "
                 f"failed {len(self.failed)}"]
        lines += [f"  - {f}" for f in self.failed]
        return "\n".join(lines)


def product_urls(fetch: Fetcher) -> list[str]:
    urls = sitemap_urls(fetch(f"{SITE}/sitemap.xml"))
    return sorted({u.rstrip("/") for u in urls if PRODUCT_URL.match(u)})


def _destination_slug(conn: sqlite3.Connection, city: str) -> str | None:
    # "Dubai, UAE" or "Cairo (Giza)" -> try the full text, then the first part.
    for candidate in (city, re.split(r"[,(/]", city)[0]):
        slug = catalogue.slugify(candidate)
        row = conn.execute("SELECT slug FROM destinations WHERE slug=? OR lower(name)=lower(?)",
                           (slug, candidate.strip())).fetchone()
        if row:
            return row["slug"]
    return None


def import_site(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                fetch: Fetcher, model: llm.JSONModel, *, limit: int | None = None,
                progress=print, skip_existing: bool = False) -> ImportReport:
    """skip_existing=True only imports pages not yet in the catalogue (saves AI quota);
    False re-reads every page so website changes reach the catalogue."""
    report = ImportReport()
    urls = product_urls(fetch)
    if skip_existing:
        known = {r[0] for r in conn.execute("SELECT website_url FROM products WHERE website_url IS NOT NULL")}
        report.unchanged = sum(1 for u in urls if u in known)
        urls = [u for u in urls if u not in known]
    progress(f"{len(urls)} product pages to import"
             + (f" ({report.unchanged} already in the catalogue, skipped)" if skip_existing else "")
             + (f"; importing the first {limit}" if limit else ""))
    for i, url in enumerate(urls[:limit] if limit else urls, 1):
        progress(f"[{i}] {url}")
        try:
            text, json_ld = html_to_text(fetch(url))
            source = text + ("\n\nSTRUCTURED DATA:\n" + json.dumps(json_ld)[:5000] if json_ld else "")
            x = llm.extract(conn, settings, model, ExtractedProduct, task=TASK,
                            source_text=source, purpose="catalogue.extract_product",
                            source_ref=url)
            dest = _destination_slug(conn, x.destination_city)
            if not dest:
                report.failed.append(f"{url}: unknown destination '{x.destination_city}'. "
                                     "Add it on the Catalogue page, then re-run.")
                continue
            kind = "multiday" if "/multiday/" in url else "experience"
            item = catalogue.ProductIn(
                kind=kind, title=x.title, destination_slug=dest,
                category_code="multiday" if kind == "multiday" else x.category,
                duration_text=x.duration_text, duration_days=x.duration_days,
                summary=x.summary, highlights=x.highlights, itinerary=x.itinerary,
                included=x.included, excluded=x.excluded, languages=x.languages,
                cancellation=x.cancellation, website_url=url, source_type="website",
                source_ref=url, slug=url.rsplit("/", 1)[-1])
            row = conn.execute("SELECT id FROM products WHERE website_url=?", (url,)).fetchone()
            if row:
                pid = row["id"]
                outcome = catalogue.update_product(conn, settings, actor, pid, item)
                setattr(report, outcome, getattr(report, outcome) + 1)
            else:
                pid = catalogue.create_product(conn, settings, actor, item)
                report.created += 1
            _record_public_price(conn, settings, actor, pid, x.public_price, url)
        except llm.QuotaError as e:
            report.failed.append(f"Stopped at {url}: {e} Re-run later: pages already imported are skipped.")
            break
        except (FetchError, llm.LLMError, ValueError) as e:
            report.failed.append(f"{url}: {e}")
    return report


def _record_public_price(conn, settings, actor, product_id: int, p: ExtractedPrice,
                         url: str) -> None:
    if p.amount is None or not p.currency:
        return
    latest = conn.execute(
        "SELECT amount_minor, currency, unit FROM product_prices WHERE product_id=?"
        " AND price_type='public' ORDER BY id DESC LIMIT 1", (product_id,)).fetchone()
    minor = int((p.amount * 100).quantize(Decimal("1")))
    if latest and (latest["amount_minor"], latest["currency"], latest["unit"]) == (
            minor, p.currency, p.unit):
        return
    catalogue.add_price(conn, settings, actor, product_id, catalogue.PriceIn(
        price_type="public", amount=p.amount, currency=p.currency, unit=p.unit,
        source_ref=url, notes="Public 'From' price on the website"))
