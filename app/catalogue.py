"""Product catalogue: destinations, products, prices, restaurants and menus.

Rules enforced here (not in the UI, not in AI prompts):
  * Everything imported or created starts as a draft.
  * Only users with catalogue.approve can approve; approval records who and when.
  * Editing an approved product sends it back to draft: it must be reviewed again.
  * Only approved products are offered to outreach (approved_products()).
  * Prices are typed: public, reference (internal) or partner (one company).
    Partner prices need partner_prices.edit. Nothing ever converts one type
    into another, so a public price is never presented as a partner price.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from . import audit
from .auth import CurrentUser
from .config import Settings
from .db import transaction, utcnow
from .rbac import Perm, PermissionDenied

Kind = Literal["experience", "multiday", "dining", "package"]
PriceType = Literal["public", "reference", "partner"]
Unit = Literal["per_person", "per_adult", "per_child", "per_group", "per_vehicle", "per_item"]

# Fields whose change counts as a content edit (sends approved items back to draft).
_CONTENT_FIELDS = (
    "kind", "title", "destination_slug", "category_code", "duration_text", "duration_days",
    "summary", "best_for", "starts_in", "ends_in", "highlights", "itinerary", "included",
    "excluded", "notes", "languages", "cancellation", "website_url",
)
_JSON_FIELDS = ("highlights", "itinerary", "included", "excluded", "notes", "languages")


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80] or "item"


class ItineraryStep(BaseModel):
    day_or_time: str = Field(default="", max_length=60)
    title: str = Field(default="", max_length=200)
    details: str = Field(default="", max_length=1500)


class ProductIn(BaseModel):
    """Validated product data, from a person or from an importer."""
    kind: Kind
    title: str = Field(min_length=3, max_length=200)
    destination_slug: str
    category_code: str | None = None
    duration_text: str | None = Field(default=None, max_length=60)
    duration_days: int | None = Field(default=None, gt=0, le=60)
    summary: str = Field(default="", max_length=2000)
    best_for: str = Field(default="", max_length=300)
    starts_in: str | None = Field(default=None, max_length=100)
    ends_in: str | None = Field(default=None, max_length=100)
    highlights: list[str] = Field(default_factory=list, max_length=20)
    itinerary: list[ItineraryStep] = Field(default_factory=list, max_length=40)
    included: list[str] = Field(default_factory=list, max_length=40)
    excluded: list[str] = Field(default_factory=list, max_length=40)
    notes: list[str] = Field(default_factory=list, max_length=20)
    languages: list[str] = Field(default_factory=list, max_length=15)
    cancellation: str | None = Field(default=None, max_length=300)
    website_url: str | None = None
    source_type: Literal["website", "pdf", "manual"]
    source_ref: str = Field(min_length=3, max_length=500)
    slug: str | None = None

    @field_validator("website_url")
    @classmethod
    def _https_only(cls, v: str | None) -> str | None:
        if v and not v.startswith("https://"):
            raise ValueError("website_url must start with https://")
        return v


class PriceIn(BaseModel):
    price_type: PriceType
    amount: Decimal = Field(ge=0, le=Decimal("10000000"))
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    unit: Unit = "per_person"
    partner_company_id: int | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    source_ref: str = Field(min_length=3, max_length=500)
    notes: str = Field(default="", max_length=500)

    @field_validator("amount", mode="before")
    @classmethod
    def _parse_amount(cls, v):
        try:
            return Decimal(str(v).replace(",", ""))
        except InvalidOperation:
            raise ValueError(f"Not an amount: {v!r}") from None


class MenuItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)
    price: Decimal | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    dietary: list[str] = Field(default_factory=list, max_length=10)


class MenuCategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    items: list[MenuItemIn] = Field(default_factory=list, max_length=200)


class RestaurantIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    destination_slug: str
    address: str | None = Field(default=None, max_length=300)
    description: str = Field(default="", max_length=3000)
    experience: str = Field(default="", max_length=3000)
    website_url: str | None = None
    menu_url: str | None = None
    source_ref: str = Field(min_length=3, max_length=500)
    menu: list[MenuCategoryIn] = Field(default_factory=list, max_length=60)


def _minor(amount: Decimal) -> int:
    return int((amount * 100).quantize(Decimal("1")))


def _destination_id(conn: sqlite3.Connection, slug: str) -> int:
    row = conn.execute("SELECT id FROM destinations WHERE slug=?", (slug,)).fetchone()
    if not row:
        raise ValueError(f"Unknown destination: {slug}. Add it first.")
    return row["id"]


def _unique_slug(conn: sqlite3.Connection, table: str, base: str) -> str:
    slug, n = base, 2
    while conn.execute(f"SELECT 1 FROM {table} WHERE slug=?", (slug,)).fetchone():
        slug, n = f"{base}-{n}", n + 1
    return slug


def localized_url(url: str | None, language: str) -> str | None:
    """oceanairtravels.com serves every page per language: /en/... -> /es/..., /it/..."""
    if not url:
        return None
    return re.sub(r"^(https://oceanairtravels\.com)/[a-z]{2}(-[A-Z]{2})?/", rf"\1/{language}/", url)


# --------------------------------------------------------------------------- destinations

def add_destination(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, *,
                    name: str, country_iso2: str) -> int:
    actor.require(Perm.CATALOGUE_EDIT)
    with transaction(conn):
        did = conn.execute("INSERT INTO destinations (slug, name, country_iso2) VALUES (?,?,?)",
                           (slugify(name), name.strip(), country_iso2.upper())).lastrowid
        audit.log(conn, "destination.created", actor_user_id=actor.id,
                  environment=settings.app_env, entity_type="destination", entity_id=did,
                  details={"name": name})
    return did


# --------------------------------------------------------------------------- products

def _product_row_values(conn: sqlite3.Connection, p: ProductIn) -> dict:
    if p.category_code and not conn.execute(
            "SELECT 1 FROM product_categories WHERE code=?", (p.category_code,)).fetchone():
        raise ValueError(f"Unknown category: {p.category_code}")
    return {
        "kind": p.kind, "title": p.title.strip(),
        "destination_id": _destination_id(conn, p.destination_slug),
        "category_code": p.category_code, "duration_text": p.duration_text,
        "duration_days": p.duration_days, "summary": p.summary, "best_for": p.best_for,
        "starts_in": p.starts_in, "ends_in": p.ends_in,
        "highlights_json": json.dumps(p.highlights, ensure_ascii=False),
        "itinerary_json": json.dumps([s.model_dump() for s in p.itinerary], ensure_ascii=False),
        "included_json": json.dumps(p.included, ensure_ascii=False),
        "excluded_json": json.dumps(p.excluded, ensure_ascii=False),
        "notes_json": json.dumps(p.notes, ensure_ascii=False),
        "languages_json": json.dumps(p.languages, ensure_ascii=False),
        "cancellation": p.cancellation, "website_url": p.website_url,
        "source_type": p.source_type, "source_ref": p.source_ref,
    }


def create_product(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                   data: ProductIn) -> int:
    actor.require(Perm.CATALOGUE_EDIT)
    with transaction(conn):
        values = _product_row_values(conn, data)
        values["slug"] = _unique_slug(conn, "products", data.slug or slugify(data.title))
        now = utcnow()
        values.update(status="draft", created_by=actor.id, created_at=now, updated_at=now)
        cols = ", ".join(values)
        pid = conn.execute(f"INSERT INTO products ({cols}) VALUES ({', '.join('?' * len(values))})",
                           tuple(values.values())).lastrowid
        audit.log(conn, "product.created", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="product", entity_id=pid,
                  details={"title": data.title, "source": data.source_ref})
    return pid


def update_product(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                   product_id: int, data: ProductIn) -> Literal["unchanged", "updated", "reopened"]:
    """Replace a product's content.

    Returns "reopened" when the product was approved and has now gone back to
    draft because its content changed."""
    actor.require(Perm.CATALOGUE_EDIT)
    with transaction(conn):
        old = conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
        if not old:
            raise ValueError("No such product.")
        values = _product_row_values(conn, data)
        changed = [k for k, v in values.items() if old[k] != v]
        if not changed:
            return "unchanged"
        reopened = old["status"] == "approved"
        values.update(updated_at=utcnow())
        if reopened:
            values.update(status="draft", reviewed_by=None, reviewed_at=None)
        sets = ", ".join(f"{k}=?" for k in values)
        conn.execute(f"UPDATE products SET {sets} WHERE id=?", (*values.values(), product_id))
        audit.log(conn, "product.updated", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="product", entity_id=product_id,
                  details={"changed": changed, "approval_withdrawn": reopened})
    return "reopened" if reopened else "updated"


def set_product_status(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                       product_id: int, status: Literal["approved", "draft", "archived"]) -> None:
    actor.require(Perm.CATALOGUE_APPROVE if status == "approved" else Perm.CATALOGUE_EDIT)
    with transaction(conn):
        now = utcnow()
        if status == "approved":
            cur = conn.execute("UPDATE products SET status='approved', reviewed_by=?, reviewed_at=?,"
                               " updated_at=? WHERE id=?", (actor.id, now, now, product_id))
        else:
            cur = conn.execute("UPDATE products SET status=?, reviewed_by=NULL, reviewed_at=NULL,"
                               " updated_at=? WHERE id=?", (status, now, product_id))
        if cur.rowcount == 0:
            raise ValueError("No such product.")
        audit.log(conn, f"product.{status}", actor_user_id=actor.id,
                  environment=settings.app_env, entity_type="product", entity_id=product_id)


def get_product(conn: sqlite3.Connection, product_id: int) -> dict:
    row = conn.execute(
        "SELECT p.*, d.slug AS destination_slug, d.name AS destination_name"
        " FROM products p JOIN destinations d ON d.id = p.destination_id WHERE p.id=?",
        (product_id,)).fetchone()
    if not row:
        raise ValueError("No such product.")
    out = dict(row)
    for f in _JSON_FIELDS:
        out[f] = json.loads(out.pop(f"{f}_json"))
    return out


def product_to_input(conn: sqlite3.Connection, product_id: int) -> ProductIn:
    p = get_product(conn, product_id)
    return ProductIn(**{k: p[k] for k in _CONTENT_FIELDS}, source_type=p["source_type"],
                     source_ref=p["source_ref"], slug=p["slug"])


def list_products(conn: sqlite3.Connection, actor: CurrentUser, *, status: str | None = None,
                  destination_slug: str | None = None) -> list[sqlite3.Row]:
    actor.require(Perm.CATALOGUE_VIEW)
    sql = ("SELECT p.id, p.title, p.kind, d.name AS destination, p.category_code AS category,"
           " p.duration_text AS duration, p.status, p.source_type AS source,"
           " (SELECT printf('%s %.2f', currency, amount_minor / 100.0) FROM product_prices pp"
           "   WHERE pp.product_id = p.id AND pp.price_type = 'public'"
           "   ORDER BY pp.id DESC LIMIT 1) AS public_price"
           " FROM products p JOIN destinations d ON d.id = p.destination_id WHERE 1=1")
    args: list = []
    if status:
        sql += " AND p.status=?"
        args.append(status)
    if destination_slug:
        sql += " AND d.slug=?"
        args.append(destination_slug)
    return conn.execute(sql + " ORDER BY d.name, p.title", args).fetchall()


def approved_products(conn: sqlite3.Connection) -> list[dict]:
    """What outreach and matching may use. Drafts never leave the catalogue."""
    ids = [r["id"] for r in conn.execute("SELECT id FROM products WHERE status='approved'")]
    return [get_product(conn, i) for i in ids]


# --------------------------------------------------------------------------- prices

def add_price(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
              product_id: int, price: PriceIn) -> int:
    actor.require(Perm.PARTNER_PRICES_EDIT if price.price_type == "partner" else Perm.CATALOGUE_EDIT)
    if (price.price_type == "partner") != (price.partner_company_id is not None):
        raise ValueError("A partner price must name its partner company; other prices must not.")
    with transaction(conn):
        prid = conn.execute(
            "INSERT INTO product_prices (product_id, price_type, amount_minor, currency, unit,"
            " partner_company_id, valid_from, valid_to, source_ref, notes, created_by, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (product_id, price.price_type, _minor(price.amount), price.currency, price.unit,
             price.partner_company_id, price.valid_from, price.valid_to, price.source_ref,
             price.notes, actor.id, utcnow())).lastrowid
        audit.log(conn, "price.added", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="product", entity_id=product_id,
                  details={"price_id": prid, "type": price.price_type,
                           "amount": str(price.amount), "currency": price.currency})
    return prid


def list_prices(conn: sqlite3.Connection, actor: CurrentUser, product_id: int) -> list[dict]:
    """Partner prices are private: only people who may set them can see them."""
    actor.require(Perm.CATALOGUE_VIEW)
    rows = conn.execute(
        "SELECT pp.*, c.name AS partner FROM product_prices pp"
        " LEFT JOIN companies c ON c.id = pp.partner_company_id WHERE product_id=? ORDER BY pp.id",
        (product_id,)).fetchall()
    out = []
    for r in rows:
        if r["price_type"] == "partner" and not (actor.can(Perm.PARTNER_PRICES_EDIT)
                                                 or actor.can(Perm.QUOTES_CREATE)):
            continue
        d = dict(r)
        d["amount"] = f"{r['amount_minor'] / 100:.2f}"
        out.append(d)
    return out


# --------------------------------------------------------------------------- restaurants

def upsert_restaurant(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                      data: RestaurantIn) -> int:
    """Create or refresh a restaurant and its menu. The result is always a draft."""
    actor.require(Perm.CATALOGUE_EDIT)
    with transaction(conn):
        did = _destination_id(conn, data.destination_slug)
        slug = slugify(data.name)
        now = utcnow()
        row = conn.execute("SELECT id FROM restaurants WHERE slug=?", (slug,)).fetchone()
        fields = (data.name, did, data.address, data.description, data.experience,
                  data.website_url, data.menu_url, data.source_ref)
        if row:
            rid = row["id"]
            conn.execute("UPDATE restaurants SET name=?, destination_id=?, address=?, description=?,"
                         " experience=?, website_url=?, menu_url=?, source_ref=?, status='draft',"
                         " reviewed_by=NULL, reviewed_at=NULL, updated_at=? WHERE id=?",
                         (*fields, now, rid))
            conn.execute("DELETE FROM menu_items WHERE category_id IN"
                         " (SELECT id FROM menu_categories WHERE restaurant_id=?)", (rid,))
            conn.execute("DELETE FROM menu_categories WHERE restaurant_id=?", (rid,))
        else:
            rid = conn.execute(
                "INSERT INTO restaurants (name, destination_id, address, description, experience,"
                " website_url, menu_url, source_ref, slug, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)", (*fields, slug, now, now)).lastrowid
        n_items = 0
        for ci, cat in enumerate(data.menu):
            cid = conn.execute("INSERT OR IGNORE INTO menu_categories (restaurant_id, name, sort_order)"
                               " VALUES (?,?,?)", (rid, cat.name, ci)).lastrowid
            for ii, item in enumerate(cat.items):
                conn.execute(
                    "INSERT OR IGNORE INTO menu_items (category_id, name, description,"
                    " public_price_minor, currency, dietary_json, dietary_verified, sort_order)"
                    " VALUES (?,?,?,?,?,?,0,?)",
                    (cid, item.name, item.description,
                     None if item.price is None else _minor(item.price), item.currency,
                     json.dumps(item.dietary), ii))
                n_items += 1
        audit.log(conn, "restaurant.imported", actor_user_id=actor.id,
                  environment=settings.app_env, entity_type="restaurant", entity_id=rid,
                  details={"name": data.name, "menu_items": n_items, "source": data.source_ref})
    return rid


def set_restaurant_status(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                          restaurant_id: int, status: Literal["approved", "draft"]) -> None:
    actor.require(Perm.CATALOGUE_APPROVE if status == "approved" else Perm.CATALOGUE_EDIT)
    with transaction(conn):
        now = utcnow()
        conn.execute("UPDATE restaurants SET status=?, reviewed_by=?, reviewed_at=?, updated_at=?"
                     " WHERE id=?", (status, actor.id if status == "approved" else None,
                                     now if status == "approved" else None, now, restaurant_id))
        audit.log(conn, f"restaurant.{status}", actor_user_id=actor.id,
                  environment=settings.app_env, entity_type="restaurant", entity_id=restaurant_id)


def menu(conn: sqlite3.Connection, restaurant_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT c.name AS category, i.name, i.description, i.public_price_minor, i.currency,"
        " i.dietary_json, i.dietary_verified FROM menu_items i"
        " JOIN menu_categories c ON c.id = i.category_id WHERE c.restaurant_id=?"
        " ORDER BY c.sort_order, i.sort_order", (restaurant_id,)).fetchall()
    return [{
        "category": r["category"], "dish": r["name"], "description": r["description"],
        "public_price": None if r["public_price_minor"] is None
        else f"{r['currency'] or ''} {r['public_price_minor'] / 100:.2f}".strip(),
        "dietary": ", ".join(json.loads(r["dietary_json"]))
        + ("" if r["dietary_verified"] or r["dietary_json"] == "[]" else " (unverified)"),
    } for r in rows]
