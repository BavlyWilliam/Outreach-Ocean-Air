"""Import a restaurant and its menu (e.g. Al Khayma) from its public pages.

The result is a DRAFT. Menu prices are stored as PUBLIC prices only.
Dietary labels are kept only if the page states them, and are marked
unverified until someone confirms them with the restaurant.
"""
from __future__ import annotations

import sqlite3

from pydantic import BaseModel, Field

from .. import catalogue, llm
from ..auth import CurrentUser
from ..config import Settings
from ..web import Fetcher, html_to_text


class ExtractedRestaurant(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    address: str | None = Field(default=None, max_length=300)
    description: str = Field(default="", max_length=2000,
                             description="What the restaurant is, from the page")
    experience: str = Field(default="", max_length=2000,
                            description="What dining there is like: setting, shows, cuisine")
    menu: list[catalogue.MenuCategoryIn] = Field(default_factory=list, max_length=60)


TASK = ("These are the public restaurant page and menu page of a restaurant that is part "
        "of Ocean Air's experience catalogue. Extract the restaurant and every menu "
        "category and dish. Prices: the number and currency code exactly as shown "
        "(e.g. AED). 'dietary' only if the page explicitly labels the dish "
        "(vegetarian, vegan, gluten-free, contains nuts, spicy); otherwise leave empty.")


def import_restaurant(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                      fetch: Fetcher, model: llm.JSONModel, *, url: str,
                      menu_url: str | None, destination_slug: str) -> int:
    pages = [url] + ([menu_url] if menu_url else [])
    text = "\n\n----- NEXT PAGE -----\n\n".join(html_to_text(fetch(u))[0] for u in pages)
    x = llm.extract(conn, settings, model, ExtractedRestaurant, task=TASK, source_text=text,
                    purpose="catalogue.extract_restaurant", source_ref=url, max_chars=80_000)
    return catalogue.upsert_restaurant(conn, settings, actor, catalogue.RestaurantIn(
        name=x.name, destination_slug=destination_slug, address=x.address,
        description=x.description, experience=x.experience, website_url=url,
        menu_url=menu_url, source_ref=" + ".join(pages), menu=x.menu))
